"""A tool can start a narrowed child run (a subagent): it acts as the run that called it, sees only
its own tools, is recorded under its parent and counts towards the limits. A tool can also hide
other tools from the run. The subagents module builds on this; here a fake provider stands in."""

import asyncio
import json
from types import SimpleNamespace

import pytest

from app.features.ai import agent
from app.features.ai import tools as ai_tools
from app.features.ai.service import run_subagent
from app.features.ai.tools import CUSTOMER, STAFF, SUBAGENT, Tool, ToolContext
from tests.conftest import response, text_block, tool_block
from tests.test_agent_tools import _reply, _results, _start
from tests.test_ai_drafts import _conversation, _draft, _offered

ORDER = "lookup_order"
HELPER = "agent_orders"
ORDER_SCHEMA = {
    "type": "object",
    "properties": {"order_id": {"type": "string"}},
    "required": ["order_id"],
    "additionalProperties": False,
}
REQUEST_SCHEMA = {
    "type": "object",
    "properties": {"request": {"type": "string"}},
    "required": ["request"],
    "additionalProperties": False,
}


@pytest.fixture
def helper(monkeypatch):
    """A provider with an order tool and a subagent tool that hides it and runs it as a child.
    Returns {"audience": ..., "results": [SubagentResult, ...]} (set "audience" before the run)."""
    state: dict = {"audience": STAFF, "results": []}

    async def lookup(ctx, args):
        return json.dumps({"order_id": args["order_id"], "status": "shipped"})

    async def run_helper(ctx, args):
        result = await run_subagent(ctx, system="You look up orders.", prompt=args["request"], tool_names=(ORDER,))
        state["results"].append(result)
        return json.dumps({"answer": result.text, "status": result.status})

    async def provide(db):
        audience = frozenset({state["audience"]})
        return [
            Tool(ORDER, "Look up an order by id.", ORDER_SCHEMA, lookup, frozenset({STAFF}), source="api"),
            Tool(
                HELPER,
                "Answers questions about orders.",
                REQUEST_SCHEMA,
                run_helper,
                audience,
                source=SUBAGENT,
                hides=frozenset({ORDER}),
            ),
        ]

    monkeypatch.setattr(ai_tools, "_PROVIDERS", [provide])
    return state


async def _runs(client, owner, conv) -> list[dict]:
    return (await client.get(f"/api/ai/conversations/{conv['id']}/runs", headers=owner)).json()


async def test_a_hidden_tool_is_only_offered_through_the_tool_that_hides_it(client, owner, fake_claude, helper):
    _, conv = await _conversation(client, owner)
    fake = fake_claude(response([text_block("Draft")]))
    assert (await _draft(client, owner, conv)).status_code == 200
    offered = _offered(fake.calls[0])
    assert HELPER in offered and ORDER not in offered


async def test_a_child_run_uses_only_its_tools_and_is_recorded_under_its_parent(client, owner, fake_claude, helper):
    _, conv = await _conversation(client, owner)
    fake = fake_claude(
        response([tool_block("p1", HELPER, {"request": "Where is order A-100?"})], stop_reason="tool_use"),
        response([tool_block("c1", ORDER, {"order_id": "A-100"})], stop_reason="tool_use"),
        response([text_block("Order A-100 has shipped.")]),
        response([text_block("Your order has shipped.")]),
    )
    assert (await _draft(client, owner, conv)).status_code == 200

    assert _offered(fake.calls[1]) == {ORDER}  # the child sees its own tool only
    assert fake.calls[1]["messages"][0]["content"] == "Where is order A-100?"
    ((result, is_error),) = _results(fake.calls[3])
    assert not is_error and result == {"answer": "Order A-100 has shipped.", "status": "completed"}

    runs = {r["purpose"]: r for r in await _runs(client, owner, conv)}
    child, parent = runs["subagent"], runs["draft"]
    assert child["parent_run_id"] == parent["id"] and child["acting_user_id"] == parent["acting_user_id"]
    assert [c["tool"] for c in child["tool_calls"]] == [ORDER]
    assert child["billed_tokens"] > 0  # counted towards the monthly limit like any run
    (sub,) = helper["results"]
    assert sub.outputs == [{"tool": ORDER, "result": json.dumps({"order_id": "A-100", "status": "shipped"})}]


async def test_a_customer_run_cannot_reach_a_staff_tool_through_a_child(client, owner, fake_claude, helper):
    helper["audience"] = CUSTOMER
    _, conv = await _start(client, owner)
    fake = fake_claude(
        response([tool_block("p1", HELPER, {"request": "Where is order A-100?"})], stop_reason="tool_use"),
        response([text_block("I can't look that up.")]),
        response([text_block("Let me ask the team.")]),
    )
    await _reply(client, owner, conv)
    assert _offered(fake.calls[1]) == set()  # lookup_order is a staff tool


async def test_a_reached_limit_stops_the_child_before_any_model_call(owner, fake_claude, monkeypatch):
    fake = fake_claude()

    async def spent(db, settings):
        return SimpleNamespace(exceeded=True, describe_limit=lambda: "monthly AI token limit")

    monkeypatch.setattr(agent, "monthly_usage", spent)
    parent = ToolContext(tenant_id=owner["X-Tenant-Id"], conversation_id=None, contact_id=None)
    result = await run_subagent(parent, system="s", prompt="p", tool_names=())
    assert result.status == "budget_exceeded" and "token limit" in result.error
    assert fake.calls == []


async def test_a_slow_child_stops_at_its_timeout(owner, fake_claude):
    fake = fake_claude(response([text_block("too late")]))

    async def slow(**kwargs):
        await asyncio.sleep(5)

    fake.beta.messages.create = slow
    fake.messages.create = slow
    parent = ToolContext(tenant_id=owner["X-Tenant-Id"], conversation_id=None, contact_id=None, run_id="p-1")
    result = await run_subagent(parent, system="s", prompt="p", tool_names=(), timeout_s=0.05)
    assert result.status == "timeout" and result.run_id
