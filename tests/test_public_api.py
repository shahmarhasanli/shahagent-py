"""The public API (/api/v1): a company's system starts a workflow by slug with an API key, waits or
polls for the result, and its runs act as the key (its own permissions, no restricted items)."""

import asyncio

from sqlalchemy import select

from app.config import get_settings
from app.core.tenancy import tenant_session
from app.features.workflows.models import WorkflowRun
from app.features.workflows.worker import worker
from tests.test_api_keys import _key, bearer
from tests.test_hardening import _second_workspace
from tests.test_workflows import FIELDS, LOOKUP, REPORT, _create, lookup_step, shop  # noqa: F401 (fixture)

INPUT = {"order_id": "A-1", "message": "Where is it?"}


async def _start(client, key, slug="order-triage", body=None, **headers):
    return await client.post(
        f"/api/v1/workflows/{slug}/runs", headers={**bearer(key), **headers}, json=body or {"input": INPUT}
    )


async def test_a_key_starts_a_workflow_by_slug_and_polls_the_result(client, owner):
    wf = await _create(client, owner, output="{{steps.lookup.output.status}}")
    key = await _key(client, owner)
    listed = (await client.get("/api/v1/workflows", headers=bearer(key))).json()
    assert [w["slug"] for w in listed] == ["order-triage"]
    assert listed[0]["input_schema"]["required"] == ["order_id", "message"]
    r = await _start(client, key)
    assert r.status_code == 202 and r.json()["status"] == "queued" and r.json()["workflow"] == "order-triage"
    await worker.drain()
    run = (await client.get(f"/api/v1/runs/{r.json()['id']}", headers=bearer(key))).json()
    assert run["status"] == "completed" and run["output"] == "shipped"
    assert run["steps"] == [{"key": "lookup", "name": "lookup", "status": "completed", "error": None}]
    assert "definition" not in run and "tool_calls" not in str(run)
    staff = (await client.get(f"/api/workflows/runs/{run['id']}", headers=owner)).json()
    assert staff["trigger"] == "api" and staff["api_key_name"] == "CRM" and staff["started_by_user_id"] is None
    assert [r["id"] for r in (await client.get(f"/api/workflows/{wf['id']}/runs", headers=owner)).json()] == [run["id"]]
    by_key = (await client.get("/api/workflows/runs", headers=owner, params={"api_key_id": key["id"]})).json()
    assert [r["id"] for r in by_key] == [run["id"]]
    assert (await client.get("/api/workflows/runs", headers=owner, params={"api_key_id": "other"})).json() == []


async def test_wait_returns_the_finished_run(client, owner):
    await _create(client, owner)
    key = await _key(client, owner)

    async def run_soon():
        await asyncio.sleep(0.3)
        await worker.drain()

    r, _ = await asyncio.gather(_start(client, key, body={"input": INPUT, "wait": 10}), run_soon())
    assert r.status_code == 200 and r.json()["status"] == "completed"
    assert r.json()["output"] == {"order_id": "A-1", "status": "shipped"}
    r = await _start(client, key, body={"input": INPUT, "wait": 0.6})  # nobody runs it: gives up
    assert r.status_code == 202 and r.json()["status"] == "queued"


async def test_a_workflow_outside_the_keys_scope_answers_404(client, owner):
    wf = await _create(client, owner)
    other = await _create(client, owner, name="Other flow")
    key = await _key(client, owner, all_workflows=False, workflow_ids=[other["id"]])
    assert (await _start(client, key)).status_code == 404
    assert (await _start(client, key, slug="no-such-flow")).status_code == 404
    assert [w["slug"] for w in (await client.get("/api/v1/workflows", headers=bearer(key))).json()] == ["other-flow"]
    await client.patch(f"/api/workflows/{wf['id']}", headers=owner, json={"is_active": False})
    everything = await _key(client, owner)
    assert (await _start(client, everything)).status_code == 409  # turned off
    assert (await _start(client, everything, slug="other-flow", body={"input": {"order_id": 1}})).status_code == 422


async def test_a_retry_with_the_same_idempotency_key_returns_the_same_run(client, owner):
    await _create(client, owner)
    key = await _key(client, owner)
    first = await _start(client, key, **{"Idempotency-Key": "order-A-1"})
    again = await _start(client, key, **{"Idempotency-Key": "order-A-1"})
    assert first.json()["id"] == again.json()["id"]
    other = await _start(client, key, **{"Idempotency-Key": "order-A-2"})
    assert other.json()["id"] != first.json()["id"]
    async with tenant_session(owner["X-Tenant-Id"]) as db:
        assert len((await db.scalars(select(WorkflowRun))).all()) == 2


async def test_a_keys_run_uses_only_the_tools_its_permissions_allow(client, owner):
    await _create(client, owner, steps=[lookup_step(), lookup_step("report", tool_name=REPORT)])
    key = await _key(client, owner)  # REPORT needs tools.read, which no key can hold
    r = await _start(client, key)
    await worker.drain()
    run = (await client.get(f"/api/v1/runs/{r.json()['id']}", headers=bearer(key))).json()
    assert run["status"] == "failed" and [s["status"] for s in run["steps"]] == ["completed", "failed"]
    assert "isn't available" in run["steps"][1]["error"]


async def test_a_key_never_gets_a_restricted_tool_or_document(client, owner, add_knowledge):
    await add_knowledge("Opening hours", "We open at nine every morning.", visibility="internal")
    secret = await add_knowledge("Salary bands", "Salary bands are secret numbers.", visibility="internal")
    r = await client.put(f"/api/knowledge/documents/{secret['id']}/access", headers=owner, json={"restricted": True})
    assert r.status_code == 200, r.text
    search = {"key": "search", "kind": "tool", "tool_name": "search_knowledge_base"}
    wf = await _create(
        client,
        owner,
        input_fields=[{"name": "q"}],
        steps=[{**search, "arguments": {"queries": ["{{input.q}}"]}}],
    )
    key = await _key(client, owner, permissions=["knowledge.read"])
    found = {}
    for q in ("opening hours", "salary bands"):
        r = await _start(client, key, body={"input": {"q": q}})
        await worker.drain()
        found[q] = str((await client.get(f"/api/v1/runs/{r.json()['id']}", headers=bearer(key))).json()["output"])
    assert "nine" in found["opening hours"] and "secret numbers" not in found["salary bands"]
    manual = await client.post(f"/api/workflows/{wf['id']}/runs", headers=owner, json={"input": {"q": "salary bands"}})
    await worker.drain()
    owners = (await client.get(f"/api/workflows/runs/{manual.json()['id']}", headers=owner)).json()
    assert "secret numbers" in str(owners["output"])  # the owner manages knowledge, so it is there

    await client.put(f"/api/ai/tools/{LOOKUP}/access", headers=owner, json={"restricted": True})
    await _create(client, owner, name="Lookup")
    r = await _start(client, key, slug="lookup")
    await worker.drain()
    assert (await client.get(f"/api/v1/runs/{r.json()['id']}", headers=bearer(key))).json()["status"] == "failed"


async def test_revoking_a_key_fails_its_queued_runs(client, owner):
    await _create(client, owner)
    key = await _key(client, owner)
    r = await _start(client, key)
    await client.post(f"/api/api-keys/{key['id']}/revoke", headers=owner)
    await worker.drain()
    run = (await client.get(f"/api/workflows/runs/{r.json()['id']}", headers=owner)).json()
    assert run["status"] == "failed" and "revoked" in run["error"]


async def test_a_key_sees_and_cancels_only_its_own_runs(client, owner):
    wf = await _create(client, owner)
    mine, theirs = await _key(client, owner), await _key(client, owner, name="ERP")
    run = (await _start(client, mine)).json()
    assert (await client.get(f"/api/v1/runs/{run['id']}", headers=bearer(theirs))).status_code == 404
    assert (await client.post(f"/api/v1/runs/{run['id']}/cancel", headers=bearer(theirs))).status_code == 404
    manual = (await client.post(f"/api/workflows/{wf['id']}/runs", headers=owner, json={"input": INPUT})).json()
    assert (await client.get(f"/api/v1/runs/{manual['id']}", headers=bearer(mine))).status_code == 404
    r = await client.post(f"/api/v1/runs/{run['id']}/cancel", headers=bearer(mine))
    assert r.status_code == 200 and r.json()["status"] == "cancelled"
    assert (await client.post(f"/api/v1/runs/{run['id']}/cancel", headers=bearer(mine))).status_code == 409


async def test_a_key_reaches_only_its_own_workspace(client, owner):
    await _create(client, owner)
    other = await _second_workspace(client)
    their_key = await _key(client, other)
    assert (await _start(client, their_key)).status_code == 404
    assert (await client.get("/api/v1/workflows", headers=bearer(their_key))).json() == []
    run = (await _start(client, await _key(client, owner))).json()
    assert (await client.get(f"/api/v1/runs/{run['id']}", headers=bearer(their_key))).status_code == 404


async def test_too_many_waiting_runs_of_a_key_get_429(client, owner, monkeypatch):
    await _create(client, owner)
    monkeypatch.setattr(get_settings(), "api_key_max_waiting_runs", 2)
    key = await _key(client, owner)
    assert [(await _start(client, key)).status_code for _ in range(2)] == [202, 202]
    r = await _start(client, key)
    assert r.status_code == 429 and r.headers["Retry-After"]
