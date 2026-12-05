"""PUT /roles/members/{user_id}: set a member's custom roles (roles.manage). Replaces the list.
404 if the user isn't a member of this workspace or a role isn't this workspace's."""

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import delete, select

from app.core.deps import DB
from app.features.roles import service
from app.features.roles.dependencies import RolesManagerCtx
from app.features.roles.models import MemberRole, WorkspaceRole

router = APIRouter()


class MemberRolesIn(BaseModel):
    role_ids: list[str] = Field(default_factory=list, max_length=50)


class MemberRolesOut(BaseModel):
    user_id: str
    role_ids: list[str]


@router.put("/members/{user_id}", response_model=MemberRolesOut)
async def set_member_roles(user_id: str, body: MemberRolesIn, ctx: RolesManagerCtx, db: DB):
    if not await service.is_member(db, ctx.tenant_id, user_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Member not found")
    wanted = set(body.role_ids)
    found = set((await db.scalars(select(WorkspaceRole.id).where(WorkspaceRole.id.in_(wanted)))).all())
    if found != wanted:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Role not found")
    await db.execute(delete(MemberRole).where(MemberRole.user_id == user_id))
    for role_id in sorted(wanted):
        db.add(MemberRole(user_id=user_id, role_id=role_id))
    await db.commit()
    return MemberRolesOut(user_id=user_id, role_ids=sorted(wanted))
