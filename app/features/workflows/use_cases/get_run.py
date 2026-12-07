"""GET /workflows/runs/{run_id}: a run's status, step results and output (polled while it runs)."""

from fastapi import APIRouter

from app.core.deps import DB
from app.features.workflows.dependencies import WorkflowsReaderCtx, get_run_or_404
from app.features.workflows.schemas import WorkflowRunOut

router = APIRouter()


@router.get("/runs/{run_id}", response_model=WorkflowRunOut)
async def get_run(run_id: str, ctx: WorkflowsReaderCtx, db: DB):
    return await get_run_or_404(db, run_id)
