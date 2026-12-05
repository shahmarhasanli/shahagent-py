"""GET /workspace/members: teammates in this workspace."""

from fastapi import APIRouter
from sqlalchemy import select

from app.core.deps import DB, Ctx
from app.features.workspaces.models import Membership, User
from app.features.workspaces.schemas import MemberOut

router = APIRouter()


@router.get("/members", response_model=list[MemberOut])
async def list_members(ctx: Ctx, db: DB):
    # Membership and User are not tenant-owned tables, so filter by workspace explicitly.
    rows = await db.execute(
        select(Membership, User).join(User, User.id == Membership.user_id).where(Membership.tenant_id == ctx.tenant_id)
    )
    return [MemberOut(user_id=u.id, email=u.email, full_name=u.full_name, role=m.role) for m, u in rows.all()]
