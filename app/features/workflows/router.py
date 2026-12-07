"""Workflows under /workflows. Reading needs workflows.read; creating, editing, deleting, running
and cancelling need workflows.manage."""

from fastapi import APIRouter

from app.features.workflows.use_cases import (
    cancel_run,
    create_workflow,
    delete_workflow,
    get_run,
    get_workflow,
    list_runs,
    list_workflows,
    start_run,
    step_catalog,
    update_workflow,
)

router = APIRouter(tags=["workflows"])
for use_case in (
    list_workflows,
    create_workflow,
    step_catalog,  # static paths before /{id}
    get_run,
    cancel_run,
    get_workflow,
    update_workflow,
    delete_workflow,
    start_run,
    list_runs,
):
    router.include_router(use_case.router, prefix="/workflows")
