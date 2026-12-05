"""GET /roles/members: every member of the workspace with their base role and custom roles."""

from fastapi import APIRouter
from pydantic import BaseModel
from sqlalchemy import select

from app.core.deps import DB, Ctx
from app.features.roles.models import MemberRole
from app.features.workspaces.models import Membership, User

router = APIRouter()


class RoleMemberOut(BaseModel):
    user_id: str
    full_name: str
    email: str
    base_role: str  # owner, admin or agent
    role_ids: list[str]


@router.get("/members", response_model=list[RoleMemberOut])
async def list_role_members(ctx: Ctx, db: DB):
    # Membership and User aren't tenant-owned: filter by workspace explicitly.
    members = (
        await db.execute(
            select(Membership, User)
            .join(User, User.id == Membership.user_id)
            .where(Membership.tenant_id == ctx.tenant_id)
            .order_by(User.full_name)
        )
    ).all()
    assigned: dict[str, list[str]] = {}
    for user_id, role_id in (await db.execute(select(MemberRole.user_id, MemberRole.role_id))).all():
        assigned.setdefault(user_id, []).append(role_id)
    return [
        RoleMemberOut(
            user_id=u.id,
            full_name=u.full_name,
            email=u.email,
            base_role=m.role.value,
            role_ids=sorted(assigned.get(u.id, [])),
        )
        for m, u in members
    ]
