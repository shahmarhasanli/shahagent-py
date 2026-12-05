"""GET /roles: the workspace's custom roles."""

from fastapi import APIRouter
from sqlalchemy import select

from app.core.deps import DB, Ctx
from app.features.roles.models import WorkspaceRole
from app.features.roles.schemas import RoleOut

router = APIRouter()


@router.get("", response_model=list[RoleOut])
async def list_roles(ctx: Ctx, db: DB):
    return (await db.scalars(select(WorkspaceRole).order_by(WorkspaceRole.name))).all()
