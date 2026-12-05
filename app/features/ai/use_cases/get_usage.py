"""GET /ai/usage: this month's token use against the workspace's budget."""

from datetime import datetime

from fastapi import APIRouter
from pydantic import BaseModel

from app.core.deps import DB, Ctx
from app.features.ai.service import get_ai_settings, monthly_provider_usage, monthly_usage

router = APIRouter()


class ProviderUsageOut(BaseModel):
    purpose: str  # embedding | rerank
    model: str
    tokens: int
    requests: int


class AiUsageOut(BaseModel):
    month_start: datetime
    tokens_used: int
    token_limit: int | None
    runs: int
    # Voyage embedding and rerank tokens this month, per purpose and model. Not part of the
    # Claude token budget above; shown so the whole AI bill is visible.
    provider_usage: list[ProviderUsageOut] = []


@router.get("/usage", response_model=AiUsageOut)
async def usage(ctx: Ctx, db: DB):
    u = await monthly_usage(db, await get_ai_settings(db, ctx.tenant_id))
    return AiUsageOut(
        month_start=u.month_start,
        tokens_used=u.tokens_used,
        token_limit=u.token_limit,
        runs=u.runs,
        provider_usage=[ProviderUsageOut(**row) for row in await monthly_provider_usage(db)],
    )
