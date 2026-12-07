"""PATCH /tools/api-tools/{id}: change an API tool's request, parameters, description, publishing
or use cases. Its AI-facing name stays, so access rules keep applying. Applies to the next AI run."""

from typing import Literal

from fastapi import APIRouter
from pydantic import BaseModel, Field

from app.core.deps import DB
from app.features.api_tools.dependencies import ToolsManagerCtx, definition, get_tool_or_404
from app.features.api_tools.schemas import ApiToolOut, ParameterIn

router = APIRouter()


class ApiToolPatch(BaseModel):
    display_name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=4000)
    method: Literal["GET", "POST", "PUT", "PATCH", "DELETE"] | None = None
    path: str | None = Field(default=None, min_length=1, max_length=500)
    parameters: list[ParameterIn] | None = Field(default=None, max_length=50)
    published: bool | None = None
    use_cases: list[Literal["customer", "staff"]] | None = None
    timeout_s: int | None = Field(default=None, ge=1, le=60)
    max_result_chars: int | None = Field(default=None, ge=500, le=50_000)


@router.patch("/{tool_id}", response_model=ApiToolOut)
async def update_tool(tool_id: str, body: ApiToolPatch, ctx: ToolsManagerCtx, db: DB):
    tool = await get_tool_or_404(db, tool_id)
    if body.method is not None or body.path is not None or body.parameters is not None:
        method, path = body.method or tool.method, (body.path or tool.path).strip()
        parameters = body.parameters
        if parameters is None:
            parameters = [ParameterIn(**p) for p in tool.parameters]
        tool.parameters, tool.input_schema, tool.strict = definition(method, path, parameters)
        tool.method, tool.path, tool.read_only = method, path, method == "GET"
    for field in ("display_name", "description", "published", "timeout_s", "max_result_chars"):
        value = getattr(body, field)
        if value is not None:
            setattr(tool, field, value)
    if body.use_cases is not None:
        tool.use_cases = sorted(set(body.use_cases))
    await db.commit()
    await db.refresh(tool)
    return tool
