"""Workspaces module: composes its use-case slices into one router."""

from fastapi import APIRouter

from app.features.workspaces.use_cases import add_member, get_current_workspace, list_members

PREFIX = "/workspace"
router = APIRouter(tags=["workspace"])
for use_case in (get_current_workspace, list_members, add_member):
    router.include_router(use_case.router, prefix=PREFIX)
