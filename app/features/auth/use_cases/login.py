"""POST /auth/login: exchange email and password for an access token."""

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, EmailStr
from sqlalchemy import select

from app.core.deps import DB
from app.features.auth.schemas import TokenOut, user_workspaces
from app.features.workspaces.models import User
from app.security import create_access_token, verify_password

router = APIRouter()


class LoginIn(BaseModel):
    email: EmailStr
    password: str


@router.post("/login", response_model=TokenOut)
async def login(body: LoginIn, db: DB):
    user = await db.scalar(select(User).where(User.email == body.email.lower()))
    if user is None or not user.is_active or not verify_password(body.password, user.password_hash):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid email or password")
    return TokenOut(access_token=create_access_token(user.id), workspaces=user_workspaces(user))
