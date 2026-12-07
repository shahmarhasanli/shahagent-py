"""POST /tools/api-tools: define an HTTP tool on a connection (method, path, parameters). It starts
unpublished and, unless `use_cases` says otherwise, enabled for suggested replies only."""

from typing import Literal

from fastapi import APIRouter, status
from pydantic import BaseModel, Field

from app.core.deps import DB
from app.features.ai.tools import STAFF, taken_tool_names
from app.features.api_tools import service
from app.features.api_tools.dependencies import ToolsManagerCtx, definition, get_connection_or_404
from app.features.api_tools.models import ApiTool
from app.features.api_tools.schemas import ApiToolOut, ParameterIn

router = APIRouter()


class ApiToolIn(BaseModel):
    connection_id: str
    display_name: str = Field(min_length=1, max_length=200)
    # The name the AI sees is "<connection slug>_<name>"; made from display_name when left out.
    name: str | None = Field(default=None, max_length=36, pattern=r"^[A-Za-z0-9_-]+$")
    description: str = Field(default="", max_length=4000)  # how the AI decides to use it
    method: Literal["GET", "POST", "PUT", "PATCH", "DELETE"] = "GET"
    path: str = Field(min_length=1, max_length=500)
    parameters: list[ParameterIn] = Field(default_factory=list, max_length=50)
    published: bool = False
    use_cases: list[Literal["customer", "staff"]] | None = None
    timeout_s: int = Field(default=20, ge=1, le=60)
    max_result_chars: int = Field(default=8000, ge=500, le=50_000)


@router.post("", response_model=ApiToolOut, status_code=status.HTTP_201_CREATED)
async def create_tool(body: ApiToolIn, ctx: ToolsManagerCtx, db: DB):
    connection = await get_connection_or_404(db, body.connection_id)
    params, schema, strict = definition(body.method, body.path, body.parameters)
    name = service.tool_name(
        connection.slug, body.name or service.slugify(body.display_name, 36), await taken_tool_names(db)
    )
    tool = ApiTool(
        connection_id=connection.id,
        name=name,
        display_name=body.display_name.strip(),
        description=body.description,
        method=body.method,
        path=body.path.strip(),
        parameters=params,
        input_schema=schema,
        strict=strict,
        read_only=body.method == "GET",
        published=body.published,
        use_cases=sorted(set(body.use_cases)) if body.use_cases is not None else [STAFF],
        timeout_s=body.timeout_s,
        max_result_chars=body.max_result_chars,
    )
    db.add(tool)
    await db.commit()
    await db.refresh(tool)
    return tool
