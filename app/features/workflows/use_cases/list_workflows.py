"""GET /workflows: the workspace's workflows."""

from fastapi import APIRouter
from sqlalchemy import select

from app.core.deps import DB
from app.features.workflows.dependencies import WorkflowsReaderCtx
from app.features.workflows.models import Workflow
from app.features.workflows.schemas import WorkflowOut

router = APIRouter()


@router.get("", response_model=list[WorkflowOut])
async def list_workflows(ctx: WorkflowsReaderCtx, db: DB):
    return (await db.scalars(select(Workflow).order_by(Workflow.name))).all()
