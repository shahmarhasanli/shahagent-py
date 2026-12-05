from tests.conftest import response, text_block, tool_block


async def test_register_login_and_tenant_guard(client, owner):
    r = await client.post("/api/auth/login", json={"email": "owner@example.com", "password": "password123"})
    assert r.status_code == 200
    assert r.json()["workspaces"][0]["role"] == "owner"

    bad = await client.post("/api/auth/login", json={"email": "owner@example.com", "password": "nope-nope"})
    assert bad.status_code == 401

    # Another user's workspace is off limits.
    r2 = await client.post(
        "/api/auth/register",
        json={"email": "other@example.com", "password": "password123", "full_name": "O", "workspace_name": "Other"},
    )
    other_headers = {"Authorization": f"Bearer {r2.json()['access_token']}", "X-Tenant-Id": owner["X-Tenant-Id"]}
    assert (await client.get("/api/contacts", headers=other_headers)).status_code == 403


async def test_contacts_crud_and_isolation(client, owner):
    r = await client.post(
        "/api/contacts",
        headers=owner,
        json={"name": "Aysel", "email": "aysel@example.com", "channels": [{"type": "phone", "value": "+994501112233"}]},
    )
    assert r.status_code == 201
    cid = r.json()["id"]
    assert r.json()["channels"][0]["type"] == "phone"

    r = await client.patch(f"/api/contacts/{cid}", headers=owner, json={"language": "az"})
    assert r.json()["language"] == "az"
    assert len((await client.get("/api/contacts?q=ays", headers=owner)).json()) == 1

    assert (await client.delete(f"/api/contacts/{cid}", headers=owner)).status_code == 204
    assert (await client.get(f"/api/contacts/{cid}", headers=owner)).status_code == 404


async def test_knowledge_search_ranks_relevant_chunk(client, owner):
    await client.post(
        "/api/knowledge/documents/text",
        headers=owner,
        json={
            "title": "Prices",
            "content": "# Vaccination\n\nRabies vaccination costs 40 AZN.\n\n# Grooming\n\nA full groom is 60 AZN.",
        },
    )
    await client.post(
        "/api/knowledge/documents/text",
        headers=owner,
        json={"title": "Hours", "content": "We are open Monday to Saturday, 9:00 to 18:00."},
    )
    hits = (await client.get("/api/knowledge/search?q=rabies vaccine price", headers=owner)).json()
    assert hits and "Rabies" in hits[0]["text"]


async def test_knowledge_search_finds_meaning_without_shared_words(client, owner, fake_embedder):
    fake = fake_embedder()
    await client.post(
        "/api/knowledge/documents/text",
        headers=owner,
        json={"title": "Prices", "content": "Rabies vaccination costs 40 AZN."},
    )
    await client.post(
        "/api/knowledge/documents/text",
        headers=owner,
        json={"title": "Grooming", "content": "A full groom is 60 AZN."},
    )
    hits = (await client.get("/api/knowledge/search?q=how much is the jab", headers=owner)).json()
    assert [h["document_title"] for h in hits] == ["Prices"]
    assert ("document", "query") == (fake.calls[0][1], fake.calls[-1][1])


async def test_knowledge_search_falls_back_to_keywords_when_embeddings_fail(client, owner, fake_embedder):
    fake_embedder(fail=True)
    r = await client.post(
        "/api/knowledge/documents/text",
        headers=owner,
        json={"title": "Prices", "content": "Rabies vaccination costs 40 AZN."},
    )
    assert r.status_code == 201 and r.json()["status"] == "ready"
    hits = (await client.get("/api/knowledge/search?q=rabies", headers=owner)).json()
    assert hits and "Rabies" in hits[0]["text"]


async def test_agent_uses_tools_then_replies(client, owner, fake_claude):
    await client.post(
        "/api/knowledge/documents/text",
        headers=owner,
        json={"title": "Hours", "content": "We are open Monday to Saturday, 9:00 to 18:00."},
    )
    contact = (await client.post("/api/contacts", headers=owner, json={"name": "Visitor"})).json()
    conv = (await client.post("/api/conversations", headers=owner, json={"contact_id": contact["id"]})).json()

    fake = fake_claude(
        response(
            [
                tool_block("t1", "search_knowledge_base", {"query": "opening hours"}),
                tool_block(
                    "t2", "update_contact_details", {"name": "Kamran", "email": None, "phone": None, "language": "en"}
                ),
            ],
            stop_reason="tool_use",
        ),
        response([text_block("We're open Mon-Sat, 9:00-18:00, Kamran.")]),
    )

    await client.post(
        f"/api/conversations/{conv['id']}/inbound",
        headers=owner,
        json={"body": "Hi, I'm Kamran. When are you open?", "auto_reply": False},
    )
    r = await client.post(f"/api/ai/conversations/{conv['id']}/reply", headers=owner)
    assert r.status_code == 200
    assert r.json()["sender_type"] == "ai"
    assert "Mon-Sat" in r.json()["body"]

    # Second call carried both tool results in one user message, with the KB excerpt.
    tool_results = fake.calls[1]["messages"][-1]["content"]
    assert [t["tool_use_id"] for t in tool_results] == ["t1", "t2"]
    assert "Monday to Saturday" in tool_results[0]["content"]
    assert fake.calls[0]["tools"][0]["strict"] is True
    assert fake.calls[0]["output_config"] == {"effort": "medium"}

    updated = (await client.get(f"/api/contacts/{contact['id']}", headers=owner)).json()
    assert updated["name"] == "Kamran" and updated["language"] == "en"

    runs = (await client.get(f"/api/ai/conversations/{conv['id']}/runs", headers=owner)).json()
    assert runs[0]["status"] == "completed" and len(runs[0]["tool_calls"]) == 2

    # Already answered -> the agent does not reply twice.
    assert (await client.post(f"/api/ai/conversations/{conv['id']}/reply", headers=owner)).json() is None


async def test_handoff_mutes_ai(client, owner, fake_claude):
    conv = (await client.post("/api/conversations", headers=owner, json={})).json()
    fake_claude(
        response([tool_block("h", "handoff_to_human", {"reason": "Wants a refund"})], stop_reason="tool_use"),
        response([text_block("A team member will reply soon.")]),
    )
    await client.post(
        f"/api/conversations/{conv['id']}/inbound", headers=owner, json={"body": "Refund please", "auto_reply": False}
    )
    await client.post(f"/api/ai/conversations/{conv['id']}/reply", headers=owner)
    c = (await client.get(f"/api/conversations/{conv['id']}", headers=owner)).json()
    assert c["is_ai_muted"] is True and c["status"] == "pending_human"
    msgs = (await client.get(f"/api/conversations/{conv['id']}/messages", headers=owner)).json()
    assert any(m["is_internal"] and "Wants a refund" in m["body"] for m in msgs)


async def test_widget_visitor_flow(client, owner, fake_claude):
    widget = (
        await client.post(
            "/api/widgets",
            headers=owner,
            json={"name": "Site", "brand_name": "Acme", "allowed_origins": ["https://acme.az"]},
        )
    ).json()
    key = widget["widget_key"]

    assert (
        await client.get(f"/api/public/widget/{key}/config", headers={"Origin": "https://evil.com"})
    ).status_code == 403
    cfg = await client.get(f"/api/public/widget/{key}/config", headers={"Origin": "https://acme.az"})
    assert cfg.json()["brand_name"] == "Acme"

    s = (
        await client.post(
            f"/api/public/widget/{key}/sessions", headers={"Origin": "https://acme.az"}, json={"name": "Leyla"}
        )
    ).json()
    auth = {"Authorization": f"Bearer {s['session_token']}"}

    fake_claude(response([text_block("Hello Leyla! How can I help?")]))
    r = await client.post("/api/public/widget/session/messages", headers=auth, json={"body": "Hello"})
    assert r.status_code == 201  # background AI task runs after the response

    msgs = (await client.get("/api/public/widget/session/messages", headers=auth)).json()
    assert [m["sender_type"] for m in msgs] == ["contact", "ai"]

    # Staff internal notes never reach the visitor.
    await client.post(
        f"/api/conversations/{s['conversation_id']}/messages", headers=owner, json={"body": "VIP", "is_internal": True}
    )
    msgs = (await client.get("/api/public/widget/session/messages", headers=auth)).json()
    assert all(m["body"] != "VIP" for m in msgs)

    assert (
        await client.get("/api/public/widget/session/messages", headers={"Authorization": "Bearer junk"})
    ).status_code == 401


async def test_ai_settings_admin_only(client, owner):
    r = await client.patch(
        "/api/ai/settings", headers=owner, json={"system_prompt": "We are a vet clinic.", "effort": "low"}
    )
    assert r.status_code == 200 and r.json()["effort"] == "low"

    await client.post(
        "/api/workspace/members",
        headers=owner,
        json={"email": "agent@example.com", "full_name": "Agent", "password": "password123", "role": "agent"},
    )
    login = (
        await client.post("/api/auth/login", json={"email": "agent@example.com", "password": "password123"})
    ).json()
    agent_headers = {"Authorization": f"Bearer {login['access_token']}", "X-Tenant-Id": owner["X-Tenant-Id"]}
    assert (await client.patch("/api/ai/settings", headers=agent_headers, json={"enabled": False})).status_code == 403
    assert (await client.get("/api/conversations", headers=agent_headers)).status_code == 200


async def test_history_mapping():
    from app.features.ai.agent import history_to_messages
    from app.features.conversations.models import Message, SenderType

    def m(st, body, internal=False):
        return Message(sender_type=st, body=body, is_internal=internal)

    turns = history_to_messages(
        [
            m(SenderType.ai, "Welcome!"),  # leading assistant turn dropped
            m(SenderType.contact, "hi"),
            m(SenderType.contact, "anyone?"),
            m(SenderType.employee, "note", internal=True),
            m(SenderType.employee, "Hello, this is Nigar"),
            m(SenderType.contact, "great"),
        ]
    )
    assert turns == [
        {"role": "user", "content": "hi\n\nanyone?"},
        {"role": "assistant", "content": "[Staff] Hello, this is Nigar"},
        {"role": "user", "content": "great"},
    ]


async def test_agent_failure_is_recorded_not_raised(client, owner, monkeypatch):
    from types import SimpleNamespace

    from app.features.ai import agent

    async def boom(**_):
        raise TypeError("Could not resolve authentication method")

    monkeypatch.setattr(
        agent, "get_client", lambda: SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(create=boom)))
    )
    conv = (await client.post("/api/conversations", headers=owner, json={})).json()
    await client.post(
        f"/api/conversations/{conv['id']}/inbound", headers=owner, json={"body": "hi", "auto_reply": False}
    )
    r = await client.post(f"/api/ai/conversations/{conv['id']}/reply", headers=owner)
    assert r.status_code == 200 and r.json() is None
    runs = (await client.get(f"/api/ai/conversations/{conv['id']}/runs", headers=owner)).json()
    assert runs[0]["status"] == "error" and "authentication" in runs[0]["error"]
