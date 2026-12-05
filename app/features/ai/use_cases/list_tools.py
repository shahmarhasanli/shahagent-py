"""GET /ai/tools: every AI tool, who it is for, the permissions a team member needs, and the
workspace's access rule for staff runs (ai.manage)."""

from fastapi import APIRouter
from pydantic import BaseModel
from sqlalchemy import select

from app.core.deps import DB
from app.features.ai.dependencies import AiManagerCtx
from app.features.ai.models import AiToolRule
from app.features.ai.tools import TOOLS
from app.features.roles import service as roles
from app.features.roles.models import ResourceType

router = APIRouter()


class AiToolOut(BaseModel):
    name: str
    description: str
    audiences: list[str]  # customer: customer replies; staff: drafts, acting as the member
    permissions: list[str]  # all needed by a team member in staff runs
    restricted: bool = False  # staff runs: only ai.manage holders and those granted access
    role_ids: list[str] = []
    user_ids: list[str] = []


@router.get("/tools", response_model=list[AiToolOut])
async def list_tools(ctx: AiManagerCtx, db: DB):
    restricted = set((await db.scalars(select(AiToolRule.tool_name).where(AiToolRule.restricted.is_(True)))).all())
    out = []
    for tool in TOOLS.values():
        role_ids, user_ids = (
            await roles.grants_for(db, ResourceType.AI_TOOL, tool.name) if tool.name in restricted else ([], [])
        )
        out.append(
            AiToolOut(
                name=tool.name,
                description=tool.description,
                audiences=sorted(tool.audiences),
                permissions=list(tool.permissions),
                restricted=tool.name in restricted,
                role_ids=role_ids,
                user_ids=user_ids,
            )
        )
    return out
