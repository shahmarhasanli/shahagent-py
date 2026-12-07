"""Workflows: built from input fields, steps and an output template, checked on save, queued and run
by the worker as the member who started them. Claude is faked; the workspace's tools come from a fake
provider standing in for API tools."""

import json
from datetime import timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, select, update

from app.core.tenancy import tenant_session
from app.db import utcnow
from app.features.ai import agent
from app.features.ai import tools as ai_tools
from app.features.ai.models import AiRun
from app.features.ai.tools import STAFF, Tool, ToolError
from app.features.workflows import service
from app.features.workflows.models import WorkflowRun
from app.features.workflows.worker import worker
from app.features.workspaces.models import Membership
from tests.conftest import headers_of, response, text_block, tool_block
from tests.test_hardening import _second_workspace

LOOKUP, REFUND, FAIL, PAUSE, REPORT = "shop_get_order", "shop_refund", "shop_fail", "shop_pause", "shop_report"


def _schema(**props) -> dict:
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


ORDER = _schema(order_id={"type": "string"})
AMOUNT = _schema(order_id={"type": "string"}, amount={"type": "number"})


@pytest.fixture(autouse=True)
def shop(monkeypatch):
    """Staff API tools; `received` records what each tool was called with."""
    received: dict[str, list] = {}

    def recorder(name, answer):
        async def handler(ctx, args):
            received.setdefault(name, []).append(args)
            return await answer(ctx, args)

        return handler

    async def lookup(ctx, args):
        return json.dumps({"order_id": args["order_id"], "status": "shipped"})

    async def refund(ctx, args):
        return json.dumps({"refunded": args["amount"]})

    async def fail(ctx, args):
        raise ToolError(ToolError.BUSINESS, "The shop refused it")

    async def pause(ctx, args):  # staff press Cancel while this step runs
        async with tenant_session(ctx.tenant_id) as db:
            await db.execute(update(WorkflowRun).values(cancel_requested=True))
            await db.commit()
        return "paused"

    def tool(name, schema, answer, **extra):
        return Tool(name, f"{name} tool.", schema, recorder(name, answer), frozenset({STAFF}), source="api", **extra)

    async def provide(db):
        return [
            tool(LOOKUP, ORDER, lookup),
            tool(REFUND, AMOUNT, refund, read_only=False),
            tool(FAIL, ORDER, fail),
            tool(PAUSE, ORDER, pause),
            tool(REPORT, ORDER, lookup, permissions=("tools.read",)),
        ]

    monkeypatch.setattr(ai_tools, "_PROVIDERS", [*ai_tools._PROVIDERS, provide])
    return received


def lookup_step(key="lookup", **extra) -> dict:
    return {"key": key, "kind": "tool", "tool_name": LOOKUP, "arguments": {"order_id": "{{input.order_id}}"}, **extra}


def classify_step(**extra) -> dict:
    return {
        "key": "classify",
        "kind": "ai",
        "instructions": "Classify the complaint.",
        "prompt": "Order: {{steps.lookup.output}}\nMessage: {{input.message}}",
        "output_fields": [{"name": "category"}, {"name": "urgent", "type": "boolean"}],
        **extra,
    }


FIELDS = [{"name": "order_id"}, {"name": "message"}]


async def _create(client, headers, **extra) -> dict:
    body = {"name": "Order triage", "input_fields": FIELDS, "steps": [lookup_step()], **extra}
    r = await client.post("/api/workflows", headers=headers, json=body)
    assert r.status_code == 201, r.text
    return r.json()


async def _run(client, headers, wf, input_=None) -> dict:
    """Start a run, let the worker run it, and return its final state."""
    r = await client.post(
        f"/api/workflows/{wf['id']}/runs",
        headers=headers,
        json={"input": input_ or {"order_id": "A-1", "message": "Where is it?"}},
    )
    assert r.status_code == 202, r.text
    assert r.json()["status"] == "queued"
    await worker.drain()
    return (await client.get(f"/api/workflows/runs/{r.json()['id']}", headers=headers)).json()


# ---------- saving ----------


async def test_a_workflow_is_saved_with_a_slug_and_can_be_edited_and_deleted(client, owner):
    wf = await _create(client, owner)
    assert wf["slug"] == "order-triage" and wf["is_active"] and wf["warnings"] == []
    r = await client.post("/api/workflows", headers=owner, json={"name": "Order triage"})
    assert r.status_code == 409  # the slug is taken
    r = await client.patch(
        f"/api/workflows/{wf['id']}", headers=owner, json={"steps": [lookup_step(), classify_step()]}
    )
    assert r.status_code == 200 and [s["key"] for s in r.json()["steps"]] == ["lookup", "classify"]
    assert [w["id"] for w in (await client.get("/api/workflows", headers=owner)).json()] == [wf["id"]]
    assert (await client.delete(f"/api/workflows/{wf['id']}", headers=owner)).status_code == 204
    assert (await client.get(f"/api/workflows/{wf['id']}", headers=owner)).status_code == 404


@pytest.mark.parametrize(
    "steps, output, detail",
    [
        ([classify_step(), lookup_step()], "", "earlier step"),  # classify reads lookup, which comes later
        ([lookup_step(arguments={"order_id": "{{input.nope}}"})], "", "isn't an input field"),
        ([lookup_step(), lookup_step()], "", "already uses the key"),
        ([{"key": "x", "kind": "tool", "tool_name": "nope"}], "", "unknown or unpublished"),
        ([lookup_step(arguments={"order_id": "1", "extra": "2"})], "", "takes no argument"),
        ([lookup_step()], "{{steps.missing.output}}", "earlier step"),
        ([lookup_step()], "{{secrets.key}}", "must start with"),
    ],
)
async def test_a_definition_that_cannot_run_is_refused(client, owner, steps, output, detail):
    r = await client.post(
        "/api/workflows",
        headers=owner,
        json={"name": "Bad", "input_fields": FIELDS, "steps": steps, "output": output},
    )
    assert r.status_code == 422 and detail in r.json()["detail"]


async def test_the_step_catalog_lists_tools_and_whether_the_caller_may_use_them(client, owner, teammate):
    catalog = {t["name"]: t for t in (await client.get("/api/workflows/step-catalog", headers=owner)).json()}
    assert catalog[LOOKUP]["usable"] and catalog[LOOKUP]["input_schema"] == ORDER
    assert not catalog[REFUND]["read_only"] and catalog["search_knowledge_base"]["source"] == "builtin"
    assert "verify_customer" not in catalog  # customer-only: a workflow run acts as a team member
    agent_member = await teammate()
    role = (
        await client.post("/api/roles", headers=owner, json={"name": "Flows", "permissions": ["workflows.read"]})
    ).json()["id"]
    await client.put(f"/api/roles/members/{agent_member['user_id']}", headers=owner, json={"role_ids": [role]})
    theirs = {
        t["name"]: t for t in (await client.get("/api/workflows/step-catalog", headers=headers_of(agent_member))).json()
    }
    assert not theirs[REPORT]["usable"]  # needs tools.read


async def test_workflows_are_workspace_scoped(client, owner):
    wf = await _create(client, owner)
    run = await _run(client, owner, wf)
    other = await _second_workspace(client)
    assert (await client.get("/api/workflows", headers=other)).json() == []
    for method, path in [
        ("get", f"/api/workflows/{wf['id']}"),
        ("patch", f"/api/workflows/{wf['id']}"),
        ("delete", f"/api/workflows/{wf['id']}"),
        ("post", f"/api/workflows/{wf['id']}/runs"),
        ("get", f"/api/workflows/{wf['id']}/runs"),
        ("get", f"/api/workflows/runs/{run['id']}"),
        ("post", f"/api/workflows/runs/{run['id']}/cancel"),
    ]:
        kwargs = {"json": {}} if method in ("post", "patch") else {}
        r = await getattr(client, method)(path, headers=other, **kwargs)
        assert r.status_code == 404, (method, path)


async def test_reading_needs_workflows_read_and_running_needs_workflows_manage(client, owner, teammate):
    wf = await _create(client, owner)
    member = await teammate()
    assert (await client.get("/api/workflows", headers=headers_of(member))).status_code == 403
    role = (
        await client.post("/api/roles", headers=owner, json={"name": "Viewer", "permissions": ["workflows.read"]})
    ).json()["id"]
    await client.put(f"/api/roles/members/{member['user_id']}", headers=owner, json={"role_ids": [role]})
    assert (await client.get("/api/workflows", headers=headers_of(member))).status_code == 200
    r = await client.post(f"/api/workflows/{wf['id']}/runs", headers=headers_of(member), json={"input": {}})
    assert r.status_code == 403


# ---------- running ----------


async def test_steps_pass_values_along_and_the_output_is_rendered(client, owner, fake_claude, shop):
    wf = await _create(
        client,
        owner,
        steps=[
            lookup_step(),
            classify_step(),
            {
                "key": "refund",
                "kind": "tool",
                "tool_name": REFUND,
                "arguments": {"order_id": "{{input.order_id}}", "amount": 1},
                "condition": {"value": "{{steps.classify.output.category}}", "op": "equals", "compare": "refund"},
            },
        ],
        output="{{steps.classify.output}}",
    )
    fake = fake_claude(response([text_block(json.dumps({"category": "delivery", "urgent": True}))]))
    run = await _run(client, owner, wf)

    assert run["status"] == "completed", run
    assert run["output"] == {"category": "delivery", "urgent": True}
    assert [s["status"] for s in run["steps"]] == ["completed", "completed", "skipped"]
    assert shop[LOOKUP] == [{"order_id": "A-1"}] and REFUND not in shop
    prompt = fake.calls[0]["messages"][0]["content"]
    assert '<data>{"order_id": "A-1", "status": "shipped"}</data>' in prompt and "<data>Where is it?</data>" in prompt
    assert "Classify the complaint." in json.dumps(fake.calls[0]["system"])
    assert fake.calls[0]["output_config"]["format"]["type"] == "json_schema"
    ai_step = run["steps"][1]
    async with tenant_session(owner["X-Tenant-Id"]) as db:
        ai_run = await db.get(AiRun, ai_step["ai_run_id"])
    assert ai_run.purpose == "workflow" and ai_run.workflow_run_id == run["id"]
    assert run["billed_tokens"] == ai_step["billed_tokens"] > 0


async def test_a_single_reference_keeps_its_type(client, owner, shop):
    wf = await _create(
        client,
        owner,
        input_fields=[{"name": "order_id"}, {"name": "amount", "type": "number"}],
        steps=[
            {
                "key": "refund",
                "kind": "tool",
                "tool_name": REFUND,
                "arguments": {"order_id": "{{input.order_id}}", "amount": "{{input.amount}}"},
            }
        ],
    )
    run = await _run(client, owner, wf, {"order_id": "A-1", "amount": 12.5})
    assert run["status"] == "completed" and shop[REFUND] == [{"order_id": "A-1", "amount": 12.5}]
    assert run["output"] == {"refunded": 12.5}  # no output template: the last step's output


async def test_a_subagent_works_as_a_tool_step(client, owner, fake_claude):
    sub = (
        await client.post(
            "/api/subagents", headers=owner, json={"display_name": "Orders helper", "tool_names": [LOOKUP]}
        )
    ).json()
    await client.patch(f"/api/subagents/{sub['id']}", headers=owner, json={"published": True})
    wf = await _create(
        client,
        owner,
        steps=[
            {
                "key": "ask",
                "kind": "tool",
                "tool_name": sub["name"],
                "arguments": {"request": "Status of {{input.order_id}}?"},
            }
        ],
    )
    fake = fake_claude(
        response([tool_block("c1", LOOKUP, {"order_id": "A-1"})], stop_reason="tool_use"),
        response([text_block(json.dumps({"answer": "A-1 has shipped.", "findings": [], "conflicts": [], "gaps": []}))]),
    )
    run = await _run(client, owner, wf)
    assert run["status"] == "completed" and run["output"]["answer"] == "A-1 has shipped."
    assert "Status of A-1?" in fake.calls[0]["messages"][0]["content"]


async def test_a_failing_step_stops_the_run_unless_it_may_continue(client, owner):
    stop = await _create(client, owner, steps=[lookup_step("first", tool_name=FAIL), lookup_step("second")])
    run = await _run(client, owner, stop)
    assert run["status"] == "failed" and "The shop refused it" in run["error"]
    assert [s["key"] for s in run["steps"]] == ["first"]

    go_on = await _create(
        client,
        owner,
        name="Lenient",
        steps=[lookup_step("first", tool_name=FAIL, on_error="continue"), lookup_step("second")],
    )
    run = await _run(client, owner, go_on)
    assert run["status"] == "completed" and [s["status"] for s in run["steps"]] == ["failed", "completed"]


async def test_input_that_doesnt_match_the_fields_is_refused_before_queueing(client, owner):
    wf = await _create(client, owner)
    r = await client.post(f"/api/workflows/{wf['id']}/runs", headers=owner, json={"input": {"order_id": 7}})
    assert r.status_code == 422
    assert (await client.get(f"/api/workflows/{wf['id']}/runs", headers=owner)).json() == []


async def test_a_reached_ai_limit_fails_the_ai_step(client, owner, fake_claude, monkeypatch):
    fake = fake_claude()

    async def spent(db, settings):
        return SimpleNamespace(exceeded=True, describe_limit=lambda: "monthly AI token limit")

    monkeypatch.setattr(agent, "monthly_usage", spent)
    wf = await _create(client, owner, steps=[lookup_step(), classify_step()])
    run = await _run(client, owner, wf)
    assert run["status"] == "failed" and "token limit" in run["steps"][1]["error"] and fake.calls == []


async def test_cancel_stops_a_queued_run_at_once_and_a_running_one_before_its_next_step(client, owner, shop):
    wf = await _create(client, owner)
    queued = (
        await client.post(
            f"/api/workflows/{wf['id']}/runs", headers=owner, json={"input": {"order_id": "A", "message": "m"}}
        )
    ).json()
    r = await client.post(f"/api/workflows/runs/{queued['id']}/cancel", headers=owner)
    assert r.json()["status"] == "cancelled"
    assert await worker.drain() == 0
    assert (await client.post(f"/api/workflows/runs/{queued['id']}/cancel", headers=owner)).status_code == 409

    pausing = await _create(
        client, owner, name="Pausing", steps=[lookup_step("first", tool_name=PAUSE), lookup_step("second")]
    )
    run = await _run(client, owner, pausing)
    assert run["status"] == "cancelled" and [s["key"] for s in run["steps"]] == ["first"]
    assert LOOKUP not in shop


async def test_an_interrupted_run_is_marked_failed_and_not_run_again(client, owner, shop):
    wf = await _create(client, owner)
    r = await client.post(
        f"/api/workflows/{wf['id']}/runs", headers=owner, json={"input": {"order_id": "A", "message": "m"}}
    )
    run_id, _ = await service.claim_next_run()  # a worker took it, then crashed
    async with tenant_session(owner["X-Tenant-Id"]) as db:
        await db.execute(update(WorkflowRun).values(locked_at=utcnow() - timedelta(hours=2)))
        await db.commit()
    await worker.maintain()
    assert await worker.drain() == 0
    run = (await client.get(f"/api/workflows/runs/{r.json()['id']}", headers=owner)).json()
    assert run_id == run["id"] and run["status"] == "failed" and "Interrupted" in run["error"]
    assert LOOKUP not in shop


async def _flow_member(client, owner, teammate, *extra_permissions) -> tuple[dict, str]:
    member = await teammate()
    role = (
        await client.post(
            "/api/roles",
            headers=owner,
            json={"name": "Flow builder", "permissions": ["workflows.read", "workflows.manage", *extra_permissions]},
        )
    ).json()["id"]
    await client.put(f"/api/roles/members/{member['user_id']}", headers=owner, json={"role_ids": [role]})
    return member, role


async def test_a_run_uses_the_permissions_the_member_has_when_it_executes(client, owner, teammate, shop):
    member, _ = await _flow_member(client, owner, teammate, "tools.read")
    wf = await _create(
        client,
        headers_of(member),
        steps=[{"key": "r", "kind": "tool", "tool_name": REPORT, "arguments": {"order_id": "{{input.order_id}}"}}],
    )
    r = await client.post(
        f"/api/workflows/{wf['id']}/runs", headers=headers_of(member), json={"input": {"order_id": "A", "message": "m"}}
    )
    assert r.status_code == 202
    # Before the worker gets to it, the member loses tools.read.
    await client.put(f"/api/roles/members/{member['user_id']}", headers=owner, json={"role_ids": []})
    await worker.drain()
    run = (await client.get(f"/api/workflows/runs/{r.json()['id']}", headers=owner)).json()
    assert run["status"] == "failed" and "isn't available" in run["steps"][0]["error"] and REPORT not in shop


async def test_a_run_started_by_someone_who_left_fails(client, owner, teammate):
    member, _ = await _flow_member(client, owner, teammate)
    wf = await _create(client, headers_of(member))
    r = await client.post(
        f"/api/workflows/{wf['id']}/runs", headers=headers_of(member), json={"input": {"order_id": "A", "message": "m"}}
    )
    async with tenant_session(owner["X-Tenant-Id"]) as db:
        await db.execute(delete(Membership).where(Membership.user_id == member["user_id"]))
        await db.commit()
    await worker.drain()
    run = (await client.get(f"/api/workflows/runs/{r.json()['id']}", headers=owner)).json()
    assert run["status"] == "failed" and "no longer in the workspace" in run["error"]
    async with tenant_session(owner["X-Tenant-Id"]) as db:
        assert (await db.scalar(select(WorkflowRun.status).where(WorkflowRun.id == run["id"]))) == "failed"
