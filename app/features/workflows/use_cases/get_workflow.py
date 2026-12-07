"""GET /workflows/{id}: one workflow, with the warnings that apply to the caller."""

from fastapi import APIRouter

from app.core.deps import DB
from app.features.workflows.dependencies import WorkflowsReaderCtx, get_workflow_or_404, to_out
from app.features.workflows.schemas import WorkflowOut

router = APIRouter()


@router.get("/{workflow_id}", response_model=WorkflowOut)
async def get_workflow(workflow_id: str, ctx: WorkflowsReaderCtx, db: DB):
    return await to_out(db, await get_workflow_or_404(db, workflow_id), ctx)
