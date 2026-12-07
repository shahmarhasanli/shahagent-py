"""POST /workflows: create a workflow from its input fields, steps and output template. The
definition is checked (422 when it can't run); problems that don't stop it come back as warnings."""

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.core.deps import DB
from app.features.ai.tools import slugify
from app.features.workflows.dependencies import WorkflowsManagerCtx, checked, to_out
from app.features.workflows.models import Workflow
from app.features.workflows.schemas import InputField, StepIn, WorkflowOut

router = APIRouter()


class WorkflowIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    slug: str | None = Field(default=None, pattern=r"^[a-z0-9][a-z0-9-]{0,59}$")  # made from the name if empty
    description: str = Field(default="", max_length=4000)
    input_fields: list[InputField] = Field(default_factory=list, max_length=30)
    steps: list[StepIn] = Field(default_factory=list, max_length=20)
    output: str = Field(default="", max_length=20_000)
    max_run_seconds: int = Field(default=600, ge=10, le=1500)
    is_active: bool = True


@router.post("", response_model=WorkflowOut, status_code=status.HTTP_201_CREATED)
async def create_workflow(body: WorkflowIn, ctx: WorkflowsManagerCtx, db: DB):
    fields, steps = await checked(db, body.input_fields, body.steps, body.output)
    slug = body.slug or slugify(body.name, 60, fallback="workflow").replace("_", "-")
    if await db.scalar(select(Workflow.id).where(Workflow.slug == slug)):
        raise HTTPException(status.HTTP_409_CONFLICT, f"Another workflow already uses the slug {slug}")
    wf = Workflow(
        slug=slug,
        name=body.name.strip(),
        description=body.description.strip(),
        input_fields=fields,
        steps=steps,
        output=body.output,
        max_run_seconds=body.max_run_seconds,
        is_active=body.is_active,
        created_by=ctx.user.id,
    )
    db.add(wf)
    await db.commit()
    await db.refresh(wf)
    return await to_out(db, wf, ctx)
