"""DELETE /api-keys/{key_id}: remove a revoked key from the list. An active key must be revoked
first (409), so a key in use is never deleted by accident."""

from fastapi import APIRouter, HTTPException, Response, status

from app.core.deps import DB
from app.features.api_keys.dependencies import ApiKeysManagerCtx, get_key_or_404

router = APIRouter()


@router.delete("/{key_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_key(key_id: str, ctx: ApiKeysManagerCtx, db: DB):
    key = await get_key_or_404(db, key_id)
    if key.revoked_at is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "Revoke the key before deleting it")
    await db.delete(key)
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
