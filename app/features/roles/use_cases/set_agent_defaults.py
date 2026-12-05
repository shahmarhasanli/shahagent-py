"""PUT /roles/base/agent: set what every agent may do in this workspace (roles.manage).

Narrow it to take abilities away from agents (they get 403 on those endpoints at once), then give
them back to some through custom roles. `reset: true` returns to the built-in defaults. Only
permissions a custom role could carry are accepted (422 otherwise); owners and admins always hold
every permission.
"""

from fastapi import APIRouter
from pydantic import BaseModel, Field
from sqlalchemy import delete, select

from app.core.deps import DB
from app.features.roles.dependencies import RolesManagerCtx
from app.features.roles.models import BaseRolePermissions
from app.features.roles.service import DEFAULT_AGENT_PERMISSIONS, check_assignable
from app.features.workspaces.models import Role

router = APIRouter()


class AgentDefaultsIn(BaseModel):
    permissions: list[str] = Field(default_factory=list, max_length=100)
    reset: bool = False


class AgentDefaultsSaved(BaseModel):
    permissions: list[str]
    is_default: bool


@router.put("/base/agent", response_model=AgentDefaultsSaved)
async def set_agent_defaults(body: AgentDefaultsIn, ctx: RolesManagerCtx, db: DB):
    if body.reset:
        await db.execute(delete(BaseRolePermissions).where(BaseRolePermissions.role == Role.agent.value))
        await db.commit()
        return AgentDefaultsSaved(permissions=sorted(DEFAULT_AGENT_PERMISSIONS), is_default=True)
    codes = check_assignable(body.permissions)
    row = await db.scalar(select(BaseRolePermissions).where(BaseRolePermissions.role == Role.agent.value))
    if row is None:
        db.add(BaseRolePermissions(role=Role.agent.value, permissions=codes))
    else:
        row.permissions = codes
    await db.commit()
    return AgentDefaultsSaved(permissions=codes, is_default=False)
