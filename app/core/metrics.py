"""Prometheus metrics on GET /metrics, for dashboards and alerts across the whole server.

On when METRICS_ENABLED is true and `prometheus-client` (observability group) is installed; the
recording functions are no-ops otherwise. With METRICS_TOKEN set, scrapers must send
`Authorization: Bearer <token>`.

Labels are provider, model, purpose, status, tool, outcome and kind only, never a workspace: the
endpoint doesn't expose tenants, and the number of series stays bounded.
"""

import secrets
from decimal import Decimal

from fastapi import APIRouter, Header, HTTPException, Response
from sqlalchemy import func, select

from app.config import get_settings

try:
    from prometheus_client import CONTENT_TYPE_LATEST, CollectorRegistry, Counter, Gauge, Histogram, generate_latest
except ImportError:  # pragma: no cover - the observability group isn't installed
    CollectorRegistry = None

REGISTRY = CollectorRegistry() if CollectorRegistry else None
_SECONDS = (0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 20, 40, 80, 160)

if REGISTRY is not None:
    RUNS = Counter(
        "ai_runs",
        "AI runs by purpose, provider, model and status",
        ["purpose", "provider", "model", "status"],
        registry=REGISTRY,
    )
    TOKENS = Counter(
        "ai_tokens",
        "Model tokens by kind (input, output, cache_read, cache_write, billed)",
        ["provider", "model", "purpose", "kind"],
        registry=REGISTRY,
    )
    COST = Counter(
        "ai_cost_usd", "Model cost in USD (priced models only)", ["provider", "model", "purpose"], registry=REGISTRY
    )
    RUN_SECONDS = Histogram(
        "ai_run_duration_seconds", "AI run duration", ["purpose"], buckets=_SECONDS, registry=REGISTRY
    )
    CALL_SECONDS = Histogram(
        "ai_model_call_duration_seconds", "One model call", ["provider", "model"], buckets=_SECONDS, registry=REGISTRY
    )
    TOOLS = Counter("ai_tool_calls", "Agent tool calls", ["tool", "outcome"], registry=REGISTRY)
    SEARCH_SECONDS = Histogram(
        "knowledge_search_duration_seconds", "Knowledge search", buckets=_SECONDS, registry=REGISTRY
    )
    QUEUE = Gauge(
        "knowledge_ingestion_jobs_waiting", "Ingestion jobs queued, processing or waiting to retry", registry=REGISTRY
    )
    APPROVALS = Gauge("ai_refund_approvals_waiting", "Refund approvals waiting for staff", registry=REGISTRY)


def _on() -> bool:
    return REGISTRY is not None and get_settings().metrics_enabled


def run_finished(purpose: str | None, provider: str | None, model: str, status: str, seconds: float) -> None:
    if _on():
        RUNS.labels(purpose or "reply", provider or "", model, status).inc()
        RUN_SECONDS.labels(purpose or "reply").observe(seconds)


def tokens_used(
    provider: str | None, model: str, purpose: str | None, usage, billed: int, cost: Decimal | None
) -> None:
    if not _on():
        return
    labels = (provider or "", model, purpose or "reply")
    for kind, value in (
        ("input", usage.input),
        ("output", usage.output),
        ("cache_read", usage.cache_read),
        ("cache_write", usage.cache_write),
        ("billed", billed),
    ):
        if value:
            TOKENS.labels(*labels, kind).inc(value)
    if cost:
        COST.labels(*labels).inc(float(cost))


def model_call(provider: str, model: str, seconds: float) -> None:
    if _on():
        CALL_SECONDS.labels(provider, model).observe(seconds)


def tool_call(tool: str, ok: bool) -> None:
    if _on():
        TOOLS.labels(tool, "ok" if ok else "error").inc()


def search_done(seconds: float) -> None:
    if _on():
        SEARCH_SECONDS.observe(seconds)


router = APIRouter()


@router.get("/metrics", include_in_schema=False)
async def metrics(authorization: str | None = Header(default=None)) -> Response:
    s = get_settings()
    if not _on():
        raise HTTPException(404)
    if s.metrics_token and not secrets.compare_digest(authorization or "", f"Bearer {s.metrics_token}"):
        raise HTTPException(401, "Metrics need the METRICS_TOKEN bearer token")
    await _refresh_gauges()
    return Response(generate_latest(REGISTRY), media_type=CONTENT_TYPE_LATEST)


async def _refresh_gauges() -> None:
    from app.db import SessionLocal
    from app.features.ai.agent import APPROVAL_STATUS
    from app.features.ai.models import AiRun
    from app.features.knowledge.models import JobStatus, KnowledgeIngestionJob

    async with SessionLocal() as db:
        # Crosses workspaces on purpose: server-wide totals only, no workspace is named.
        waiting_jobs = await db.scalar(
            select(func.count())
            .select_from(KnowledgeIngestionJob)
            .where(KnowledgeIngestionJob.status.in_([JobStatus.QUEUED, JobStatus.PROCESSING, JobStatus.FAILED]))
            .execution_options(skip_tenant_filter=True)
        )
        approvals = await db.scalar(
            select(func.count())
            .select_from(AiRun)
            .where(AiRun.status == APPROVAL_STATUS)
            .execution_options(skip_tenant_filter=True)
        )
    QUEUE.set(waiting_jobs or 0)
    APPROVALS.set(approvals or 0)
