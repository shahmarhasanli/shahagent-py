"""GET /subagents/tool-catalog: every tool a subagent can use (built-in, and the workspace's
published MCP and API tools), with where it works and which subagent already has it."""

from fastapi import APIRouter
from pydantic import BaseModel

from app.core.deps import DB
from app.features.subagents.dependencies import SubagentsReaderCtx, assignable_tools, owners

router = APIRouter()


class CatalogToolOut(BaseModel):
    name: str
    description: str
    source: str  # builtin | mcp | api
    read_only: bool
    use_cases: list[str]  # customer: customer chats; staff: suggested replies
    permissions: list[str]  # a team member needs these in suggested replies
    assigned_to: str | None = None  # the subagent that has it
    assigned_to_name: str | None = None


@router.get("/tool-catalog", response_model=list[CatalogToolOut])
async def tool_catalog(ctx: SubagentsReaderCtx, db: DB):
    taken = await owners(db)
    out = []
    for tool in (await assignable_tools(db)).values():
        sub = taken.get(tool.name)
        out.append(
            CatalogToolOut(
                name=tool.name,
                description=tool.description,
                source=tool.source,
                read_only=tool.read_only,
                use_cases=sorted(tool.audiences),
                permissions=list(tool.permissions),
                assigned_to=sub.id if sub else None,
                assigned_to_name=sub.display_name if sub else None,
            )
        )
    return out
