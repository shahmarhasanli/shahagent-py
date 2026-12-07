"""POST /tools/api-connections/{id}/openapi/import: create tools from chosen operations of an
OpenAPI 3 spec. They start unpublished and enabled for suggested replies only, unless the request
says otherwise. Operations the connection already has (same method and path) are created again
under a new name, so pick them only on purpose."""

from typing import Literal

from fastapi import APIRouter, HTTPException, status
from pydantic import Field

from app.core.deps import DB
from app.features.ai.tools import taken_tool_names
from app.features.api_tools import service
from app.features.api_tools.dependencies import ToolsManagerCtx, get_connection_or_404, read_spec
from app.features.api_tools.schemas import ApiToolOut, SpecSource

router = APIRouter()


class OpenApiImportIn(SpecSource):
    keys: list[str] = Field(min_length=1, max_length=100)  # operation keys from the preview
    publish: bool = False
    use_cases: list[Literal["customer", "staff"]] | None = None


@router.post("/{connection_id}/openapi/import", response_model=list[ApiToolOut])
async def import_openapi(connection_id: str, body: OpenApiImportIn, ctx: ToolsManagerCtx, db: DB):
    await get_connection_or_404(db, connection_id)
    await db.commit()  # release the connection while the spec URL answers
    spec = await read_spec(body)
    by_key = {op.key: op for op in spec.operations}
    unknown = [k for k in body.keys if k not in by_key]
    if unknown:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, f"Not in the spec: {', '.join(unknown[:5])}")
    broken = [f"{k} ({by_key[k].problem})" for k in body.keys if by_key[k].problem]
    if broken:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, f"Can't import: {'; '.join(broken[:5])}")

    connection = await get_connection_or_404(db, connection_id)
    taken = await taken_tool_names(db)
    tools = []
    for key in dict.fromkeys(body.keys):  # each once, in the order given
        op = by_key[key]
        name = service.tool_name(connection.slug, service.slugify(op.name_hint, 36), taken)
        taken.add(name)
        tool = service.new_tool(
            connection,
            name,
            display_name=op.display_name,
            description=op.description,
            method=op.method,
            path=op.path,
            parameters=op.parameters,
            published=body.publish,
            use_cases=body.use_cases,
        )
        db.add(tool)
        tools.append(tool)
    await db.commit()
    for tool in tools:
        await db.refresh(tool)
    return tools
