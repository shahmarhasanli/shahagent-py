"""POST /api-keys: create a workspace API key. The answer carries the key itself, this once only;
afterwards only its prefix is shown. Its permissions are capped at what the creator holds."""

from datetime import datetime

from fastapi import APIRouter, status
from pydantic import BaseModel, Field, field_validator

from app.core.deps import DB
from app.db import utcnow
from app.features.api_keys import service
from app.features.api_keys.dependencies import ApiKeysManagerCtx, checked_scope
from app.features.api_keys.models import ApiKey
from app.features.api_keys.schemas import ApiKeyOut, key_out

router = APIRouter()


class ApiKeyIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    permissions: list[str] = Field(default_factory=list, max_length=10)
    all_workflows: bool = False
    workflow_ids: list[str] = Field(default_factory=list, max_length=200)
    rate_limit_per_minute: int | None = Field(default=None, ge=1, le=6000)
    expires_at: datetime | None = None

    @field_validator("expires_at")
    @classmethod
    def _future(cls, value: datetime | None) -> datetime | None:
        if value is not None and service.aware(value) <= utcnow():
            raise ValueError("must be in the future")
        return value


class ApiKeyCreatedOut(ApiKeyOut):
    key: str  # shown once


@router.post("", response_model=ApiKeyCreatedOut, status_code=status.HTTP_201_CREATED)
async def create_key(body: ApiKeyIn, ctx: ApiKeysManagerCtx, db: DB):
    permissions, workflow_ids = await checked_scope(db, ctx, body.permissions, body.workflow_ids)
    secret, prefix, digest = service.generate()
    key = ApiKey(
        name=body.name.strip(),
        prefix=prefix,
        key_hash=digest,
        permissions=permissions,
        all_workflows=body.all_workflows,
        workflow_ids=[] if body.all_workflows else workflow_ids,
        rate_limit_per_minute=body.rate_limit_per_minute,
        expires_at=body.expires_at,
        created_by=ctx.user.id,
    )
    db.add(key)
    await db.commit()
    await db.refresh(key)
    return ApiKeyCreatedOut(**key_out(key).model_dump(), key=secret)
