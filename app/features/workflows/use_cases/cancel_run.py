"""POST /workflows/runs/{run_id}/cancel: a queued run is cancelled at once; a running one stops
before its next step (a step already running finishes). 409 once it has finished."""

from fastapi import APIRouter, HTTPException, status

from app.core.deps import DB
from app.db import utcnow
from app.features.workflows import service
from app.features.workflows.dependencies import WorkflowsManagerCtx, get_run_or_404
from app.features.workflows.models import RunStatus
from app.features.workflows.schemas import WorkflowRunOut

router = APIRouter()


@router.post("/runs/{run_id}/cancel", response_model=WorkflowRunOut)
async def cancel_run(run_id: str, ctx: WorkflowsManagerCtx, db: DB):
    run = await get_run_or_404(db, run_id)
    if run.status in RunStatus.FINISHED:
        raise HTTPException(status.HTTP_409_CONFLICT, f"The run has already {run.status}")
    if run.status == RunStatus.QUEUED:
        run.status, run.error, run.finished_at = RunStatus.CANCELLED, "Cancelled by a team member", utcnow()
        await service.notify_finished(db, run)
    run.cancel_requested = True
    await db.commit()
    await db.refresh(run)
    return run
