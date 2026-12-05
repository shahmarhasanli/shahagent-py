"""Prometheus metrics on /metrics, and the AI maintenance worker: overdue refund approvals expire
on time without anyone acting, and old runs lose their details but keep their totals."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import update

from app.config import get_settings
from app.core import metrics
from app.core.tenancy import tenant_session
from app.features.ai.models import AiRun
from app.features.ai.worker import worker
from tests.conftest import response, text_block
from tests.test_agent_tools import _notes
from tests.test_ai_drafts import _conversation
from tests.test_model_layer import _reply, _runs
from tests.test_refund_approval import _checkpoints, _paused

pytest.importorskip("prometheus_client")


@pytest.fixture
def metrics_on(monkeypatch):
    monkeypatch.setattr(get_settings(), "metrics_enabled", True)
    monkeypatch.setattr(get_settings(), "metrics_token", "scrape-secret")


async def _backdate(tenant_id: str, run_id: str, **delta) -> None:
    async with tenant_session(tenant_id) as db:
        await db.execute(
            update(AiRun).where(AiRun.id == run_id).values(created_at=datetime.now(UTC) - timedelta(**delta))
        )
        await db.commit()


async def test_metrics_are_off_unless_enabled_and_need_the_token(client, monkeypatch):
    assert (await client.get("/metrics")).status_code == 404
    monkeypatch.setattr(get_settings(), "metrics_enabled", True)
    monkeypatch.setattr(get_settings(), "metrics_token", "scrape-secret")
    assert (await client.get("/metrics")).status_code == 401
    r = await client.get("/metrics", headers={"Authorization": "Bearer scrape-secret"})
    assert r.status_code == 200 and "ai_refund_approvals_waiting" in r.text


async def test_a_reply_moves_the_run_token_and_model_call_counters(client, owner, fake_claude, metrics_on):
    labels = {"purpose": "reply", "provider": "anthropic", "model": "claude-opus-5-5", "status": "completed"}
    tokens = {"provider": "anthropic", "model": "claude-opus-5-5", "purpose": "reply", "kind": "output"}

    def value(name, **lbl):
        return metrics.REGISTRY.get_sample_value(name, lbl) or 0

    runs, out = value("ai_runs_total", **labels), value("ai_tokens_total", **tokens)
    _, conv = await _conversation(client, owner)
    fake_claude(response([text_block("Hi")]))
    await _reply(client, owner, conv)
    assert value("ai_runs_total", **labels) == runs + 1
    assert value("ai_tokens_total", **tokens) == out + 20
    assert value("ai_model_call_duration_seconds_count", provider="anthropic", model="claude-opus-5-5") >= 1
    body = (await client.get("/metrics", headers={"Authorization": "Bearer scrape-secret"})).text
    assert owner["X-Tenant-Id"] not in body  # no workspace labels


async def test_the_worker_expires_an_overdue_approval_without_anyone_acting(client, owner, fake_claude):
    conv, run, _ = await _paused(client, owner, fake_claude)
    await worker.run_once()
    assert (await _runs(client, owner, conv))[0]["status"] == "awaiting_approval"  # not overdue yet

    await _backdate(owner["X-Tenant-Id"], run["id"], hours=49)
    assert (await worker.run_once())["expired_approvals"] == 1
    c = (await client.get(f"/api/conversations/{conv['id']}", headers=owner)).json()
    assert c["is_ai_muted"] is True and c["status"] == "pending_human"
    assert any(n.startswith("Refund approval expired after 48 hours") for n in await _notes(client, owner, conv))
    assert (await _runs(client, owner, conv))[0]["status"] == "approval_expired"
    assert await _checkpoints(owner["X-Tenant-Id"]) == 0
    assert (await worker.run_once())["expired_approvals"] == 0  # only once


async def test_old_runs_lose_their_details_but_keep_their_totals(client, owner, fake_claude):
    _, conv = await _conversation(client, owner)
    fake_claude(response([text_block("Hi")]))
    await _reply(client, owner, conv)
    run = (await _runs(client, owner, conv))[0]
    assert run["steps"]
    await _backdate(owner["X-Tenant-Id"], run["id"], days=91)
    assert (await worker.run_once())["trimmed_runs"] >= 1
    trimmed = (await _runs(client, owner, conv))[0]
    assert trimmed["steps"] == [] and trimmed["tool_calls"] == []
    assert trimmed["billed_tokens"] == run["billed_tokens"] and trimmed["duration_ms"] == run["duration_ms"]
