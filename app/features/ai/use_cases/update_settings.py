"""PATCH /ai/settings: business prompt, assistant name, model, effort, monthly token limit (admins)."""

from fastapi import APIRouter
from pydantic import BaseModel, Field

from app.core.deps import DB
from app.features.ai.dependencies import AiManagerCtx
from app.features.ai.schemas import AiSettingsOut
from app.features.ai.service import get_ai_settings

router = APIRouter()


class AiSettingsIn(BaseModel):
    enabled: bool | None = None
    assistant_name: str | None = Field(default=None, max_length=100)
    system_prompt: str | None = None
    model: str | None = None
    effort: str | None = Field(default=None, pattern="^(low|medium|high|xhigh|max)$")
    monthly_token_limit: int | None = Field(default=None, ge=0)


@router.patch("/settings", response_model=AiSettingsOut)
async def update_settings(body: AiSettingsIn, ctx: AiManagerCtx, db: DB):
    settings = await get_ai_settings(db, ctx.tenant_id)
    for key, value in body.model_dump(exclude_unset=True).items():
        setattr(settings, key, value)
    await db.commit()
    await db.refresh(settings)
    return settings
