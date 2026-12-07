"""POST /workflows/{id}/runs: queue a run with the given input, acting as the caller. Answers 202
with the queued run; poll GET /workflows/runs/{run_id} for its progress."""

from fastapi import APIRouter, status
from pydantic import BaseModel, Field

from app.core.deps import DB
from app.features.workflows.dependencies import WorkflowsManagerCtx, get_workflow_or_404, queue_run
from app.features.workflows.schemas import WorkflowRunOut

router = APIRouter()


class RunIn(BaseModel):
    input: dict = Field(default_factory=dict)


@router.post("/{workflow_id}/runs", response_model=WorkflowRunOut, status_code=status.HTTP_202_ACCEPTED)
async def start_run(workflow_id: str, body: RunIn, ctx: WorkflowsManagerCtx, db: DB):
    wf = await get_workflow_or_404(db, workflow_id)
    run, _ = await queue_run(db, wf, body.input, user_id=ctx.user.id)
    return run
