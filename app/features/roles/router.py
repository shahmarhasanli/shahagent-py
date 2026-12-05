"""Roles module: permissions, custom roles and access grants. Composes its slices into one router."""

from fastapi import APIRouter

from app.features.roles.use_cases import (
    create_role,
    delete_role,
    get_agent_defaults,
    list_permissions,
    list_role_members,
    list_roles,
    set_agent_defaults,
    set_member_roles,
    update_role,
)

PREFIX = "/roles"
router = APIRouter(tags=["roles"])
# Static paths (/permissions, /members, /base) before /{role_id}.
for use_case in (
    list_permissions,
    get_agent_defaults,
    set_agent_defaults,
    list_role_members,
    set_member_roles,
    list_roles,
    create_role,
    update_role,
    delete_role,
):
    router.include_router(use_case.router, prefix=PREFIX)
