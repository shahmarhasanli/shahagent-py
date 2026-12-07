"""GET /api-keys: the workspace's API keys, newest first (never the keys themselves)."""

from fastapi import APIRouter
from sqlalchemy import select

from app.core.deps import DB
from app.features.api_keys.dependencies import ApiKeysManagerCtx
from app.features.api_keys.models import ApiKey
from app.features.api_keys.schemas import ApiKeyOut, key_out

router = APIRouter()


@router.get("", response_model=list[ApiKeyOut])
async def list_keys(ctx: ApiKeysManagerCtx, db: DB):
    keys = (await db.scalars(select(ApiKey).order_by(ApiKey.created_at.desc()))).all()
    return [key_out(k) for k in keys]
