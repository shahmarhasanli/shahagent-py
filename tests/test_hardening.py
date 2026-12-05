"""Tests for workspace isolation, widget abuse limits, AI budgets, stream tickets, and the
agent's short-session behaviour."""

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app.config import get_settings
from app.core.tenancy import TenantScopeError, tenant_session
from app.db import SessionLocal
from app.features.contacts.models import Contact
from app.features.conversations.models import Conversation
from tests.conftest import FakeClaude, response, text_block


async def _second_workspace(client):
    r = await client.post(
        "/api/auth/register",
        json={"email": "b@example.com", "password": "password123", "full_name": "B", "workspace_name": "Other Co"},
    )
    data = r.json()
    return {"Authorization": f"Bearer {data['access_token']}", "X-Tenant-Id": data["workspaces"][0]["id"]}


# ---------- 1. workspace isolation ----------


async def test_other_workspace_cannot_see_or_touch_data(client, owner):
    contact = (await client.post("/api/contacts", headers=owner, json={"name": "Secret Customer"})).json()
    conv = (await client.post("/api/conversations", headers=owner, json={"contact_id": contact["id"]})).json()
    msg = (
        await client.post(
            f"/api/conversations/{conv['id']}/inbound", headers=owner, json={"body": "private", "auto_reply": False}
        )
    ).json()
    await client.post(
        "/api/knowledge/documents/text", headers=owner, json={"title": "Prices", "content": "Rabies 40 AZN"}
    )

    other = await _second_workspace(client)
    assert (await client.get("/api/contacts", headers=other)).json() == []
    assert (await client.get(f"/api/contacts/{contact['id']}", headers=other)).status_code == 404
    assert (await client.patch(f"/api/contacts/{contact['id']}", headers=other, json={"name": "x"})).status_code == 404
    assert (await client.get("/api/conversations", headers=other)).json() == []
    assert (await client.get(f"/api/conversations/{conv['id']}", headers=other)).status_code == 404
    assert (await client.get(f"/api/ai/conversations/{conv['id']}/runs", headers=other)).status_code == 404
    assert (await client.get("/api/knowledge/search?q=rabies", headers=other)).json() == []

    # Can't attach another workspace's contact to a conversation.
    r = await client.post("/api/conversations", headers=other, json={"contact_id": contact["id"]})
    assert r.status_code == 404

    # The pagination cursor can't load another workspace's message (the old leak).
    # Old code used the foreign message's timestamp as the cursor (so this newer message was hidden);
    # now the foreign id resolves to nothing and the cursor is ignored.
    own_conv = (await client.post("/api/conversations", headers=other, json={})).json()
    await client.post(
        f"/api/conversations/{own_conv['id']}/inbound", headers=other, json={"body": "mine", "auto_reply": False}
    )
    r = await client.get(f"/api/conversations/{own_conv['id']}/messages?before={msg['id']}", headers=other)
    assert r.status_code == 200 and [m["body"] for m in r.json()] == ["mine"]


async def test_unscoped_query_on_tenant_table_fails_closed(owner):
    async with SessionLocal() as db:
        with pytest.raises(TenantScopeError):
            await db.scalars(select(Contact))


async def test_cannot_write_into_another_workspace(client, owner):
    other = await _second_workspace(client)
    async with tenant_session(other["X-Tenant-Id"]) as db:
        db.add(Conversation(tenant_id=owner["X-Tenant-Id"]))
        with pytest.raises(TenantScopeError):
            await db.flush()


async def test_other_workspace_cannot_find_knowledge_by_meaning(client, owner, fake_embedder):
    fake_embedder()
    await client.post(
        "/api/knowledge/documents/text", headers=owner, json={"title": "Prices", "content": "Rabies vaccination 40 AZN"}
    )
    other = await _second_workspace(client)
    assert (await client.get("/api/knowledge/search?q=jab", headers=owner)).json()
    assert (await client.get("/api/knowledge/search?q=jab", headers=other)).json() == []


# ---------- 2. widget abuse limits + AI budget ----------


async def _widget_session(client, owner):
    key = (await client.post("/api/widgets", headers=owner, json={"name": "Site"})).json()["widget_key"]
    s = (await client.post(f"/api/public/widget/{key}/sessions", json={})).json()
    return key, {"Authorization": f"Bearer {s['session_token']}"}, s


async def test_widget_message_rate_limit(client, owner, monkeypatch):
    monkeypatch.setattr(get_settings(), "widget_messages_per_session_per_minute", 2)
    await client.patch("/api/ai/settings", headers=owner, json={"enabled": False})  # no Claude calls
    _, auth, _ = await _widget_session(client, owner)
    for _ in range(2):
        assert (
            await client.post("/api/public/widget/session/messages", headers=auth, json={"body": "hi"})
        ).status_code == 201
    r = await client.post("/api/public/widget/session/messages", headers=auth, json={"body": "hi"})
    assert r.status_code == 429 and int(r.headers["Retry-After"]) >= 1


async def test_widget_session_creation_rate_limit(client, owner, monkeypatch):
    monkeypatch.setattr(get_settings(), "widget_sessions_per_ip_per_hour", 2)
    key = (await client.post("/api/widgets", headers=owner, json={"name": "Site"})).json()["widget_key"]
    codes = [(await client.post(f"/api/public/widget/{key}/sessions", json={})).status_code for _ in range(3)]
    assert codes == [201, 201, 429]


async def test_monthly_token_budget_stops_ai(client, owner, fake_claude):
    await client.patch("/api/ai/settings", headers=owner, json={"monthly_token_limit": 100})
    conv = (await client.post("/api/conversations", headers=owner, json={})).json()
    fake = fake_claude(response([text_block("First answer")]))  # uses 120 tokens

    async def customer_says(text):
        await client.post(
            f"/api/conversations/{conv['id']}/inbound", headers=owner, json={"body": text, "auto_reply": False}
        )
        return (await client.post(f"/api/ai/conversations/{conv['id']}/reply", headers=owner)).json()

    assert (await customer_says("question 1"))["body"] == "First answer"
    assert await customer_says("question 2") is None  # over budget: no Claude call
    assert len(fake.calls) == 1

    runs = (await client.get(f"/api/ai/conversations/{conv['id']}/runs", headers=owner)).json()
    assert runs[0]["status"] == "budget_exceeded"
    msgs = (await client.get(f"/api/conversations/{conv['id']}/messages", headers=owner)).json()
    assert any(m["is_internal"] and "token limit" in m["body"] for m in msgs)
    usage = (await client.get("/api/ai/usage", headers=owner)).json()
    assert usage["tokens_used"] == 120 and usage["token_limit"] == 100


# ---------- 3. stream tickets ----------


async def test_stream_ticket_is_single_use_and_session_token_rejected(client, owner):
    from app.features.widget.dependencies import redeem_stream_ticket

    _, auth, session = await _widget_session(client, owner)
    ticket = (await client.post("/api/public/widget/session/stream-ticket", headers=auth)).json()["ticket"]

    assert redeem_stream_ticket(ticket)["typ"] == "stream"
    with pytest.raises(HTTPException) as reuse:
        redeem_stream_ticket(ticket)
    assert reuse.value.status_code == 401

    # The long-lived session token no longer works in the URL.
    r = await client.get(f"/api/public/widget/session/stream?ticket={session['session_token']}")
    assert r.status_code == 401
    assert (await client.get("/api/public/widget/session/stream")).status_code == 422  # ticket required
    assert (await client.post("/api/public/widget/session/stream-ticket")).status_code == 401


# ---------- 4. agent holds no session during the Claude call ----------


async def test_staff_takeover_during_generation_discards_ai_reply(client, owner, monkeypatch):
    from app.features.ai import agent

    conv = (await client.post("/api/conversations", headers=owner, json={})).json()
    await client.post(
        f"/api/conversations/{conv['id']}/inbound", headers=owner, json={"body": "hello", "auto_reply": False}
    )

    fake = FakeClaude([response([text_block("AI reply that should not be posted")])])
    original = fake._create

    async def create_while_staff_takes_over(**kwargs):
        # Runs mid-generation in its own session; would deadlock on SQLite if the agent held a write transaction.
        async with tenant_session(owner["X-Tenant-Id"]) as db:
            (await db.get(Conversation, conv["id"])).is_ai_muted = True
            await db.commit()
        return await original(**kwargs)

    fake.beta.messages.create = create_while_staff_takes_over
    monkeypatch.setattr(agent, "get_client", lambda: fake)

    r = await client.post(f"/api/ai/conversations/{conv['id']}/reply", headers=owner)
    assert r.json() is None
    msgs = (await client.get(f"/api/conversations/{conv['id']}/messages", headers=owner)).json()
    assert all(m["sender_type"] != "ai" for m in msgs)
    runs = (await client.get(f"/api/ai/conversations/{conv['id']}/runs", headers=owner)).json()
    assert runs[0]["status"] == "completed" and "staff took over" in runs[0]["error"]


async def test_widget_email_does_not_attach_visitor_to_existing_contact(client, owner, fake_claude):
    real = (
        await client.post(
            "/api/contacts",
            headers=owner,
            json={"name": "Aysel", "email": "aysel@example.com", "phone": "+994501112233"},
        )
    ).json()
    widget = (await client.post("/api/widgets", headers=owner, json={"name": "Site", "allowed_origins": []})).json()
    s = (
        await client.post(
            f"/api/public/widget/{widget['widget_key']}/sessions",
            json={"name": "Not Aysel", "email": "AYSEL@example.com"},
        )
    ).json()

    conv = (await client.get(f"/api/conversations/{s['conversation_id']}", headers=owner)).json()
    assert conv["contact_id"] != real["id"]
    visitor = (await client.get(f"/api/contacts/{conv['contact_id']}", headers=owner)).json()
    assert visitor["email"] == "aysel@example.com" and visitor["phone"] is None
    assert visitor["attributes"]["unverified_fields"] == ["email"]

    # The real customer's phone never reaches the model, and the typed email can't verify anyone.
    from tests.conftest import response, text_block, tool_block

    fake = fake_claude(
        response(
            [tool_block("v", "verify_customer", {"email": "aysel@example.com", "phone": "+994501112233"})],
            stop_reason="tool_use",
        ),
        response([text_block("I'll pass you to a team member.")]),
    )
    auth = {"Authorization": f"Bearer {s['session_token']}"}
    await client.post("/api/public/widget/session/messages", headers=auth, json={"body": "Refund me"})
    assert "501112233" not in str(fake.calls[0]["system"])
    result = fake.calls[1]["messages"][-1]["content"][0]
    assert result["is_error"] is True and '"business"' in result["content"]
