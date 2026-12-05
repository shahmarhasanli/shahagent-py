"""PATCH /ai/settings: business prompt, assistant name, provider and model, effort, monthly token
limit (ai.manage). A provider or model this server can't use answers 422."""

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.core.deps import DB
from app.features.ai.dependencies import AiManagerCtx
from app.features.ai.schemas import AiSettingsOut
from app.features.ai.service import ModelChoiceError, get_ai_settings, model_choice

router = APIRouter()


class AiSettingsIn(BaseModel):
    enabled: bool | None = None
    assistant_name: str | None = Field(default=None, max_length=100)
    system_prompt: str | None = None
    provider: str | None = Field(default=None, max_length=20)  # null: the server's default
    model: str | None = Field(default=None, max_length=100)  # null: the server's default
    effort: str | None = Field(default=None, pattern="^(low|medium|high|xhigh|max)$")
    monthly_token_limit: int | None = Field(default=None, ge=0)


@router.patch("/settings", response_model=AiSettingsOut)
async def update_settings(body: AiSettingsIn, ctx: AiManagerCtx, db: DB):
    settings = await get_ai_settings(db, ctx.tenant_id)
    changes = body.model_dump(exclude_unset=True)
    if "provider" in changes or "model" in changes:
        try:
            model_choice(changes.get("provider", settings.provider), changes.get("model", settings.model))
        except ModelChoiceError as e:
            raise HTTPException(422, str(e)) from e
    for key, value in changes.items():
        setattr(settings, key, value)
    await db.commit()
    await db.refresh(settings)
    return settings
