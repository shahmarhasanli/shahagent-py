"""Shared by the workflow slices: permission guards, loaders and save checks."""

from fastapi import HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import TenantContext, requires
from app.features.ai import service as ai_service
from app.features.ai.tools import Actor, all_tools, blocked_by_rules
from app.features.workflows import service
from app.features.workflows.models import StepKind, Workflow, WorkflowRun
from app.features.workflows.schemas import InputField, StepIn, WorkflowOut

WorkflowsReaderCtx = requires("workflows.read")
WorkflowsManagerCtx = requires("workflows.manage")


async def get_workflow_or_404(db: AsyncSession, workflow_id: str) -> Workflow:
    wf = await db.get(Workflow, workflow_id)
    if wf is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Workflow not found")
    return wf


async def get_run_or_404(db: AsyncSession, run_id: str) -> WorkflowRun:
    run = await db.get(WorkflowRun, run_id)
    if run is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Workflow run not found")
    return run


async def checked(
    db: AsyncSession, input_fields: list[InputField], steps: list[StepIn], output: str
) -> tuple[list[dict], list[dict]]:
    """The definition as stored (input fields, steps); 422 when it can't run."""
    fields = [f.model_dump() for f in input_fields]
    stored = [s.model_dump() for s in steps]
    for step in stored:
        if step["kind"] == StepKind.AI and (step.get("provider") or step.get("model")):
            try:
                ai_service.model_choice(step.get("provider"), step.get("model"))
            except ai_service.ModelChoiceError as e:
                raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, f"{step['key']}: {e}") from None
    try:
        service.check_definition(fields, stored, output, await all_tools(db))
    except service.DefinitionError as e:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(e)) from None
    return fields, stored


async def to_out(db: AsyncSession, wf: Workflow, ctx: TenantContext) -> WorkflowOut:
    """The workflow with the warnings that apply to the member reading it."""
    actor = Actor.from_ctx(ctx)
    warnings = service.warnings(wf.steps or [], await all_tools(db), actor, await blocked_by_rules(db, actor))
    return WorkflowOut.model_validate(wf).model_copy(update={"warnings": warnings})
