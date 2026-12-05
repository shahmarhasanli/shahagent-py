import logging
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.core.tenancy import session_tenant, tenant_session
from app.db import new_id
from app.features.ai import llm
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


@dataclass
class Usage:
    month_start: datetime
    tokens_used: int
    token_limit: int | None
    runs: int

    @property
    def exceeded(self) -> bool:
        return self.token_limit is not None and self.tokens_used >= self.token_limit


async def monthly_usage(db: AsyncSession, settings: TenantAiSettings) -> Usage:
    """Token use this calendar month for the session's workspace."""
    start = month_start()
    tokens, runs = (
        await db.execute(
            select(
                func.coalesce(func.sum(AiRun.billed_tokens), 0),
                func.count(AiRun.id),
            ).where(AiRun.created_at >= start)
        )
    ).one()
    limit = settings.monthly_token_limit
    if limit is None:
        limit = get_settings().ai_default_monthly_token_limit
    return Usage(month_start=start, tokens_used=int(tokens), token_limit=limit, runs=int(runs))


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
    run: AiRun, usage: llm.TokenUsage, *, batch: bool = False, cache_ttl: str = "5m", billed: int | None = None
) -> None:
    """Add a model call's tokens to a run: the raw counts, and `billed_tokens` (what the token
    budget counts) weighted by the run's provider unless `billed` is given."""
    run.input_tokens = (run.input_tokens or 0) + usage.input
    run.output_tokens = (run.output_tokens or 0) + usage.output
    run.cache_read_tokens = (run.cache_read_tokens or 0) + usage.cache_read
    run.cache_write_tokens = (run.cache_write_tokens or 0) + usage.cache_write
    if billed is None:
        billed = llm.billed_tokens(run.provider or "", usage, batch=batch, cache_ttl=cache_ttl)
    run.billed_tokens = (run.billed_tokens or 0) + billed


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
    status: str = "completed",
    error: str | None = None,
    details: list | None = None,
) -> None:
    """Store an AiRun that isn't a conversation reply (no conversation_id)."""
    run = AiRun(purpose=purpose, provider=provider, model=model, status=status, tool_calls=details or [], error=error)
    add_usage(run, usage, batch=batch, cache_ttl=cache_ttl, billed=billed)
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
    )
    statement = statement.on_conflict_do_update(
        constraint="uq_ai_provider_usage_day",
        set_={
            "tokens": AiProviderUsage.tokens + statement.excluded.tokens,
            "requests": AiProviderUsage.requests + statement.excluded.requests,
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
            )
            .where(AiProviderUsage.day >= month_start().date())
            .group_by(AiProviderUsage.purpose, AiProviderUsage.model)
            .order_by(AiProviderUsage.purpose, AiProviderUsage.model)
        )
    ).all()
    return [{"purpose": p, "model": m, "tokens": int(t), "requests": int(r)} for p, m, t, r in rows]
