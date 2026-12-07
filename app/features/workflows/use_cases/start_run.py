"""POST /workflows/{id}/runs: queue a run with the given input, acting as the caller. Answers 202
with the queued run; poll GET /workflows/runs/{run_id} for its progress."""

import jsonschema
from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, Field

from app.core.deps import DB
from app.features.workflows import service
from app.features.workflows.dependencies import WorkflowsManagerCtx, get_workflow_or_404
from app.features.workflows.models import RunTrigger, WorkflowRun
from app.features.workflows.schemas import WorkflowRunOut

router = APIRouter()


class RunIn(BaseModel):
    input: dict = Field(default_factory=dict)


@router.post("/{workflow_id}/runs", response_model=WorkflowRunOut, status_code=status.HTTP_202_ACCEPTED)
async def start_run(workflow_id: str, body: RunIn, ctx: WorkflowsManagerCtx, db: DB):
    wf = await get_workflow_or_404(db, workflow_id)
    if not wf.is_active:
        raise HTTPException(status.HTTP_409_CONFLICT, "This workflow is turned off")
    if not wf.steps:
        raise HTTPException(status.HTTP_409_CONFLICT, "This workflow has no steps")
    try:
        jsonschema.validate(body.input, service.input_schema(wf.input_fields or []))
    except jsonschema.ValidationError as e:
        where = "/".join(str(p) for p in e.absolute_path) or "input"
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, f"Invalid input ({where}): {e.message}") from None
    run = WorkflowRun(
        workflow_id=wf.id,
        workflow_name=wf.name,
        definition=service.snapshot(wf),
        trigger=RunTrigger.MANUAL,
        started_by_user_id=ctx.user.id,
        input=body.input,
        steps=[],
    )
    db.add(run)
    await db.commit()
    await db.refresh(run)
    service.enqueued()
    return run
