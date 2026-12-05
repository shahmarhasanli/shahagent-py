"""GET /ai/usage: this month's AI use against the workspace's token and USD limits, with a
breakdown by purpose, model and day."""

from datetime import date, datetime
from decimal import Decimal

from fastapi import APIRouter
from pydantic import BaseModel

from app.core.deps import DB, Ctx
from app.features.ai.service import get_ai_settings, monthly_breakdown, monthly_provider_usage, monthly_usage

router = APIRouter()


class ProviderUsageOut(BaseModel):
    purpose: str  # embedding | rerank
    model: str
    tokens: int
    requests: int
    cost_usd: Decimal | None = None  # null: no price for the model


class PurposeUsageOut(BaseModel):
    purpose: str
    runs: int
    billed_tokens: int
    cost_usd: Decimal


class ModelUsageOut(BaseModel):
    provider: str | None
    model: str
    runs: int
    billed_tokens: int
    cost_usd: Decimal


class DailyUsageOut(BaseModel):
    day: date
    runs: int
    billed_tokens: int
    cost_usd: Decimal


class AiUsageOut(BaseModel):
    month_start: datetime
    tokens_used: int  # billed tokens: output + input weighted for caching and batches
    token_limit: int | None
    runs: int
    cost_used_usd: Decimal = Decimal(0)  # runs whose model has a price (AI_MODEL_PRICES)
    cost_limit_usd: Decimal | None = None
    limited_by: str | None = None  # tokens | cost: the limit that stopped the AI
    near_limit: bool = False  # 80% of either limit used
    unpriced_models: list[str] = []  # used this month without a price: cost figures leave them out
    by_purpose: list[PurposeUsageOut] = []
    by_model: list[ModelUsageOut] = []
    daily: list[DailyUsageOut] = []
    # Voyage embedding and rerank tokens this month, per purpose and model. Not part of the
    # limits above; shown so the whole AI bill is visible.
    provider_usage: list[ProviderUsageOut] = []


@router.get("/usage", response_model=AiUsageOut)
async def usage(ctx: Ctx, db: DB):
    u = await monthly_usage(db, await get_ai_settings(db, ctx.tenant_id))
    return AiUsageOut(
        month_start=u.month_start,
        tokens_used=u.tokens_used,
        token_limit=u.token_limit,
        runs=u.runs,
        cost_used_usd=u.cost_used,
        cost_limit_usd=u.cost_limit,
        limited_by=u.limited_by,
        near_limit=u.near_limit,
        **await monthly_breakdown(db),
        provider_usage=[ProviderUsageOut(**row) for row in await monthly_provider_usage(db)],
    )
