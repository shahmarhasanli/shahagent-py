"""A task is an agent run with no conversation (a workflow's AI step): it acts as a team member with
only its own tools, can return JSON to a schema, is saved with purpose workflow and counts towards
the limits. Claude is faked; a fake provider stands in for the workspace's tools."""

import json
from types import SimpleNamespace

import pytest

from app.core.tenancy import tenant_session
from app.features.ai import agent
from app.features.ai import tools as ai_tools
from app.features.ai.models import AiRun
from app.features.ai.service import run_task
from app.features.ai.tools import STAFF, Actor, Tool
from tests.conftest import response, text_block, tool_block
from tests.test_ai_drafts import _offered

LOOKUP = "shop_get_order"
SECRET = "shop_admin_report"
ORDER_SCHEMA = {
    "type": "object",
    "properties": {"order_id": {"type": "string"}},
    "required": ["order_id"],
    "additionalProperties": False,
}
VERDICT = {
    "type": "object",
    "properties": {"category": {"type": "string"}, "urgent": {"type": "boolean"}},
    "required": ["category", "urgent"],
    "additionalProperties": False,
}
MEMBER = Actor(user_id="member-1", permissions=frozenset({"knowledge.read"}))


@pytest.fixture(autouse=True)
def shop(monkeypatch):
    async def lookup(ctx, args):
        return json.dumps({"order_id": args["order_id"], "status": "shipped"})

    async def provide(db):
        return [
            Tool(LOOKUP, "Look up an order.", ORDER_SCHEMA, lookup, frozenset({STAFF}), source="api"),
            Tool(
                SECRET,
                "Admin report.",
                ORDER_SCHEMA,
                lookup,
                frozenset({STAFF}),
                permissions=("ai.manage",),
                source="api",
            ),
        ]

    monkeypatch.setattr(ai_tools, "_PROVIDERS", [*ai_tools._PROVIDERS, provide])


async def _run(tenant_id: str, run_id: str) -> AiRun:
    async with tenant_session(tenant_id) as db:
        return await db.get(AiRun, run_id)


async def test_a_task_uses_only_its_tools_and_is_saved_as_a_workflow_run(owner, fake_claude):
    tenant = owner["X-Tenant-Id"]
    fake = fake_claude(
        response([tool_block("c1", LOOKUP, {"order_id": "A-1"})], stop_reason="tool_use"),
        response([text_block("A-1 has shipped.")]),
    )
    result = await run_task(
        tenant,
        actor=MEMBER,
        system="You check orders.",
        prompt="Status of A-1?",
        tool_names=(LOOKUP,),
        workflow_run_id="wf-run-1",
    )
    assert result.status == "completed" and result.text == "A-1 has shipped." and result.output is None
    assert _offered(fake.calls[0]) == {LOOKUP}
    assert [c["tool"] for c in result.tool_log] == [LOOKUP]
    run = await _run(tenant, result.run_id)
    assert run.purpose == "workflow" and run.workflow_run_id == "wf-run-1" and run.conversation_id is None
    assert run.acting_user_id == "member-1" and run.billed_tokens > 0


async def test_a_task_with_an_output_schema_returns_json_and_counts_both_calls(owner, fake_claude):
    tenant = owner["X-Tenant-Id"]
    fake = fake_claude(
        response([tool_block("c1", LOOKUP, {"order_id": "A-1"})], stop_reason="tool_use"),
        response([text_block("It's a delivery complaint and it's urgent.")]),
        response([text_block(json.dumps({"category": "delivery", "urgent": True}))]),
    )
    result = await run_task(
        tenant,
        actor=MEMBER,
        system="Classify.",
        prompt="Where is my order A-1?!",
        tool_names=(LOOKUP,),
        output_schema=VERDICT,
    )
    assert result.status == "completed" and result.output == {"category": "delivery", "urgent": True}
    assert fake.calls[2]["output_config"]["format"]["type"] == "json_schema"
    run = await _run(tenant, result.run_id)
    assert run.model_calls == 3 and [s["finish"] for s in run.steps if s["kind"] == "model"][-1] == "structured"


async def test_a_task_without_tools_makes_one_structured_call(owner, fake_claude):
    fake = fake_claude(response([text_block(json.dumps({"category": "billing", "urgent": False}))]))
    result = await run_task(
        owner["X-Tenant-Id"], actor=MEMBER, system="Classify.", prompt="Invoice question", output_schema=VERDICT
    )
    assert result.output == {"category": "billing", "urgent": False}
    assert len(fake.calls) == 1 and "tools" not in fake.calls[0]


async def test_json_that_doesnt_match_fails_the_task(owner, fake_claude):
    fake_claude(response([text_block("not json")]))
    result = await run_task(owner["X-Tenant-Id"], actor=MEMBER, system="Classify.", prompt="x", output_schema=VERDICT)
    assert result.status == "error" and result.output is None and result.error


async def test_a_staff_member_cannot_reach_a_tool_they_lack_permission_for(owner, fake_claude):
    fake = fake_claude(response([text_block("Done")]))
    await run_task(owner["X-Tenant-Id"], actor=MEMBER, system="s", prompt="p", tool_names=(LOOKUP, SECRET))
    assert _offered(fake.calls[0]) == {LOOKUP}


async def test_a_reached_limit_stops_a_task_before_any_model_call(owner, fake_claude, monkeypatch):
    fake = fake_claude()

    async def spent(db, settings):
        return SimpleNamespace(exceeded=True, describe_limit=lambda: "monthly AI token limit")

    monkeypatch.setattr(agent, "monthly_usage", spent)
    result = await run_task(owner["X-Tenant-Id"], actor=MEMBER, system="s", prompt="p")
    assert result.status == "budget_exceeded" and "token limit" in result.error
    assert fake.calls == []
