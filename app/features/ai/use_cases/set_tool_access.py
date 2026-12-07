"""PUT /ai/tools/{name}/access: limit an AI tool in staff runs to chosen custom roles and/or members,
or open it again (ai.manage).

A restricted tool is offered to a team member's draft only if they also hold its permissions and
either hold ai.manage or are granted access by name or through an active custom role. Roles and
members are both optional: restricted with neither leaves it to ai.manage holders. Customer replies
have no team member behind them, so customer-only tools can't be restricted (422). Applies to the
next run.
"""

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.core.deps import DB
from app.features.ai.dependencies import AiManagerCtx
from app.features.ai.models import AiToolRule
from app.features.ai.tools import STAFF, all_tools
from app.features.roles import service as roles
from app.features.roles.models import ResourceType

router = APIRouter()


class ToolAccessIn(BaseModel):
    restricted: bool
    role_ids: list[str] = Field(default_factory=list, max_length=50)
    user_ids: list[str] = Field(default_factory=list, max_length=200)


class ToolAccessOut(BaseModel):
    name: str
    restricted: bool
    role_ids: list[str]
    user_ids: list[str]


@router.put("/tools/{name}/access", response_model=ToolAccessOut)
async def set_tool_access(name: str, body: ToolAccessIn, ctx: AiManagerCtx, db: DB):
    tool = (await all_tools(db)).get(name)
    if tool is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Tool not found")
    if STAFF not in tool.audiences:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Access rules apply to staff AI tools only")
    if not body.restricted and (body.role_ids or body.user_ids):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Roles and members apply only to a restricted tool")
    if body.restricted:
        await roles.set_grants(
            db,
            ctx.tenant_id,
            ResourceType.AI_TOOL,
            name,
            role_ids=body.role_ids,
            user_ids=body.user_ids,
            created_by=ctx.user.id,
        )
    else:
        await roles.delete_grants(db, ResourceType.AI_TOOL, name)
    rule = await db.scalar(select(AiToolRule).where(AiToolRule.tool_name == name))
    if rule is None:
        db.add(AiToolRule(tool_name=name, restricted=body.restricted))
    else:
        rule.restricted = body.restricted
    await db.commit()
    role_ids, user_ids = await roles.grants_for(db, ResourceType.AI_TOOL, name)
    return ToolAccessOut(name=name, restricted=body.restricted, role_ids=role_ids, user_ids=user_ids)
