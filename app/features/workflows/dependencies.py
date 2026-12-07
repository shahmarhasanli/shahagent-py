"""Shared by the workflow slices: permission guards, loaders, save checks, and starting a run
(staff and the public API start runs the same way)."""

import asyncio
import time

import jsonschema
from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.core.deps import TenantContext, requires
from app.core.tenancy import tenant_session
from app.features.ai import service as ai_service
from app.features.ai.tools import Actor, all_tools, blocked_by_rules
from app.features.api_keys.models import ApiKey
from app.features.workflows import service
from app.features.workflows.models import RunStatus, RunTrigger, StepKind, Workflow, WorkflowRun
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


async def get_key_run_or_404(db: AsyncSession, run_id: str, api_key_id: str) -> WorkflowRun:
    """A run the given API key started; another key's or a member's run answers 404 too."""
    run = await db.get(WorkflowRun, run_id)
    if run is None or run.api_key_id != api_key_id:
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


async def queue_run(
    db: AsyncSession,
    wf: Workflow,
    run_input: dict,
    *,
    user_id: str | None = None,
    key: ApiKey | None = None,
    idempotency_key: str | None = None,
) -> tuple[WorkflowRun, bool]:
    """Queue a run of `wf`, started by a team member (`user_id`) or an API key (`key`). Returns the
    run and whether it is new: a key's retry with the same Idempotency-Key gets the run it started.
    409 when the workflow is off or has no steps, 422 for input that doesn't match its fields, 429
    when the key has too many runs waiting."""
    if key is not None and idempotency_key:
        earlier = await db.scalar(
            select(WorkflowRun).where(WorkflowRun.api_key_id == key.id, WorkflowRun.idempotency_key == idempotency_key)
        )
        if earlier is not None:
            return earlier, False
    if not wf.is_active:
        raise HTTPException(status.HTTP_409_CONFLICT, "This workflow is turned off")
    if not wf.steps:
        raise HTTPException(status.HTTP_409_CONFLICT, "This workflow has no steps")
    try:
        jsonschema.validate(run_input, service.input_schema(wf.input_fields or []))
    except jsonschema.ValidationError as e:
        where = "/".join(str(p) for p in e.absolute_path) or "input"
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, f"Invalid input ({where}): {e.message}") from None
    if key is not None:
        waiting = await db.scalar(
            select(func.count())
            .select_from(WorkflowRun)
            .where(WorkflowRun.api_key_id == key.id, WorkflowRun.status == RunStatus.QUEUED)
        )
        if waiting >= get_settings().api_key_max_waiting_runs:
            raise HTTPException(
                status.HTTP_429_TOO_MANY_REQUESTS,
                "Too many runs of this key are waiting; try again when some have finished",
                headers={"Retry-After": "30"},
            )
    run = WorkflowRun(
        workflow_id=wf.id,
        workflow_name=wf.name,
        definition=service.snapshot(wf),
        trigger=RunTrigger.API if key is not None else RunTrigger.MANUAL,
        started_by_user_id=user_id,
        api_key_id=key.id if key is not None else None,
        api_key_name=key.name if key is not None else None,
        idempotency_key=idempotency_key if key is not None else None,
        input=run_input,
        steps=[],
    )
    db.add(run)
    try:
        await db.commit()
    except IntegrityError:  # the same Idempotency-Key, sent twice at once
        await db.rollback()
        earlier = await db.scalar(
            select(WorkflowRun).where(WorkflowRun.api_key_id == key.id, WorkflowRun.idempotency_key == idempotency_key)
        )
        if earlier is None:
            raise
        return earlier, False
    await db.refresh(run)
    service.enqueued()
    return run, True


async def wait_for_run(tenant_id: str, run_id: str, seconds: float) -> WorkflowRun | None:
    """Check the run every half second, each time in a short session of its own (the worker may be
    another process), until it finishes or `seconds` pass. Returns the run as last seen."""
    deadline = time.monotonic() + seconds
    while True:
        async with tenant_session(tenant_id) as db:
            run = await db.get(WorkflowRun, run_id)
            if run is not None:
                db.expunge(run)
        if run is None or run.status in RunStatus.FINISHED or time.monotonic() >= deadline:
            return run
        await asyncio.sleep(min(0.5, max(0.0, deadline - time.monotonic())))
