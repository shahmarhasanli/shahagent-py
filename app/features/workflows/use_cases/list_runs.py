"""GET /workflows/{id}/runs: a workflow's recent runs, newest first."""

from fastapi import APIRouter, Query
from sqlalchemy import select

from app.core.deps import DB
from app.features.workflows.dependencies import WorkflowsReaderCtx, get_workflow_or_404
from app.features.workflows.models import WorkflowRun
from app.features.workflows.schemas import WorkflowRunOut

router = APIRouter()


@router.get("/{workflow_id}/runs", response_model=list[WorkflowRunOut])
async def list_runs(workflow_id: str, ctx: WorkflowsReaderCtx, db: DB, limit: int = Query(20, ge=1, le=100)):
    await get_workflow_or_404(db, workflow_id)
    query = (
        select(WorkflowRun)
        .where(WorkflowRun.workflow_id == workflow_id)
        .order_by(WorkflowRun.created_at.desc())
        .limit(limit)
    )
    return (await db.scalars(query)).all()
