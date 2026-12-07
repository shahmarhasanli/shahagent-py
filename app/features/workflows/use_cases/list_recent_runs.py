"""GET /workflows/runs: the workspace's most recent runs of any workflow, newest first, optionally
only those one API key started (`api_key_id`), as the API keys page shows them."""

from typing import Annotated

from fastapi import APIRouter, Query
from sqlalchemy import select

from app.core.deps import DB
from app.features.workflows.dependencies import WorkflowsReaderCtx
from app.features.workflows.models import WorkflowRun
from app.features.workflows.schemas import WorkflowRunOut

router = APIRouter()


@router.get("/runs", response_model=list[WorkflowRunOut])
async def list_recent_runs(
    ctx: WorkflowsReaderCtx,
    db: DB,
    api_key_id: str | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
):
    query = select(WorkflowRun).order_by(WorkflowRun.created_at.desc()).limit(limit)
    if api_key_id:
        query = query.where(WorkflowRun.api_key_id == api_key_id)
    return (await db.scalars(query)).all()
