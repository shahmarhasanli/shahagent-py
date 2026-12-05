"""GET /auth/me and GET /auth/workspaces: who is signed in and which workspaces they belong to."""

from fastapi import APIRouter

from app.core.deps import CurrentUser
from app.features.auth.schemas import UserOut, user_workspaces
from app.features.workspaces.schemas import WorkspaceOut

router = APIRouter()


@router.get("/me", response_model=UserOut)
async def me(user: CurrentUser):
    return user


@router.get("/workspaces", response_model=list[WorkspaceOut])
async def my_workspaces(user: CurrentUser):
    return user_workspaces(user)
