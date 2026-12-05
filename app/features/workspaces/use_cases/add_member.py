"""POST /workspace/members: add a teammate (owners and admins only)."""

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import select

from app.core.deps import DB
from app.features.workspaces.dependencies import MembersManagerCtx
from app.features.workspaces.models import Membership, Role, User
from app.features.workspaces.schemas import MemberOut
from app.security import hash_password

router = APIRouter()


class MemberIn(BaseModel):
    email: EmailStr
    full_name: str
    password: str = Field(min_length=8)
    role: Role = Role.agent


@router.post("/members", response_model=MemberOut, status_code=status.HTTP_201_CREATED)
async def add_member(body: MemberIn, ctx: MembersManagerCtx, db: DB):
    """Add a teammate. Existing users are attached; new ones are created with the given password."""
    email = body.email.lower()
    user = await db.scalar(select(User).where(User.email == email))
    if user is None:
        user = User(email=email, full_name=body.full_name, password_hash=hash_password(body.password))
        db.add(user)
        await db.flush()
    elif await db.scalar(
        select(Membership).where(Membership.tenant_id == ctx.tenant_id, Membership.user_id == user.id)
    ):
        raise HTTPException(status.HTTP_409_CONFLICT, "Already a member")
    db.add(Membership(tenant_id=ctx.tenant_id, user_id=user.id, role=body.role))
    await db.commit()
    return MemberOut(user_id=user.id, email=user.email, full_name=user.full_name, role=body.role)
