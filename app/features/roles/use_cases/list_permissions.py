"""GET /roles/permissions: the permission catalog, and which ones a custom role may carry."""

from fastapi import APIRouter
from pydantic import BaseModel

from app.core.deps import Ctx
from app.features.roles.service import PERMISSIONS

router = APIRouter()


class PermissionOut(BaseModel):
    code: str
    assignable: bool  # false: only owners and admins hold it


@router.get("/permissions", response_model=list[PermissionOut])
async def list_permissions(ctx: Ctx):
    return [PermissionOut(code=p.code, assignable=p.assignable) for p in PERMISSIONS.values()]
