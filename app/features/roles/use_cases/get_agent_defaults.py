"""GET /roles/base/agent: what every agent may do in this workspace before custom roles add more."""

from fastapi import APIRouter
from pydantic import BaseModel

from app.core.deps import DB, Ctx
from app.features.roles.service import DEFAULT_AGENT_PERMISSIONS, agent_base_permissions

router = APIRouter()


class AgentDefaultsOut(BaseModel):
    permissions: list[str]
    is_default: bool  # true: the workspace hasn't changed them


@router.get("/base/agent", response_model=AgentDefaultsOut)
async def get_agent_defaults(ctx: Ctx, db: DB):
    custom = await agent_base_permissions(db)
    return AgentDefaultsOut(
        permissions=sorted(custom if custom is not None else DEFAULT_AGENT_PERMISSIONS), is_default=custom is None
    )
