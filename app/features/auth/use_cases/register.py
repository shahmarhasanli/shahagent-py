"""POST /auth/register: self-service sign-up. Creates the user and their first workspace, owned by them."""

import re
import secrets

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import select

from app.core.deps import DB
from app.features.ai.models import TenantAiSettings
from app.features.auth.schemas import TokenOut, user_workspaces
from app.features.workspaces.models import Membership, Role, Tenant, User
from app.security import create_access_token, hash_password

router = APIRouter()


class RegisterIn(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8)
    full_name: str = Field(min_length=1, max_length=200)
    workspace_name: str = Field(min_length=1, max_length=200)


def _slugify(name: str) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:60] or "workspace"
    return f"{base}-{secrets.token_hex(3)}"


@router.post("/register", response_model=TokenOut, status_code=status.HTTP_201_CREATED)
async def register(body: RegisterIn, db: DB):
    """Self-service sign-up: creates the user, their first workspace, and makes them owner."""
    email = body.email.lower()
    if await db.scalar(select(User).where(User.email == email)):
        raise HTTPException(status.HTTP_409_CONFLICT, "Email already registered")
    user = User(email=email, full_name=body.full_name, password_hash=hash_password(body.password))
    tenant = Tenant(name=body.workspace_name, slug=_slugify(body.workspace_name))
    db.add_all([user, tenant])
    await db.flush()
    db.add(Membership(tenant_id=tenant.id, user_id=user.id, role=Role.owner))
    db.add(TenantAiSettings(tenant_id=tenant.id))
    await db.commit()
    await db.refresh(user, ["memberships"])
    return TokenOut(access_token=create_access_token(user.id), workspaces=user_workspaces(user))
