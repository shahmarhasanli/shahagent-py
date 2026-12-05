"""GET /knowledge/access-subjects: the custom roles and members a restricted document can be opened
to (knowledge.manage). Feeds the access editor."""

from fastapi import APIRouter
from pydantic import BaseModel
from sqlalchemy import select

from app.core.deps import DB
from app.features.knowledge.dependencies import KnowledgeManagerCtx
from app.features.roles.models import WorkspaceRole
from app.features.workspaces.models import Membership, User

router = APIRouter()


class SubjectRole(BaseModel):
    id: str
    name: str
    is_active: bool


class SubjectMember(BaseModel):
    user_id: str
    full_name: str
    email: str


class AccessSubjectsOut(BaseModel):
    roles: list[SubjectRole]
    members: list[SubjectMember]


@router.get("/access-subjects", response_model=AccessSubjectsOut)
async def list_access_subjects(ctx: KnowledgeManagerCtx, db: DB):
    roles = (await db.scalars(select(WorkspaceRole).order_by(WorkspaceRole.name))).all()
    # Membership and User aren't tenant-owned: filter by workspace explicitly.
    users = (
        await db.scalars(
            select(User)
            .join(Membership, Membership.user_id == User.id)
            .where(Membership.tenant_id == ctx.tenant_id)
            .order_by(User.full_name)
        )
    ).all()
    return AccessSubjectsOut(
        roles=[SubjectRole(id=r.id, name=r.name, is_active=r.is_active) for r in roles],
        members=[SubjectMember(user_id=u.id, full_name=u.full_name, email=u.email) for u in users],
    )
