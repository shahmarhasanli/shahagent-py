"""PATCH /workflows/{id}: change a workflow. Runs already queued keep the definition they started
with."""

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, Field, TypeAdapter
from sqlalchemy import select

from app.core.deps import DB
from app.features.workflows.dependencies import WorkflowsManagerCtx, checked, get_workflow_or_404, to_out
from app.features.workflows.models import Workflow
from app.features.workflows.schemas import InputField, StepIn, WorkflowOut

router = APIRouter()


class WorkflowPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    slug: str | None = Field(default=None, pattern=r"^[a-z0-9][a-z0-9-]{0,59}$")
    description: str | None = Field(default=None, max_length=4000)
    input_fields: list[InputField] | None = Field(default=None, max_length=30)
    steps: list[StepIn] | None = Field(default=None, max_length=20)
    output: str | None = Field(default=None, max_length=20_000)
    max_run_seconds: int | None = Field(default=None, ge=10, le=1500)
    is_active: bool | None = None


@router.patch("/{workflow_id}", response_model=WorkflowOut)
async def update_workflow(workflow_id: str, body: WorkflowPatch, ctx: WorkflowsManagerCtx, db: DB):
    wf = await get_workflow_or_404(db, workflow_id)
    if {"input_fields", "steps", "output"} & body.model_fields_set:
        fields = body.input_fields
        if fields is None:
            fields = [InputField(**f) for f in wf.input_fields or []]
        steps = body.steps
        if steps is None:
            steps = TypeAdapter(list[StepIn]).validate_python(wf.steps or [])
        output = body.output if body.output is not None else wf.output
        wf.input_fields, wf.steps = await checked(db, fields, steps, output)
        wf.output = output
    if body.slug is not None and body.slug != wf.slug:
        if await db.scalar(select(Workflow.id).where(Workflow.slug == body.slug)):
            raise HTTPException(status.HTTP_409_CONFLICT, f"Another workflow already uses the slug {body.slug}")
        wf.slug = body.slug
    for field in ("name", "description"):
        value = getattr(body, field)
        if value is not None:
            setattr(wf, field, value.strip())
    for field in ("max_run_seconds", "is_active"):
        value = getattr(body, field)
        if value is not None:
            setattr(wf, field, value)
    await db.commit()
    await db.refresh(wf)
    return await to_out(db, wf, ctx)
