"""PATCH /api-keys/{key_id}: rename a key or change its scope, permissions (capped at what the
caller holds), rate limit, expiry or webhook URL. Applies to the key's next request and its queued
runs. Setting a webhook URL for the first time creates its signing secret, returned this once."""

from datetime import datetime

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, Field

from app.core.deps import DB
from app.db import utcnow
from app.features.api_keys import service
from app.features.api_keys.dependencies import (
    ApiKeysManagerCtx,
    checked_scope,
    checked_webhook_url,
    encrypted_webhook_secret,
    get_key_or_404,
)
from app.features.api_keys.schemas import ApiKeyOut, key_out

router = APIRouter()


class ApiKeyPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    permissions: list[str] | None = Field(default=None, max_length=10)
    all_workflows: bool | None = None
    workflow_ids: list[str] | None = Field(default=None, max_length=200)
    rate_limit_per_minute: int | None = Field(default=None, ge=1, le=6000)  # null: the default
    expires_at: datetime | None = None  # null: never
    webhook_url: str | None = Field(default=None, max_length=2000)  # null: no webhook


@router.patch("/{key_id}", response_model=ApiKeyOut)
async def update_key(key_id: str, body: ApiKeyPatch, ctx: ApiKeysManagerCtx, db: DB):
    key = await get_key_or_404(db, key_id)
    if key.revoked_at is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, "A revoked key can't be changed")
    changes = body.model_dump(exclude_unset=True)
    if "permissions" in changes or "workflow_ids" in changes:
        permissions, workflow_ids = await checked_scope(
            db, ctx, changes.get("permissions", key.permissions or []), changes.get("workflow_ids", [])
        )
        if "permissions" in changes:
            key.permissions = permissions
        if "workflow_ids" in changes:
            key.workflow_ids = workflow_ids
    if changes.get("name"):
        key.name = changes["name"].strip()
    if changes.get("all_workflows") is not None:
        key.all_workflows = changes["all_workflows"]
    if key.all_workflows:
        key.workflow_ids = []
    if "rate_limit_per_minute" in changes:
        key.rate_limit_per_minute = changes["rate_limit_per_minute"]
    if "expires_at" in changes:
        expires = changes["expires_at"]
        if expires is not None and service.aware(expires) <= utcnow():
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "expires_at must be in the future")
        key.expires_at = expires
    new_secret = None
    if "webhook_url" in changes:
        url = changes["webhook_url"]
        key.webhook_url = await checked_webhook_url(url) if url else None
        if key.webhook_url and key.webhook_secret is None:
            new_secret, key.webhook_secret = encrypted_webhook_secret()
    await db.commit()
    await db.refresh(key)
    return key_out(key).model_copy(update={"webhook_secret": new_secret})
