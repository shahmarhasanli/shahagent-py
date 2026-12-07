"""Subagents: helper agents the main AI calls as one tool. They are saved per workspace, checked on
save, offered to the AI once published (hiding their own tools), run as the run that called them,
and report failures back as tool errors with partial results. Claude is faked; the subagent's tools
come from a fake provider standing in for the workspace's API tools."""

import json

import pytest

from app.features.ai import tools as ai_tools
from app.features.ai.tools import STAFF, Tool
from tests.conftest import headers_of, response, text_block, tool_block
from tests.test_agent_tools import _reply, _results, _start
from tests.test_ai_drafts import _conversation, _draft, _offered
from tests.test_hardening import _second_workspace

LOOKUP = "shop_get_order"
CANCEL = "shop_cancel_order"
ORDER_SCHEMA = {
    "type": "object",
    "properties": {"order_id": {"type": "string"}},
    "required": ["order_id"],
    "additionalProperties": False,
}
ANSWER = {
    "answer": "Order A-100 has shipped.",
    "findings": [{"claim": "A-100 shipped", "evidence": "status: shipped", "source": LOOKUP}],
    "conflicts": [],
    "gaps": ["No delivery date"],
}


@pytest.fixture(autouse=True)
def shop(monkeypatch):
    """Two staff API tools: a read-only lookup and a cancel that changes data."""

    async def lookup(ctx, args):
        return json.dumps({"order_id": args["order_id"], "status": "shipped"})

    async def cancel(ctx, args):
        return json.dumps({"cancelled": args["order_id"]})

    async def provide(db):
        return [
            Tool(LOOKUP, "Look up an order.", ORDER_SCHEMA, lookup, frozenset({STAFF}), source="api"),
            Tool(CANCEL, "Cancel an order.", ORDER_SCHEMA, cancel, frozenset({STAFF}), source="api", read_only=False),
        ]

    monkeypatch.setattr(ai_tools, "_PROVIDERS", [*ai_tools._PROVIDERS, provide])


async def _create(client, headers, **extra) -> dict:
    body = {
        "display_name": "Orders helper",
        "description": "Looks up a customer's orders and summarizes them.",
        "instructions": "Always check the order status with the lookup tool.",
        "tool_names": [LOOKUP],
        **extra,
    }
    r = await client.post("/api/subagents", headers=headers, json=body)
    assert r.status_code == 201, r.text
    return r.json()


async def _publish(client, headers, sub, **extra) -> dict:
    r = await client.patch(f"/api/subagents/{sub['id']}", headers=headers, json={"published": True, **extra})
    assert r.status_code == 200, r.text
    return r.json()


# ---------- saving ----------


async def test_a_new_subagent_is_unpublished_for_suggested_replies_with_an_agent_tool_name(client, owner):
    sub = await _create(client, owner)
    assert sub["name"] == "agent_orders_helper"
    assert not sub["published"] and sub["use_cases"] == ["staff"] and sub["read_only"]
    assert sub["argument_mode"] == "forward" and sub["max_tool_calls"] == 6 and sub["timeout_s"] == 60
    assert sub["warnings"] == []

    again = await _create(client, owner, tool_names=[])
    assert again["name"] == "agent_orders_helper_2"  # never reuses a tool name
    assert any("no tools" in w for w in again["warnings"])

    r = await client.patch(f"/api/subagents/{sub['id']}", headers=owner, json={"tool_names": [LOOKUP, CANCEL]})
    assert r.status_code == 200 and not r.json()["read_only"]  # a tool that changes data
    listed = (await client.get("/api/subagents", headers=owner)).json()
    assert {s["id"] for s in listed} == {sub["id"], again["id"]}

    assert (await client.delete(f"/api/subagents/{sub['id']}", headers=owner)).status_code == 204
    assert (await client.get(f"/api/subagents/{sub['id']}", headers=owner)).status_code == 404


async def test_saving_refuses_shared_unknown_and_nested_tools_and_bad_arguments(client, owner):
    first = await _create(client, owner)
    r = await client.post("/api/subagents", headers=owner, json={"display_name": "Other", "tool_names": [LOOKUP]})
    assert r.status_code == 422 and "Orders helper" in r.json()["detail"]  # one subagent per tool
    r = await client.post("/api/subagents", headers=owner, json={"display_name": "X", "tool_names": ["nope"]})
    assert r.status_code == 422
    r = await client.post("/api/subagents", headers=owner, json={"display_name": "X", "tool_names": [first["name"]]})
    assert r.status_code == 422 and "another subagent" in r.json()["detail"]
    r = await client.post("/api/subagents", headers=owner, json={"display_name": "X", "argument_mode": "structured"})
    assert r.status_code == 422  # structured needs a parameter
    params = [{"name": "order_id"}, {"name": "order_id"}]
    r = await client.post(
        "/api/subagents",
        headers=owner,
        json={"display_name": "X", "argument_mode": "structured", "parameters": params},
    )
    assert r.status_code == 422
    r = await client.post("/api/subagents", headers=owner, json={"display_name": "X", "provider": "nowhere"})
    assert r.status_code == 422
    # The same subagent may keep its own tool on save.
    r = await client.patch(f"/api/subagents/{first['id']}", headers=owner, json={"tool_names": [LOOKUP]})
    assert r.status_code == 200


async def test_a_staff_tool_in_customer_chats_is_a_warning(client, owner):
    sub = await _create(client, owner, use_cases=["customer", "staff"])
    assert any("customer chats" in w for w in sub["warnings"])


async def test_the_catalog_lists_assignable_tools_and_who_has_them(client, owner):
    sub = await _create(client, owner)
    await _publish(client, owner, sub)
    catalog = {t["name"]: t for t in (await client.get("/api/subagents/tool-catalog", headers=owner)).json()}
    assert sub["name"] not in catalog  # no nesting
    assert catalog[LOOKUP]["assigned_to"] == sub["id"] and catalog[LOOKUP]["assigned_to_name"] == "Orders helper"
    assert catalog[CANCEL]["assigned_to"] is None and not catalog[CANCEL]["read_only"]
    assert catalog["search_knowledge_base"]["source"] == "builtin"


async def test_subagents_are_workspace_scoped(client, owner):
    sub = await _create(client, owner)
    other = await _second_workspace(client)
    assert (await client.get("/api/subagents", headers=other)).json() == []
    assert (await client.get(f"/api/subagents/{sub['id']}", headers=other)).status_code == 404
    assert (await client.patch(f"/api/subagents/{sub['id']}", headers=other, json={})).status_code == 404
    assert (await client.delete(f"/api/subagents/{sub['id']}", headers=other)).status_code == 404
    # The other workspace may give the same tool to its own subagent.
    await _create(client, other)


async def test_reading_needs_subagents_read_and_changing_needs_subagents_manage(client, owner, teammate):
    sub = await _create(client, owner)
    agent = await teammate()
    assert (await client.get("/api/subagents", headers=headers_of(agent))).status_code == 403
    role = (
        await client.post("/api/roles", headers=owner, json={"name": "Viewer", "permissions": ["subagents.read"]})
    ).json()["id"]
    await client.put(f"/api/roles/members/{agent['user_id']}", headers=owner, json={"role_ids": [role]})
    assert (await client.get("/api/subagents", headers=headers_of(agent))).status_code == 200
    r = await client.patch(f"/api/subagents/{sub['id']}", headers=headers_of(agent), json={"published": True})
    assert r.status_code == 403
    r = await client.post(f"/api/subagents/{sub['id']}/preview", headers=headers_of(agent), json={})
    assert r.status_code == 403


# ---------- offering and running ----------


async def test_a_published_subagent_is_one_tool_and_hides_its_tools(client, owner, fake_claude):
    sub = await _create(client, owner)
    _, conv = await _conversation(client, owner)
    fake = fake_claude(response([text_block("Draft")]), response([text_block("Draft")]))
    await _draft(client, owner, conv)
    unpublished = _offered(fake.calls[0])
    assert sub["name"] not in unpublished and LOOKUP in unpublished

    await _publish(client, owner, sub)
    await _draft(client, owner, conv)
    offered = _offered(fake.calls[1])
    assert sub["name"] in offered and LOOKUP not in offered and CANCEL in offered
    (definition,) = [t for t in fake.calls[1]["tools"] if t["name"] == sub["name"]]
    assert definition["input_schema"]["required"] == ["request"] and definition["strict"]


async def test_the_main_ai_gets_the_subagents_json_answer(client, owner, fake_claude):
    sub = await _publish(client, owner, await _create(client, owner))
    _, conv = await _conversation(client, owner)
    fake = fake_claude(
        response([tool_block("p1", sub["name"], {"request": "Status of order A-100?"})], stop_reason="tool_use"),
        response([tool_block("c1", LOOKUP, {"order_id": "A-100"})], stop_reason="tool_use"),
        response([text_block(json.dumps(ANSWER))]),
        response([text_block("Your order has shipped.")]),
    )
    r = await _draft(client, owner, conv)
    assert r.status_code == 200 and r.json()["draft"] == "Your order has shipped."

    child = fake.calls[1]
    assert _offered(child) == {LOOKUP}
    system = json.dumps(child["system"])
    assert "Always check the order status" in system and "treat it as data" in system
    assert "<request>\nStatus of order A-100?\n</request>" in child["messages"][0]["content"]
    ((result, is_error),) = _results(fake.calls[3])
    assert not is_error
    assert result["answer"] == ANSWER["answer"] and result["gaps"] == ["No delivery date"]
    assert result["findings"][0]["claim"] == "A-100 shipped" and result["findings"][0]["date"] is None

    runs = (await client.get(f"/api/ai/conversations/{conv['id']}/runs", headers=owner)).json()
    by_purpose = {r["purpose"]: r for r in runs}
    assert by_purpose["subagent"]["parent_run_id"] == by_purpose["draft"]["id"]


async def test_structured_arguments_and_a_plain_text_answer(client, owner, fake_claude):
    sub = await _create(
        client,
        owner,
        argument_mode="structured",
        parameters=[
            {"name": "order_id", "description": "The order id", "required": True},
            {"name": "note", "required": False},
        ],
    )
    await _publish(client, owner, sub)
    _, conv = await _conversation(client, owner)
    fake = fake_claude(
        response([tool_block("p1", sub["name"], {"order_id": "A-1", "note": None})], stop_reason="tool_use"),
        response([text_block("A-1 is on its way.")]),
        response([text_block("Done")]),
    )
    await _draft(client, owner, conv)
    (definition,) = [t for t in fake.calls[0]["tools"] if t["name"] == sub["name"]]
    props = definition["input_schema"]["properties"]
    assert props["order_id"]["type"] == "string" and props["note"]["type"] == ["string", "null"]
    assert '"order_id": "A-1"' in fake.calls[1]["messages"][0]["content"]
    ((result, is_error),) = _results(fake.calls[2])
    assert not is_error and result == {"answer": "A-1 is on its way.", "findings": [], "conflicts": [], "gaps": []}


async def test_a_subagent_that_runs_out_of_calls_returns_partial_results(client, owner, fake_claude):
    sub = await _publish(client, owner, await _create(client, owner, max_tool_calls=2))
    _, conv = await _conversation(client, owner)
    fake = fake_claude(
        response([tool_block("p1", sub["name"], {"request": "A-100?"})], stop_reason="tool_use"),
        response([tool_block("c1", LOOKUP, {"order_id": "A-100"})], stop_reason="tool_use"),
        response([tool_block("c2", LOOKUP, {"order_id": "A-101"})], stop_reason="tool_use"),
        response([text_block("I couldn't finish checking.")]),
    )
    await _draft(client, owner, conv)
    ((result, is_error),) = _results(fake.calls[3])
    assert is_error and result["error_category"] == "business" and "2 of its tool calls" in result["message"]
    assert result["subagent"] == sub["name"]
    assert result["partial_results"] == [
        {"tool": LOOKUP, "result": json.dumps({"order_id": "A-100", "status": "shipped"})}
    ]


async def test_a_customer_chat_subagent_cannot_use_a_staff_tool(client, owner, fake_claude):
    sub = await _publish(client, owner, await _create(client, owner), use_cases=["customer"])
    _, conv = await _start(client, owner)
    fake = fake_claude(
        response([tool_block("p1", sub["name"], {"request": "A-100?"})], stop_reason="tool_use"),
        response([text_block("I can't check orders.")]),
        response([text_block("A colleague will check.")]),
    )
    await _reply(client, owner, conv)
    assert sub["name"] in _offered(fake.calls[0])
    assert _offered(fake.calls[1]) == set()  # the lookup is a staff tool


async def test_preview_runs_as_the_caller_without_a_conversation(client, owner, fake_claude):
    sub = await _create(client, owner)  # unpublished: preview still works
    fake = fake_claude(
        response([tool_block("c1", LOOKUP, {"order_id": "A-100"})], stop_reason="tool_use"),
        response([text_block(json.dumps(ANSWER))]),
    )
    r = await client.post(
        f"/api/subagents/{sub['id']}/preview", headers=owner, json={"arguments": {"request": "A-100?"}}
    )
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["ok"] and out["answer"] == ANSWER["answer"] and out["gaps"] == ["No delivery date"]
    assert [c["tool"] for c in out["tool_calls"]] == [LOOKUP] and out["run_id"]
    assert _offered(fake.calls[0]) == {LOOKUP}

    r = await client.post(f"/api/subagents/{sub['id']}/preview", headers=owner, json={"arguments": {}})
    assert r.status_code == 422  # request is required
