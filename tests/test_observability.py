"""Log lines carry the request, workspace and AI run they belong to, and every response carries
its request ID."""

import json
import logging

from app.core.observability import JsonFormatter, bound
from tests.conftest import response, text_block
from tests.test_ai_drafts import _conversation
from tests.test_model_layer import _runs


async def test_every_response_carries_a_request_id_and_a_given_one_is_echoed(client, owner):
    made = await client.get("/api/workspace", headers=owner)
    assert len(made.headers["x-request-id"]) >= 16
    given = await client.get("/api/workspace", headers={**owner, "X-Request-Id": "trace-abc-123"})
    assert given.headers["x-request-id"] == "trace-abc-123"


async def test_log_lines_of_an_ai_run_carry_its_workspace_and_run(client, owner, fake_claude, caplog):
    _, conv = await _conversation(client, owner)
    fake_claude(TypeError("boom"))  # a bug, logged with the run's IDs
    with caplog.at_level(logging.WARNING, logger="app.features.ai.agent"):
        await client.post(f"/api/ai/conversations/{conv['id']}/reply", headers={**owner, "X-Request-Id": "req-1"})
    run = (await _runs(client, owner, conv))[0]
    record = next(r for r in caplog.records if r.name == "app.features.ai.agent")
    assert (record.tenant_id, record.run_id, record.request_id) == (owner["X-Tenant-Id"], run["id"], "req-1")


async def test_a_finished_run_does_not_label_later_lines_of_another_request(client, owner, fake_claude, caplog):
    _, conv = await _conversation(client, owner)
    fake_claude(response([text_block("Hi")]))
    await client.post(f"/api/ai/conversations/{conv['id']}/reply", headers=owner)
    with caplog.at_level(logging.INFO):
        logging.getLogger("app.test").info("outside any request")
    assert caplog.records[-1].run_id is None and caplog.records[-1].request_id is None


def test_json_logs_are_one_object_per_line_with_the_ids():
    with bound(request_id="r1", tenant_id="t1", run_id="u1"):
        record = logging.getLogger("app.test").makeRecord("app.test", logging.INFO, __file__, 1, "Hi %s", ("x",), None)
    line = JsonFormatter().format(record)
    assert "\n" not in line
    data = json.loads(line)
    assert data["message"] == "Hi x" and (data["request_id"], data["tenant_id"], data["run_id"]) == ("r1", "t1", "u1")
