"""API key webhooks: when a run a key started finishes, a signed event goes to the key's URL, retried
with backoff until it is delivered. Outbound HTTP is a mock transport; no test reaches the network."""

import hashlib
import hmac
import json

import httpx
import pytest

from app.core import outbound
from app.features.api_keys import webhooks
from app.features.api_keys.worker import worker as webhook_worker
from app.features.workflows.worker import worker
from tests.test_api_keys import _key, bearer
from tests.test_hardening import _second_workspace
from tests.test_public_api import INPUT, _start
from tests.test_workflows import _create, shop  # noqa: F401 (fixture)

HOOK = "https://crm.example.com/hooks/shahagent"


class _Receiver:
    def __init__(self):
        self.requests: list[httpx.Request] = []
        self.answers: list[int] = []  # status codes to answer, in order; then 200

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return httpx.Response(self.answers.pop(0) if self.answers else 200)


@pytest.fixture(autouse=True)
def receiver(monkeypatch, secret_key) -> _Receiver:
    r = _Receiver()
    monkeypatch.setattr(outbound, "http_transport", lambda: httpx.MockTransport(r))
    monkeypatch.setattr(webhooks, "RETRY_AFTER", (0, 0, 0, 0))  # retries come due at once
    return r


async def _hooked_key(client, owner) -> tuple[dict, str]:
    key = await _key(client, owner)
    r = await client.patch(f"/api/api-keys/{key['id']}", headers=owner, json={"webhook_url": HOOK})
    assert r.status_code == 200, r.text
    assert r.json()["webhook_secret"].startswith("whsec_") and r.json()["has_webhook_secret"]
    return key, r.json()["webhook_secret"]


def _verified(request: httpx.Request, secret: str) -> dict:
    parts = dict(p.split("=", 1) for p in request.headers["X-ShahAgent-Signature"].split(","))
    expected = hmac.new(secret.encode(), f"{parts['t']}.".encode() + request.content, hashlib.sha256).hexdigest()
    assert hmac.compare_digest(parts["v1"], expected)
    return json.loads(request.content)


async def test_a_finished_run_sends_a_signed_event(client, owner, receiver):
    await _create(client, owner)
    key, secret = await _hooked_key(client, owner)
    run = (await _start(client, key)).json()
    await worker.drain()
    assert await webhook_worker.drain() == 1
    [request] = receiver.requests
    assert str(request.url) == HOOK and request.headers["X-ShahAgent-Event"] == "workflow_run.finished"
    event = _verified(request, secret)
    assert event["id"] == request.headers["X-ShahAgent-Delivery"] and event["event"] == "workflow_run.finished"
    assert event["data"]["id"] == run["id"] and event["data"]["status"] == "completed"
    assert event["data"]["output"] == {"order_id": "A-1", "status": "shipped"}
    [delivery] = (await client.get(f"/api/api-keys/{key['id']}/webhook/deliveries", headers=owner)).json()
    assert delivery["status"] == "delivered" and delivery["attempts"] == 1 and delivery["last_status_code"] == 200


async def test_a_refused_delivery_is_retried_then_delivered(client, owner, receiver):
    await _create(client, owner)
    key, _ = await _hooked_key(client, owner)
    receiver.answers = [500, 503]
    await _start(client, key)
    await worker.drain()
    await webhook_worker.drain()
    assert len(receiver.requests) == 3
    [delivery] = (await client.get(f"/api/api-keys/{key['id']}/webhook/deliveries", headers=owner)).json()
    assert delivery["status"] == "delivered" and delivery["attempts"] == 3


async def test_a_delivery_fails_after_its_last_attempt_and_can_be_retried(client, owner, receiver):
    await _create(client, owner)
    key, _ = await _hooked_key(client, owner)
    receiver.answers = [500] * webhooks.MAX_ATTEMPTS
    await _start(client, key)
    await worker.drain()
    await webhook_worker.drain()
    [delivery] = (await client.get(f"/api/api-keys/{key['id']}/webhook/deliveries", headers=owner)).json()
    assert delivery["status"] == "failed" and delivery["attempts"] == 5 and delivery["last_error"] == "Answered 500"
    r = await client.post(f"/api/api-keys/deliveries/{delivery['id']}/retry", headers=owner)
    assert r.status_code == 200 and r.json()["status"] == "pending"
    await webhook_worker.drain()
    [delivery] = (await client.get(f"/api/api-keys/{key['id']}/webhook/deliveries", headers=owner)).json()
    assert delivery["status"] == "delivered"
    assert (await client.post(f"/api/api-keys/deliveries/{delivery['id']}/retry", headers=owner)).status_code == 409


@pytest.mark.parametrize("url", ["http://crm.example.com/hook", "https://10.0.0.5/hook", "https://127.0.0.1/hook"])
async def test_a_webhook_url_must_be_public_https(client, owner, url):
    key = await _key(client, owner)
    r = await client.patch(f"/api/api-keys/{key['id']}", headers=owner, json={"webhook_url": url})
    assert r.status_code == 422 and "Webhook URL" in r.json()["detail"]


async def test_runs_without_a_webhook_send_nothing(client, owner, receiver):
    wf = await _create(client, owner)
    await _hooked_key(client, owner)
    await client.post(f"/api/workflows/{wf['id']}/runs", headers=owner, json={"input": INPUT})  # a member's run
    plain = await _key(client, owner, name="No hook")
    await _start(client, plain)
    await worker.drain()
    assert await webhook_worker.drain() == 0 and receiver.requests == []


async def test_cancelling_a_queued_run_sends_the_event(client, owner, receiver):
    await _create(client, owner)
    key, secret = await _hooked_key(client, owner)
    run = (await _start(client, key)).json()
    await client.post(f"/api/v1/runs/{run['id']}/cancel", headers=bearer(key))
    await webhook_worker.drain()
    assert _verified(receiver.requests[0], secret)["data"]["status"] == "cancelled"


async def test_a_test_ping_and_a_rotated_secret(client, owner, receiver):
    key, old = await _hooked_key(client, owner)
    r = await client.post(f"/api/api-keys/{key['id']}/webhook/test", headers=owner)
    assert r.json() == {"ok": True, "status_code": 200, "error": None}
    assert _verified(receiver.requests[0], old)["event"] == "ping"
    new = (await client.post(f"/api/api-keys/{key['id']}/webhook/rotate-secret", headers=owner)).json()
    assert new["webhook_secret"] != old
    receiver.answers = [404]
    r = await client.post(f"/api/api-keys/{key['id']}/webhook/test", headers=owner)
    assert r.json() == {"ok": False, "status_code": 404, "error": "Answered 404"}
    _verified(receiver.requests[1], new["webhook_secret"])
    again = (await client.get(f"/api/api-keys/{key['id']}", headers=owner)).json()
    assert again["webhook_secret"] is None  # never shown again


async def test_webhooks_are_workspace_scoped(client, owner):
    await _create(client, owner)
    key, _ = await _hooked_key(client, owner)
    await _start(client, key)
    await worker.drain()
    other = await _second_workspace(client)
    for method, path in [
        ("get", f"/api/api-keys/{key['id']}/webhook/deliveries"),
        ("post", f"/api/api-keys/{key['id']}/webhook/test"),
        ("post", f"/api/api-keys/{key['id']}/webhook/rotate-secret"),
    ]:
        assert (await getattr(client, method)(path, headers=other)).status_code == 404
    [delivery] = (await client.get(f"/api/api-keys/{key['id']}/webhook/deliveries", headers=owner)).json()
    assert (await client.post(f"/api/api-keys/deliveries/{delivery['id']}/retry", headers=other)).status_code == 404
