import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.core import metrics
from app.core.tenancy import session_tenant, tenant_session
from app.db import new_id
from app.features.ai import llm, pricing
from app.features.ai.models import AiProviderUsage, AiRun, TenantAiSettings

log = logging.getLogger(__name__)


async def get_ai_settings(db: AsyncSession, tenant_id: str | None = None) -> TenantAiSettings:
    tenant_id = tenant_id or session_tenant(db)
    settings = await db.get(TenantAiSettings, tenant_id)
    if settings is None:
        settings = TenantAiSettings(tenant_id=tenant_id)
        db.add(settings)
        await db.commit()
        await db.refresh(settings)
    return settings


def month_start(now: datetime | None = None) -> datetime:
    now = now or datetime.now(UTC)
    return now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


NEAR_LIMIT = 0.8  # share of a limit at which staff are warned


@dataclass
class Usage:
    month_start: datetime
    tokens_used: int  # billed tokens (llm.billed_tokens)
    token_limit: int | None
    runs: int
    cost_used: Decimal = Decimal(0)  # USD, runs whose model has a price
    cost_limit: Decimal | None = None

    @property
    def limited_by(self) -> str | None:
        """The limit that is reached ("tokens" or "cost"), if any."""
        if self.token_limit is not None and self.tokens_used >= self.token_limit:
            return "tokens"
        if self.cost_limit is not None and self.cost_used >= self.cost_limit:
            return "cost"
        return None

    @property
    def exceeded(self) -> bool:
        return self.limited_by is not None

    @property
    def near_limit(self) -> bool:
        tokens = self.token_limit is not None and self.tokens_used >= self.token_limit * NEAR_LIMIT
        cost = self.cost_limit is not None and self.cost_used >= self.cost_limit * Decimal(str(NEAR_LIMIT))
        return tokens or cost

    def describe_limit(self) -> str:
        return "monthly AI cost limit" if self.limited_by == "cost" else "monthly AI token limit"


def cost_limit_of(settings: TenantAiSettings) -> Decimal | None:
    if settings.monthly_cost_limit_usd is not None:
        return Decimal(settings.monthly_cost_limit_usd)
    default = get_settings().ai_default_monthly_cost_limit_usd
    return Decimal(str(default)) if default is not None else None


async def monthly_usage(db: AsyncSession, settings: TenantAiSettings) -> Usage:
    """Token and cost use this calendar month for the session's workspace."""
    start = month_start()
    tokens, cost, runs = (
        await db.execute(
            select(
                func.coalesce(func.sum(AiRun.billed_tokens), 0),
                func.coalesce(func.sum(AiRun.cost_usd), 0),
                func.count(AiRun.id),
            ).where(AiRun.created_at >= start)
        )
    ).one()
    limit = settings.monthly_token_limit
    if limit is None:
        limit = get_settings().ai_default_monthly_token_limit
    return Usage(
        month_start=start,
        tokens_used=int(tokens),
        token_limit=limit,
        runs=int(runs),
        cost_used=Decimal(cost),
        cost_limit=cost_limit_of(settings),
    )


async def monthly_breakdown(db: AsyncSession) -> dict:
    """This month's runs for the session's workspace by purpose, by model and by day, from one
    grouped query. `unpriced_models` lists models used without a configured price."""
    day = func.date(AiRun.created_at)
    rows = (
        await db.execute(
            select(
                AiRun.purpose,
                AiRun.provider,
                AiRun.model,
                day,
                func.count(AiRun.id),
                func.coalesce(func.sum(AiRun.billed_tokens), 0),
                func.sum(AiRun.cost_usd),  # null when no run in the group has a price
                func.count(AiRun.id).filter(AiRun.cost_usd.is_(None), AiRun.billed_tokens > 0),
            )
            .where(AiRun.created_at >= month_start())
            .group_by(AiRun.purpose, AiRun.provider, AiRun.model, day)
        )
    ).all()
    by_purpose: dict[str, dict] = {}
    by_model: dict[tuple, dict] = {}
    daily: dict = {}
    unpriced: set[str] = set()
    for purpose, provider, model, d, runs, billed, cost, unpriced_runs in rows:
        cost = Decimal(cost or 0)
        for bucket in (
            by_purpose.setdefault(purpose, {"purpose": purpose}),
            by_model.setdefault((provider, model), {"provider": provider, "model": model}),
            daily.setdefault(d, {"day": d}),
        ):
            bucket["runs"] = bucket.get("runs", 0) + runs
            bucket["billed_tokens"] = bucket.get("billed_tokens", 0) + int(billed)
            bucket["cost_usd"] = bucket.get("cost_usd", Decimal(0)) + cost
        if unpriced_runs:
            unpriced.add(f"{provider}:{model}" if provider else model)
    return {
        "by_purpose": sorted(by_purpose.values(), key=lambda b: -b["billed_tokens"]),
        "by_model": sorted(by_model.values(), key=lambda b: -b["billed_tokens"]),
        "daily": [daily[d] for d in sorted(daily)],
        "unpriced_models": sorted(unpriced),
    }


# ---------- Claude access for other modules ----------
# Other modules (knowledge OCR) call Claude through these, so their usage counts against the
# workspace's monthly budget and shows up in GET /api/ai/usage like conversation replies.


def claude_client():
    """The shared Anthropic SDK client, for what LangChain doesn't cover (Message Batches). Model
    calls go through app.features.ai.llm."""
    from app.features.ai import llm

    return llm.get_client()


async def answer_for_eval(tenant_id: str, question: str) -> tuple[str, AiRun]:
    """The customer AI's answer to one question, with only the knowledge tool (see agent.answer_question)."""
    from app.features.ai import agent  # agent imports this module

    return await agent.answer_question(tenant_id, question)


async def run_subagent(parent, **kwargs):
    """Run a subagent for a tool call of the run `parent` (a ToolContext); see agent.run_subagent.
    Returns an agent.SubagentResult."""
    from app.features.ai import agent  # agent imports this module

    return await agent.run_subagent(parent, **kwargs)


async def run_task(tenant_id: str, **kwargs):
    """Run the agent for a job with no conversation (a workflow's AI step); see agent.run_task.
    Returns an agent.TaskResult."""
    from app.features.ai import agent  # agent imports this module

    return await agent.run_task(tenant_id, **kwargs)


async def budget_exceeded(tenant_id: str) -> bool:
    async with tenant_session(tenant_id) as db:
        return (await monthly_usage(db, await get_ai_settings(db))).exceeded


class ModelChoiceError(ValueError):
    pass


def model_choice(provider: str | None, model: str | None) -> str:
    """The "provider:model" a workspace with these settings uses. Raises ModelChoiceError when this
    server can't serve it: an unavailable provider, a model id naming another provider, or a
    provider other than the server's with no model chosen."""
    from app.features.ai import llm

    s = get_settings()
    named = llm.ModelRef.parse(model).provider if model and ":" in model else None
    if named and named not in llm.KNOWN_PROVIDERS:
        named = None
    if provider and named and provider != named:
        raise ModelChoiceError(f"The model {model!r} belongs to {named}, not {provider}")
    effective = named or provider or s.ai_provider
    if effective not in llm.available_providers():
        raise ModelChoiceError(f"The model provider {effective!r} is not available on this server")
    default = llm.ModelRef.parse(s.ai_model)
    if not model and effective != default.provider:
        raise ModelChoiceError(f"Choose a model for {effective}")
    return str(llm.ModelRef.parse(model or s.ai_model, effective))


def workspace_model(settings: TenantAiSettings) -> str:
    """The workspace's model as "provider:model" (settings are validated when saved; a provider
    removed from the server since then fails the run with a clear error instead)."""
    try:
        return model_choice(settings.provider, settings.model)
    except ModelChoiceError:
        from app.features.ai import llm

        s = get_settings()
        return str(llm.ModelRef.parse(settings.model or s.ai_model, settings.provider))


def add_usage(
    run: AiRun,
    usage: llm.TokenUsage,
    *,
    batch: bool = False,
    cache_ttl: str = "5m",
    billed: int | None = None,
    cost: Decimal | None | object = ...,
) -> None:
    """Add a model call's tokens to a run: the raw counts, `billed_tokens` (what the token limit
    counts) and `cost_usd`, both from the run's provider and model unless given."""
    run.input_tokens = (run.input_tokens or 0) + usage.input
    run.output_tokens = (run.output_tokens or 0) + usage.output
    run.cache_read_tokens = (run.cache_read_tokens or 0) + usage.cache_read
    run.cache_write_tokens = (run.cache_write_tokens or 0) + usage.cache_write
    if billed is None:
        billed = llm.billed_tokens(run.provider or "", usage, batch=batch, cache_ttl=cache_ttl)
    run.billed_tokens = (run.billed_tokens or 0) + billed
    if cost is ...:
        cost = pricing.cost_usd(run.provider, run.model, usage, batch=batch, cache_ttl=cache_ttl)
    if cost is not None:
        run.cost_usd = (run.cost_usd or Decimal(0)) + cost
    metrics.tokens_used(run.provider, run.model, run.purpose, usage, billed, cost)


async def record_usage(
    tenant_id: str,
    *,
    purpose: str,
    model: str,
    provider: str | None = None,
    usage: llm.TokenUsage,
    batch: bool = False,
    cache_ttl: str = "5m",
    billed: int | None = None,
    cost: Decimal | None | object = ...,
    status: str = "completed",
    error: str | None = None,
    details: list | None = None,
    duration_ms: int = 0,
    model_calls: int = 0,
) -> None:
    """Store an AiRun that isn't a conversation reply (no conversation_id)."""
    run = AiRun(
        purpose=purpose,
        provider=provider,
        model=model,
        status=status,
        tool_calls=details or [],
        error=error,
        duration_ms=duration_ms,
        model_calls=model_calls,
        steps=[],
    )
    add_usage(run, usage, batch=batch, cache_ttl=cache_ttl, billed=billed, cost=cost)
    metrics.run_finished(purpose, provider, model, status, duration_ms / 1000)
    async with tenant_session(tenant_id) as db:
        db.add(run)
        await db.commit()


# ---------- other providers' tokens (Voyage embeddings and reranking) ----------


async def record_provider_usage(tenant_id: str, *, purpose: str, model: str, tokens: int, requests: int = 1) -> None:
    """Add to today's total for this purpose and model. Best effort: never fails the caller."""
    if tokens <= 0 and requests <= 0:
        return
    statement = pg_insert(AiProviderUsage).values(
        id=new_id(),
        tenant_id=tenant_id,
        day=datetime.now(UTC).date(),
        purpose=purpose,
        model=model,
        tokens=tokens,
        requests=requests,
        cost_usd=pricing.embedding_cost_usd(model, tokens),
    )
    statement = statement.on_conflict_do_update(
        constraint="uq_ai_provider_usage_day",
        set_={
            "tokens": AiProviderUsage.tokens + statement.excluded.tokens,
            "requests": AiProviderUsage.requests + statement.excluded.requests,
            "cost_usd": func.coalesce(
                AiProviderUsage.cost_usd + statement.excluded.cost_usd,
                AiProviderUsage.cost_usd,
                statement.excluded.cost_usd,
            ),
        },
    )
    try:
        async with tenant_session(tenant_id) as db:
            await db.execute(statement)
            await db.commit()
    except Exception:
        log.warning("Could not record %s usage", purpose, exc_info=True)


async def monthly_provider_usage(db: AsyncSession) -> list[dict]:
    """This month's embedding and rerank totals for the session's workspace, per purpose and model."""
    rows = (
        await db.execute(
            select(
                AiProviderUsage.purpose,
                AiProviderUsage.model,
                func.sum(AiProviderUsage.tokens),
                func.sum(AiProviderUsage.requests),
                func.sum(AiProviderUsage.cost_usd),
            )
            .where(AiProviderUsage.day >= month_start().date())
            .group_by(AiProviderUsage.purpose, AiProviderUsage.model)
            .order_by(AiProviderUsage.purpose, AiProviderUsage.model)
        )
    ).all()
    return [{"purpose": p, "model": m, "tokens": int(t), "requests": int(r), "cost_usd": c} for p, m, t, r, c in rows]
