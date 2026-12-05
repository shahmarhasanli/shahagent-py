"""GET /ai/settings: the workspace's AI assistant settings."""

from fastapi import APIRouter

from app.core.deps import DB, Ctx
from app.features.ai.schemas import AiSettingsOut
from app.features.ai.service import get_ai_settings

router = APIRouter()


@router.get("/settings", response_model=AiSettingsOut)
async def read_settings(ctx: Ctx, db: DB):
    return await get_ai_settings(db, ctx.tenant_id)
