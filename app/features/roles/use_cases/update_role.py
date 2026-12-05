"""PATCH /roles/{id}: rename a custom role, change its permissions or turn it off (roles.manage).
An inactive role grants nothing until it is turned on again."""

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.core.deps import DB
from app.features.roles.dependencies import RolesManagerCtx, get_role_or_404
from app.features.roles.models import WorkspaceRole
from app.features.roles.schemas import RoleOut
from app.features.roles.service import check_assignable

router = APIRouter()


class RoleUpdate(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=100)
    description: str | None = Field(None, max_length=500)
    permissions: list[str] | None = None
    is_active: bool | None = None


@router.patch("/{role_id}", response_model=RoleOut)
async def update_role(body: RoleUpdate, ctx: RolesManagerCtx, db: DB, role: WorkspaceRole = Depends(get_role_or_404)):
    if body.name is not None and body.name.strip() != role.name:
        taken = await db.scalar(
            select(WorkspaceRole.id).where(WorkspaceRole.name == body.name.strip(), WorkspaceRole.id != role.id)
        )
        if taken:
            raise HTTPException(status.HTTP_409_CONFLICT, "A role with this name already exists")
        role.name = body.name.strip()
    if body.description is not None:
        role.description = body.description.strip()
    if body.permissions is not None:
        role.permissions = check_assignable(body.permissions)
    if body.is_active is not None:
        role.is_active = body.is_active
    await db.commit()
    return role
