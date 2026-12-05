"""Staff AI drafts: Claude writes a reply for a team member, acting as that member."""

import json

from app.features.ai.tools import TOOLS
from tests.conftest import headers_of, response, text_block, tool_block
from tests.test_agent_tools import _results


async def _conversation(client, owner, body="Is the clinic open on Saturday?"):
    contact = (await client.post("/api/contacts", headers=owner, json={"name": "Aysel"})).json()
    conv = (await client.post("/api/conversations", headers=owner, json={"contact_id": contact["id"]})).json()
    await client.post(
        f"/api/conversations/{conv['id']}/inbound", headers=owner, json={"body": body, "auto_reply": False}
    )
    return contact, conv


async def _draft(client, headers, conv, instruction=None):
    return await client.post(
        f"/api/ai/conversations/{conv['id']}/draft", headers=headers, json={"instruction": instruction}
    )


def _offered(call) -> set[str]:
    return {t["name"] for t in call.get("tools", [])}  # no tools: the key is left out


async def test_a_draft_is_returned_and_nothing_is_posted(client, owner, fake_claude):
    _, conv = await _conversation(client, owner)
    fake = fake_claude(response([text_block("Yes, we are open 10:00-16:00 on Saturdays.")]))
    r = await _draft(client, owner, conv, "mention we close early")
    assert r.status_code == 200, r.text
    assert r.json()["draft"] == "Yes, we are open 10:00-16:00 on Saturdays."
    assert r.json()["status"] == "completed"
    prompt = fake.calls[0]["messages"][0]["content"]
    assert "Customer: Is the clinic open on Saturday?" in prompt and "mention we close early" in prompt

    messages = (await client.get(f"/api/conversations/{conv['id']}/messages", headers=owner)).json()
    assert [m["body"] for m in messages] == ["Is the clinic open on Saturday?"]
    run = (await client.get(f"/api/ai/conversations/{conv['id']}/runs", headers=owner)).json()[0]
    owner_id = (await client.get("/api/roles/members", headers=owner)).json()[0]["user_id"]
    assert run["purpose"] == "draft" and run["acting_user_id"] == owner_id
    usage = (await client.get("/api/ai/usage", headers=owner)).json()
    assert usage["tokens_used"] == 120  # counted against the monthly budget


async def test_drafts_are_offered_only_the_members_tools(client, owner, teammate, fake_claude):
    _, conv = await _conversation(client, owner)
    fake = fake_claude(response([text_block("Draft")]), response([text_block("Draft")]))
    await _draft(client, owner, conv)
    staff_tools = {name for name, t in TOOLS.items() if "staff" in t.audiences}
    assert _offered(fake.calls[0]) == staff_tools  # owners hold every permission

    await client.put("/api/roles/base/agent", headers=owner, json={"permissions": ["ai.draft", "conversations.read"]})
    agent = headers_of(await teammate())
    assert (await _draft(client, agent, conv)).status_code == 200
    assert _offered(fake.calls[1]) == set()  # no knowledge.read, no contacts.read


async def test_customer_only_tools_are_never_offered_to_drafts(client, owner, fake_claude):
    _, conv = await _conversation(client, owner)
    fake = fake_claude(response([text_block("Draft")]))
    await _draft(client, owner, conv)
    for name in ("request_refund", "verify_customer", "handoff_to_human", "update_contact_details", "remember_fact"):
        assert name not in _offered(fake.calls[0])


async def test_a_tool_the_member_lacks_is_refused_even_if_called(client, owner, teammate, fake_claude):
    _, conv = await _conversation(client, owner)
    await client.put("/api/roles/base/agent", headers=owner, json={"permissions": ["ai.draft", "conversations.read"]})
    agent = headers_of(await teammate())
    fake = fake_claude(
        response([tool_block("h1", "get_customer_history", {})], stop_reason="tool_use"),
        response([tool_block("r1", "request_refund", {"amount": 5})], stop_reason="tool_use"),
        response([text_block("Draft")]),
    )
    assert (await _draft(client, agent, conv)).status_code == 200
    for call in fake.calls[1:]:
        ((refused, is_error),) = _results(call)
        assert is_error and refused["error_category"] == "permission"


async def test_customer_history_lists_earlier_conversations(client, owner, fake_claude):
    contact, conv = await _conversation(client, owner)
    old = (
        await client.post("/api/conversations", headers=owner, json={"contact_id": contact["id"], "title": "Vaccine"})
    ).json()
    await client.post(
        f"/api/conversations/{old['id']}/inbound",
        headers=owner,
        json={"body": "Rabies shot price?", "auto_reply": False},
    )
    fake = fake_claude(
        response([tool_block("h1", "get_customer_history", {})], stop_reason="tool_use"),
        response([text_block("Draft")]),
    )
    await _draft(client, owner, conv)
    ((history, is_error),) = _results(fake.calls[1])
    assert not is_error and [h["title"] for h in history] == ["Vaccine"]
    assert history[0]["last_messages"] == [{"from": "contact", "text": "Rabies shot price?"}]


async def test_drafts_read_restricted_knowledge_only_for_members_allowed(
    client, owner, teammate, add_knowledge, fake_claude
):
    doc = (await add_knowledge("Saturday rota", "Saturday opening hours: 10:00 to 14:00.", visibility="internal"))["id"]
    await client.put(f"/api/knowledge/documents/{doc}/access", headers=owner, json={"restricted": True})
    _, conv = await _conversation(client, owner)
    agent = headers_of(await teammate())
    search = tool_block("s1", "search_knowledge_base", {"queries": ["saturday opening hours"]})
    fake = fake_claude(
        response([search], stop_reason="tool_use"),
        response([text_block("Open 10-14.")]),
        response([search], stop_reason="tool_use"),
        response([text_block("We'll check.")]),
    )
    mine = (await _draft(client, owner, conv)).json()
    ((hits, _),) = _results(fake.calls[1])
    assert hits[0]["source"] == "Saturday rota"
    assert mine["sources"] == [
        {"document_id": doc, "title": "Saturday rota", "visibility": "internal", "access_restricted": True}
    ]

    theirs = (await _draft(client, agent, conv)).json()
    ((nothing, _),) = _results(fake.calls[3])
    assert "No matching" in nothing and theirs["sources"] == []


async def test_drafting_needs_ai_draft_and_budget(client, owner, teammate, fake_claude):
    _, conv = await _conversation(client, owner)
    await client.put("/api/roles/base/agent", headers=owner, json={"permissions": ["conversations.read"]})
    agent = headers_of(await teammate())
    assert (await _draft(client, agent, conv)).status_code == 403

    await client.patch("/api/ai/settings", headers=owner, json={"monthly_token_limit": 1})
    fake_claude(response([text_block("x")]))
    await _draft(client, owner, conv)  # uses 120 tokens, over the limit of 1
    r = await _draft(client, owner, conv)
    assert r.status_code == 409


async def test_the_customer_agent_keeps_its_tools(client, owner, fake_claude):
    contact, conv = await _conversation(client, owner)
    fake = fake_claude(response([text_block("Hello!")]))
    await client.post(f"/api/ai/conversations/{conv['id']}/reply", headers=owner)
    assert _offered(fake.calls[0]) == {name for name, t in TOOLS.items() if "customer" in t.audiences}
    assert "get_customer_history" not in _offered(fake.calls[0])
    assert json.dumps(fake.calls[0]["system"]).count("customer-facing assistant") == 1
