"""POST /roles: add a custom role (roles.manage). 409 if the name is taken, 422 for a permission a
custom role can't carry."""

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.core.deps import DB
from app.features.roles.dependencies import RolesManagerCtx
from app.features.roles.models import WorkspaceRole
from app.features.roles.schemas import RoleOut
from app.features.roles.service import check_assignable

router = APIRouter()


class RoleCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    description: str = Field("", max_length=500)
    permissions: list[str] = []


@router.post("", response_model=RoleOut, status_code=status.HTTP_201_CREATED)
async def create_role(body: RoleCreate, ctx: RolesManagerCtx, db: DB):
    name = body.name.strip()
    if await db.scalar(select(WorkspaceRole.id).where(WorkspaceRole.name == name)):
        raise HTTPException(status.HTTP_409_CONFLICT, "A role with this name already exists")
    role = WorkspaceRole(
        name=name, description=body.description.strip(), permissions=check_assignable(body.permissions)
    )
    db.add(role)
    await db.commit()
    return role
