"""Subagents under /subagents (ShahAgent-BE /api/v1/ai/orchestrators).

Reading needs subagents.read; creating, editing, publishing, deleting and previews need
subagents.manage.
"""

from fastapi import APIRouter

from app.features.subagents.use_cases import (
    create_subagent,
    delete_subagent,
    get_subagent,
    list_subagents,
    preview_subagent,
    tool_catalog,
    update_subagent,
)

router = APIRouter(tags=["subagents"])
for use_case in (
    list_subagents,
    tool_catalog,  # a static path: before /{id}
    create_subagent,
    get_subagent,
    update_subagent,
    delete_subagent,
    preview_subagent,
):
    router.include_router(use_case.router, prefix="/subagents")
