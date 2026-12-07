"""GET /v1/workflows: the active workflows this API key may start, with the JSON Schema of the input
each one takes."""

from fastapi import APIRouter
from sqlalchemy import select

from app.core.deps import DB
from app.features.api_keys import service as api_keys
from app.features.api_keys.dependencies import ApiKeyCtx
from app.features.workflows import service
from app.features.workflows.models import Workflow
from app.features.workflows.schemas import PublicWorkflowOut

router = APIRouter()


@router.get("/workflows", response_model=list[PublicWorkflowOut])
async def public_list_workflows(ctx: ApiKeyCtx, db: DB):
    flows = (await db.scalars(select(Workflow).where(Workflow.is_active.is_(True)).order_by(Workflow.name))).all()
    return [
        PublicWorkflowOut(
            slug=wf.slug,
            name=wf.name,
            description=wf.description,
            input_schema=service.input_schema(wf.input_fields or []),
        )
        for wf in flows
        if api_keys.can_start(ctx.key, wf.id) and wf.steps
    ]
