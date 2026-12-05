"""Each AI run records how long it took, its model calls, its last finish reason and a timed list
of steps (model calls, tools, the wait for staff approval), shown in the inbox run log."""

from tests.conftest import response, text_block, tool_block
from tests.test_agent_tools import EMAIL, PHONE, _refund, _start
from tests.test_model_layer import _runs
from tests.test_refund_approval import _decide, _paused


async def _reply(client, owner, conv):
    r = await client.post(f"/api/ai/conversations/{conv['id']}/reply", headers=owner)
    assert r.status_code == 200, r.text


async def test_a_tool_using_run_records_timed_model_and_tool_steps(client, owner, fake_claude):
    _, conv = await _start(client, owner)
    fake_claude(
        response([tool_block("v", "verify_customer", {"email": EMAIL, "phone": PHONE})], stop_reason="tool_use"),
        response([text_block("You're verified.")]),
    )
    await _reply(client, owner, conv)
    run = (await _runs(client, owner, conv))[0]
    assert [s["kind"] for s in run["steps"]] == ["model", "tool", "model"]
    assert run["model_calls"] == 2 and run["finish"] == "done"
    assert run["steps"][1]["name"] == "verify_customer" and run["steps"][1]["ok"] is True
    assert run["steps"][0]["finish"] == "tools" and run["steps"][0]["output"] == 20
    assert sum(s["ms"] for s in run["steps"]) <= run["duration_ms"]


async def test_a_failed_tool_records_its_error_category(client, owner, fake_claude):
    _, conv = await _start(client, owner)
    fake_claude(
        response([_refund("r", 40)], stop_reason="tool_use"),  # not verified yet: the hook blocks it
        response([text_block("I need to verify you first.")]),
    )
    await _reply(client, owner, conv)
    tool = next(s for s in (await _runs(client, owner, conv))[0]["steps"] if s["kind"] == "tool")
    assert tool["name"] == "request_refund" and tool["ok"] is False and tool["error_category"]


async def test_a_paused_and_resumed_run_keeps_the_steps_of_both_parts(client, owner, fake_claude):
    conv, run, fake = await _paused(client, owner, fake_claude)
    assert run["model_calls"] == 3 and [s["kind"] for s in run["steps"]][-1] == "model"
    paused_ms = run["duration_ms"]
    fake.scripted.append(response([text_block("Approved, it's filed.")]))
    assert (await _decide(client, owner, run["id"])).status_code == 200

    run = (await _runs(client, owner, conv))[0]
    kinds = [s["kind"] for s in run["steps"]]
    assert kinds == ["model", "tool", "model", "tool", "model", "approval", "model"]
    approval = run["steps"][5]
    assert approval["decision"] == "approved" and approval["waited_s"] >= 0
    assert run["model_calls"] == 4 and run["duration_ms"] >= paused_ms and run["finish"] == "done"
