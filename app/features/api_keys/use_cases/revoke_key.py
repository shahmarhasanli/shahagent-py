"""POST /api-keys/{key_id}/revoke: stop a key at once. Its next request gets 401 and its queued
runs fail when the worker reaches them. Revoking can't be undone; make a new key instead."""

from fastapi import APIRouter

from app.core.deps import DB
from app.db import utcnow
from app.features.api_keys.dependencies import ApiKeysManagerCtx, get_key_or_404
from app.features.api_keys.schemas import ApiKeyOut, key_out

router = APIRouter()


@router.post("/{key_id}/revoke", response_model=ApiKeyOut)
async def revoke_key(key_id: str, ctx: ApiKeysManagerCtx, db: DB):
    key = await get_key_or_404(db, key_id)
    if key.revoked_at is None:
        key.revoked_at = utcnow()
        await db.commit()
        await db.refresh(key)
    return key_out(key)
