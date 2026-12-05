"""Roles module: permissions, custom roles and access grants. Composes its slices into one router."""

from fastapi import APIRouter

from app.features.roles.use_cases import list_permissions

PREFIX = "/roles"
router = APIRouter(tags=["roles"])
for use_case in (list_permissions,):
    router.include_router(use_case.router, prefix=PREFIX)
