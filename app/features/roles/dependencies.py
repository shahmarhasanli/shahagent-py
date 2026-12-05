"""Shared loaders and guards for role slices."""

from fastapi import HTTPException, status

from app.core.deps import DB, requires
from app.features.roles.models import WorkspaceRole

RolesManagerCtx = requires("roles.manage")


async def get_role_or_404(db: DB, role_id: str) -> WorkspaceRole:
    role = await db.get(WorkspaceRole, role_id)
    if role is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Role not found")
    return role
