"""GET /api-keys/{key_id}: one API key (never the key itself)."""

from fastapi import APIRouter

from app.core.deps import DB
from app.features.api_keys.dependencies import ApiKeysManagerCtx, get_key_or_404
from app.features.api_keys.schemas import ApiKeyOut, key_out

router = APIRouter()


@router.get("/{key_id}", response_model=ApiKeyOut)
async def get_key(key_id: str, ctx: ApiKeysManagerCtx, db: DB):
    return key_out(await get_key_or_404(db, key_id))
