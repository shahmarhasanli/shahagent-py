"""GET /v1/runs/{run_id}: the status, output and step results of a run this API key started.
Another key's run answers 404."""

from fastapi import APIRouter

from app.core.deps import DB
from app.features.api_keys.dependencies import ApiKeyCtx
from app.features.workflows.dependencies import get_key_run_or_404
from app.features.workflows.schemas import PublicRunOut, public_run

router = APIRouter()


@router.get("/runs/{run_id}", response_model=PublicRunOut)
async def public_get_run(run_id: str, ctx: ApiKeyCtx, db: DB):
    return public_run(await get_key_run_or_404(db, run_id, ctx.key.id))
