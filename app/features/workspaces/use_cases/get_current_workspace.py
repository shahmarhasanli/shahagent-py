"""GET /workspace: the workspace named in X-Tenant-Id, with the caller's role and permissions in it."""

from fastapi import APIRouter

from app.core.deps import Ctx
from app.features.workspaces.schemas import WorkspaceOut

router = APIRouter()


@router.get("", response_model=WorkspaceOut)
async def current_workspace(ctx: Ctx):
    t = ctx.tenant
    return WorkspaceOut(id=t.id, name=t.name, slug=t.slug, role=ctx.role, permissions=sorted(ctx.permissions))
