"""POST /v1/runs/{run_id}/cancel: cancel a run this API key started. A queued run is cancelled at
once; a running one stops before its next step. 409 once it has finished."""

from fastapi import APIRouter, HTTPException, status

from app.core.deps import DB
from app.db import utcnow
from app.features.api_keys.dependencies import ApiKeyCtx
from app.features.workflows import service
from app.features.workflows.dependencies import get_key_run_or_404
from app.features.workflows.models import RunStatus
from app.features.workflows.schemas import PublicRunOut, public_run

router = APIRouter()


@router.post("/runs/{run_id}/cancel", response_model=PublicRunOut)
async def public_cancel_run(run_id: str, ctx: ApiKeyCtx, db: DB):
    run = await get_key_run_or_404(db, run_id, ctx.key.id)
    if run.status in RunStatus.FINISHED:
        raise HTTPException(status.HTTP_409_CONFLICT, f"The run has already {run.status}")
    if run.status == RunStatus.QUEUED:
        run.status, run.error, run.finished_at = RunStatus.CANCELLED, "Cancelled by the API caller", utcnow()
        await service.notify_finished(db, run)
    run.cancel_requested = True
    await db.commit()
    await db.refresh(run)
    return public_run(run)
