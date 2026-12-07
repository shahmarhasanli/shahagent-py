"""Workflows under /workflows. Reading needs workflows.read; creating, editing, deleting, running
and cancelling need workflows.manage.

The public API under /v1 is for a company's own systems: authenticated with a workspace API key
(app/features/api_keys), never a staff token."""

from fastapi import APIRouter

from app.features.workflows.use_cases import (
    cancel_run,
    create_workflow,
    delete_workflow,
    get_run,
    get_workflow,
    list_recent_runs,
    list_runs,
    list_workflows,
    public_cancel_run,
    public_get_run,
    public_list_workflows,
    public_start_run,
    start_run,
    step_catalog,
    update_workflow,
)

router = APIRouter(tags=["workflows"])
for use_case in (
    list_workflows,
    create_workflow,
    step_catalog,  # static paths before /{id}
    list_recent_runs,
    get_run,
    cancel_run,
    get_workflow,
    update_workflow,
    delete_workflow,
    start_run,
    list_runs,
):
    router.include_router(use_case.router, prefix="/workflows")

public = APIRouter(tags=["public-api"])
for use_case in (public_list_workflows, public_start_run, public_get_run, public_cancel_run):
    public.include_router(use_case.router, prefix="/v1")
router.include_router(public)
