"""Refunds above the AI limit: the customer reply pauses (LangGraph interrupt, state saved in the
workspace's checkpoint tables) until a team member approves or declines, then the AI tells the
customer."""

from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select, update

from app.core.tenancy import tenant_session
from app.features.ai.models import AiGraphCheckpoint, AiRun
from tests.conftest import headers_of, response, text_block, tool_block
from tests.test_agent_tools import EMAIL, PHONE, _notes, _refund, _start
from tests.test_hardening import _second_workspace

HOLDING = "A colleague is reviewing your refund; I'll reply here once they decide."


async def _paused(client, owner, fake_claude, amount=500):
    """A conversation whose AI reply is waiting for approval of a refund of `amount` AZN."""
    _, conv = await _start(client, owner, body=f"Refund {amount} AZN for the surgery please")
    fake = fake_claude(
        response([tool_block("v", "verify_customer", {"email": EMAIL, "phone": PHONE})], stop_reason="tool_use"),
        response([_refund("r", amount, reference="SURG-1")], stop_reason="tool_use"),
        response([text_block(HOLDING)]),
    )
    r = await client.post(f"/api/ai/conversations/{conv['id']}/reply", headers=owner)
    assert r.status_code == 200, r.text
    run = (await client.get(f"/api/ai/conversations/{conv['id']}/runs", headers=owner)).json()[0]
    return conv, run, fake


async def _decide(client, headers, run_id, approve=True, note=None):
    return await client.post(
        f"/api/ai/runs/{run_id}/approval", headers=headers, json={"approve": approve, "note": note}
    )


async def _checkpoints(tenant_id: str) -> int:
    async with tenant_session(tenant_id) as db:
        return await db.scalar(select(func.count()).select_from(AiGraphCheckpoint))


async def _messages(client, owner, conv):
    return (await client.get(f"/api/conversations/{conv['id']}/messages", headers=owner)).json()


async def test_a_refund_over_the_limit_waits_for_approval_with_a_holding_reply(client, owner, fake_claude):
    conv, run, fake = await _paused(client, owner, fake_claude)
    assert run["status"] == "awaiting_approval"
    messages = await _messages(client, owner, conv)
    assert [m["body"] for m in messages if m["sender_type"] == "ai"] == [HOLDING]
    card = next(m for m in messages if (m.get("meta") or {}).get("event") == "refund_approval")
    assert card["is_internal"] and card["meta"]["run_id"] == run["id"] and card["meta"]["amount"] == 500.0
    assert not any("Refund request for staff" in n for n in await _notes(client, owner, conv))  # nothing filed
    c = (await client.get(f"/api/conversations/{conv['id']}", headers=owner)).json()
    assert c["is_ai_muted"] is False  # the AI carries on after the decision
    assert await _checkpoints(owner["X-Tenant-Id"]) >= 1


async def test_approving_files_the_refund_and_the_ai_tells_the_customer(client, owner, fake_claude):
    conv, run, fake = await _paused(client, owner, fake_claude)
    fake.scripted.append(response([text_block("Good news: your refund of 500 AZN is approved.")]))
    r = await _decide(client, owner, run["id"], note="Checked the invoice")
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "completed" and "approved" in r.json()["reply"]["body"]

    decision = fake.calls[-1]["messages"][-1]
    assert decision["role"] == "user" and "<staff_decision>" in str(decision["content"])
    assert "Checked the invoice" in str(decision["content"])
    notes = await _notes(client, owner, conv)
    assert any(
        n.startswith("Refund request for staff to process: 500.00 AZN") and "Approved by Owner" in n for n in notes
    )
    assert any(n.startswith("Refund approved by Owner") for n in notes)

    runs = (await client.get(f"/api/ai/conversations/{conv['id']}/runs", headers=owner)).json()
    assert len(runs) == 1 and runs[0]["status"] == "completed"
    assert runs[0]["output_tokens"] == 80  # the paused part and the resumed part
    assert await _checkpoints(owner["X-Tenant-Id"]) == 0  # nothing kept once it's done


async def test_declining_files_nothing_and_the_ai_explains(client, owner, fake_claude):
    conv, run, fake = await _paused(client, owner, fake_claude)
    fake.scripted.append(response([text_block("Sorry, the team couldn't approve this refund.")]))
    r = await _decide(client, owner, run["id"], approve=False, note="Outside the refund window")
    assert r.status_code == 200 and "couldn't approve" in r.json()["reply"]["body"]
    assert "declined" in str(fake.calls[-1]["messages"][-1]["content"])
    notes = await _notes(client, owner, conv)
    assert not any("Refund request for staff" in n for n in notes)
    assert any(n == "Refund declined by Owner. Note: Outside the refund window" for n in notes)


async def test_a_refund_is_decided_only_once(client, owner, fake_claude):
    conv, run, fake = await _paused(client, owner, fake_claude)
    fake.scripted.append(response([text_block("Approved.")]))
    assert (await _decide(client, owner, run["id"])).status_code == 200
    assert (await _decide(client, owner, run["id"], approve=False)).status_code == 409
    notes = await _notes(client, owner, conv)
    assert sum("Refund request for staff" in n for n in notes) == 1


async def test_deciding_needs_the_refunds_approve_permission(client, owner, teammate, fake_claude):
    _, run, fake = await _paused(client, owner, fake_claude)
    agent = await teammate()
    assert (await _decide(client, headers_of(agent), run["id"])).status_code == 403

    role = (
        await client.post("/api/roles", headers=owner, json={"name": "Billing", "permissions": ["refunds.approve"]})
    ).json()
    await client.put(f"/api/roles/members/{agent['user_id']}", headers=owner, json={"role_ids": [role["id"]]})
    fake.scripted.append(response([text_block("Approved.")]))
    assert (await _decide(client, headers_of(agent), run["id"])).status_code == 200


async def test_another_workspace_cannot_decide_or_see_the_paused_run(client, owner, fake_claude):
    _, run, _ = await _paused(client, owner, fake_claude)
    other = await _second_workspace(client)
    assert (await _decide(client, other, run["id"])).status_code == 404
    assert await _checkpoints((await client.get("/api/workspace", headers=other)).json()["id"]) == 0
    assert (await _decide(client, owner, "no-such-run")).status_code == 404


async def test_a_run_that_isnt_waiting_cant_be_decided(client, owner, fake_claude):
    _, conv = await _start(client, owner)
    fake_claude(response([text_block("Hello")]))
    await client.post(f"/api/ai/conversations/{conv['id']}/reply", headers=owner)
    run = (await client.get(f"/api/ai/conversations/{conv['id']}/runs", headers=owner)).json()[0]
    assert (await _decide(client, owner, run["id"])).status_code == 409
    assert await _checkpoints(owner["X-Tenant-Id"]) == 0  # finished runs keep no state


async def test_an_expired_approval_goes_to_a_human(client, owner, fake_claude):
    conv, run, fake = await _paused(client, owner, fake_claude)
    async with tenant_session(owner["X-Tenant-Id"]) as db:
        await db.execute(
            update(AiRun).where(AiRun.id == run["id"]).values(created_at=datetime.now(UTC) - timedelta(hours=49))
        )
        await db.commit()
    r = await _decide(client, owner, run["id"])
    assert r.status_code == 409 and "expired" in r.json()["detail"]
    c = (await client.get(f"/api/conversations/{conv['id']}", headers=owner)).json()
    assert c["is_ai_muted"] is True and c["status"] == "pending_human"
    notes = await _notes(client, owner, conv)
    assert not any("Refund request for staff" in n for n in notes)
    assert any(n.startswith("Refund approval expired after 48 hours") for n in notes)  # closes the card
    runs = (await client.get(f"/api/ai/conversations/{conv['id']}/runs", headers=owner)).json()
    assert runs[0]["status"] == "approval_expired" and await _checkpoints(owner["X-Tenant-Id"]) == 0


async def test_a_refund_within_the_limit_is_filed_without_waiting(client, owner, fake_claude):
    _, conv = await _start(client, owner)
    fake_claude(
        response([tool_block("v", "verify_customer", {"email": EMAIL, "phone": PHONE})], stop_reason="tool_use"),
        response([_refund("r", 40)], stop_reason="tool_use"),
        response([text_block("Filed.")]),
    )
    await client.post(f"/api/ai/conversations/{conv['id']}/reply", headers=owner)
    run = (await client.get(f"/api/ai/conversations/{conv['id']}/runs", headers=owner)).json()[0]
    assert run["status"] == "completed"
    assert any("Refund request for staff to process: 40.00 AZN" in n for n in await _notes(client, owner, conv))
