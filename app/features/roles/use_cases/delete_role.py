"""DELETE /roles/{id}: remove a custom role (roles.manage). Its members lose the role, its
permissions and any access it granted."""

from fastapi import APIRouter, Depends, status

from app.core.deps import DB
from app.features.roles import service
from app.features.roles.dependencies import RolesManagerCtx, get_role_or_404
from app.features.roles.models import WorkspaceRole

router = APIRouter()


@router.delete("/{role_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_role(ctx: RolesManagerCtx, db: DB, role: WorkspaceRole = Depends(get_role_or_404)):
    await service.delete_role(db, role)
