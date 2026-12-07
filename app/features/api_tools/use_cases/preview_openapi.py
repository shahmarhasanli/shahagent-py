"""POST /tools/api-connections/{id}/openapi/preview: read an OpenAPI 3 spec (pasted, uploaded or
from a URL) and list its operations as the tools they would become, with the reason for any that
can't be imported. Nothing is saved."""

from fastapi import APIRouter
from pydantic import BaseModel

from app.core.deps import DB
from app.features.ai.tools import taken_tool_names
from app.features.api_tools import service
from app.features.api_tools.dependencies import ToolsManagerCtx, connection_tools, get_connection_or_404, read_spec
from app.features.api_tools.schemas import SpecSource

router = APIRouter()


class OperationOut(BaseModel):
    key: str  # "GET /orders/{id}": what the import takes
    method: str
    path: str
    name: str  # the name the AI would see
    display_name: str
    description: str
    parameters: list[dict]
    read_only: bool
    problem: str | None  # why it can't be imported
    exists: bool  # the connection already has a tool for this method and path


class OpenApiPreviewOut(BaseModel):
    title: str
    version: str
    servers: list[str]  # the spec's server URLs; tool paths are added to the connection's base URL
    operations: list[OperationOut]


@router.post("/{connection_id}/openapi/preview", response_model=OpenApiPreviewOut)
async def preview_openapi(connection_id: str, body: SpecSource, ctx: ToolsManagerCtx, db: DB):
    connection = await get_connection_or_404(db, connection_id)
    slug = connection.slug
    existing = {(t.method, t.path) for t in await connection_tools(db, connection_id)}
    taken = await taken_tool_names(db)
    await db.commit()  # release the connection while the spec URL answers
    spec = await read_spec(body)
    operations = []
    for op in spec.operations:
        name = service.tool_name(slug, service.slugify(op.name_hint, 36), taken)
        taken.add(name)
        operations.append(
            OperationOut(
                key=op.key,
                method=op.method,
                path=op.path,
                name=name,
                display_name=op.display_name,
                description=op.description,
                parameters=op.parameters,
                read_only=op.method == "GET",
                problem=op.problem,
                exists=(op.method, op.path) in existing,
            )
        )
    return OpenApiPreviewOut(title=spec.title, version=spec.version, servers=spec.servers, operations=operations)
