"""PATCH /tools/mcp-tools/{id}: publish or unpublish an MCP tool, choose its use cases, or change
the name and description the AI reads. Applies to the next AI run."""

from typing import Literal

from fastapi import APIRouter
from pydantic import BaseModel, Field

from app.core.deps import DB
from app.features.mcp_connectors.dependencies import ToolsManagerCtx, get_tool_or_404
from app.features.mcp_connectors.schemas import McpToolOut

router = APIRouter()


class McpToolPatch(BaseModel):
    display_name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=4000)  # how the AI decides to use it
    published: bool | None = None
    use_cases: list[Literal["customer", "staff"]] | None = None
    max_result_chars: int | None = Field(default=None, ge=500, le=50_000)


@router.patch("/{tool_id}", response_model=McpToolOut)
async def update_tool(tool_id: str, body: McpToolPatch, ctx: ToolsManagerCtx, db: DB):
    tool = await get_tool_or_404(db, tool_id)
    changes = body.model_dump(exclude_unset=True, exclude_none=True)
    if "use_cases" in changes:
        changes["use_cases"] = sorted(set(changes["use_cases"]))
    for key, value in changes.items():
        setattr(tool, key, value)
    await db.commit()
    await db.refresh(tool)
    return tool
