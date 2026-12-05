"""Per-tool access rules: a workspace can limit a staff AI tool to chosen roles and members."""

from app.features.ai.tools import TOOLS
from tests.conftest import headers_of, response, text_block, tool_block
from tests.test_agent_tools import _results
from tests.test_ai_drafts import _conversation, _draft, _offered
from tests.test_hardening import _second_workspace

HISTORY = "get_customer_history"


async def _restrict(client, headers, name=HISTORY, role_ids=(), user_ids=(), restricted=True):
    return await client.put(
        f"/api/ai/tools/{name}/access",
        headers=headers,
        json={"restricted": restricted, "role_ids": list(role_ids), "user_ids": list(user_ids)},
    )


async def _offered_to(client, headers, conv, fake, index) -> set[str]:
    assert (await _draft(client, headers, conv)).status_code == 200
    return _offered(fake.calls[index])


def test_tool_names_fit_the_grant_column():
    assert all(len(name) <= 36 for name in TOOLS)


async def test_tools_are_listed_with_who_they_are_for(client, owner, teammate):
    tools = {t["name"]: t for t in (await client.get("/api/ai/tools", headers=owner)).json()}
    assert set(tools) == set(TOOLS)
    assert tools[HISTORY]["audiences"] == ["staff"]
    assert tools[HISTORY]["permissions"] == ["contacts.read", "conversations.read"]
    assert tools["search_knowledge_base"]["audiences"] == ["customer", "staff"]
    assert tools[HISTORY]["restricted"] is False
    agent = headers_of(await teammate())
    assert (await client.get("/api/ai/tools", headers=agent)).status_code == 403


async def test_a_restricted_tool_is_offered_only_to_granted_members(client, owner, teammate, fake_claude):
    _, conv = await _conversation(client, owner)
    chosen, other = await teammate("chosen"), await teammate("other")
    r = await _restrict(client, owner, user_ids=[chosen["user_id"]])
    assert r.status_code == 200 and r.json()["user_ids"] == [chosen["user_id"]]

    fake = fake_claude(*[response([text_block("Draft")]) for _ in range(3)])
    assert HISTORY in await _offered_to(client, headers_of(chosen), conv, fake, 0)
    assert HISTORY not in await _offered_to(client, headers_of(other), conv, fake, 1)
    assert HISTORY in await _offered_to(client, owner, conv, fake, 2)  # ai.manage always passes


async def test_a_role_grant_follows_the_role(client, owner, teammate, fake_claude):
    _, conv = await _conversation(client, owner)
    vet = await teammate("vet")
    role = (await client.post("/api/roles", headers=owner, json={"name": "Vet", "permissions": []})).json()["id"]
    await client.put(f"/api/roles/members/{vet['user_id']}", headers=owner, json={"role_ids": [role]})
    await _restrict(client, owner, role_ids=[role])

    fake = fake_claude(*[response([text_block("Draft")]) for _ in range(3)])
    assert HISTORY in await _offered_to(client, headers_of(vet), conv, fake, 0)
    await client.patch(f"/api/roles/{role}", headers=owner, json={"is_active": False})
    assert HISTORY not in await _offered_to(client, headers_of(vet), conv, fake, 1)
    await client.patch(f"/api/roles/{role}", headers=owner, json={"is_active": True})
    await client.delete(f"/api/roles/{role}", headers=owner)
    assert HISTORY not in await _offered_to(client, headers_of(vet), conv, fake, 2)


async def test_a_blocked_tool_is_refused_even_if_called(client, owner, teammate, fake_claude):
    _, conv = await _conversation(client, owner)
    agent = headers_of(await teammate())
    await _restrict(client, owner)  # no grants: ai.manage holders only
    fake = fake_claude(
        response([tool_block("h1", HISTORY, {})], stop_reason="tool_use"),
        response([text_block("Draft")]),
    )
    assert (await _draft(client, agent, conv)).status_code == 200
    ((refused, is_error),) = _results(fake.calls[1])
    assert is_error and refused["error_category"] == "permission"


async def test_lifting_the_rule_opens_the_tool_again(client, owner, teammate, fake_claude):
    _, conv = await _conversation(client, owner)
    agent = headers_of(await teammate())
    await _restrict(client, owner)
    r = await _restrict(client, owner, restricted=False)
    assert r.json() == {"name": HISTORY, "restricted": False, "role_ids": [], "user_ids": []}
    fake = fake_claude(response([text_block("Draft")]))
    assert HISTORY in await _offered_to(client, agent, conv, fake, 0)


async def test_rules_dont_touch_customer_replies(client, owner, fake_claude):
    _, conv = await _conversation(client, owner)
    await _restrict(client, owner, name="search_knowledge_base")
    fake = fake_claude(response([text_block("Hello!")]))
    await client.post(f"/api/ai/conversations/{conv['id']}/reply", headers=owner)
    assert "search_knowledge_base" in _offered(fake.calls[0])


async def test_invalid_rules_are_rejected(client, owner):
    assert (await _restrict(client, owner, name="nope")).status_code == 404
    assert (await _restrict(client, owner, name="request_refund")).status_code == 422  # customer only
    assert (await _restrict(client, owner, restricted=False, user_ids=["x"])).status_code == 422

    other = await _second_workspace(client)
    their_role = (await client.post("/api/roles", headers=other, json={"name": "Theirs", "permissions": []})).json()
    their_user = (await client.get("/api/roles/members", headers=other)).json()[0]["user_id"]
    assert (await _restrict(client, owner, role_ids=[their_role["id"]])).status_code == 422
    assert (await _restrict(client, owner, user_ids=[their_user])).status_code == 422


async def test_another_workspaces_rules_dont_apply(client, owner, teammate, fake_claude):
    other = await _second_workspace(client)
    await _restrict(client, other)
    _, conv = await _conversation(client, owner)
    agent = headers_of(await teammate())
    fake = fake_claude(response([text_block("Draft")]))
    assert HISTORY in await _offered_to(client, agent, conv, fake, 0)
