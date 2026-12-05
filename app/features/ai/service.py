import logging
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.core.tenancy import session_tenant, tenant_session
from app.db import new_id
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
                func.coalesce(func.sum(AiRun.input_tokens + AiRun.output_tokens), 0),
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


async def record_usage(
    tenant_id: str,
    *,
    purpose: str,
    model: str,
    input_tokens: int,
    output_tokens: int,
    status: str = "completed",
    error: str | None = None,
    details: list | None = None,
) -> None:
    """Store an AiRun that isn't a conversation reply (no conversation_id)."""
    async with tenant_session(tenant_id) as db:
        db.add(
            AiRun(
                purpose=purpose,
                model=model,
                status=status,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                cache_read_tokens=0,
                tool_calls=details or [],
                error=error,
            )
        )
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
