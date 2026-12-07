"""POST /tools/mcp-servers/{id}/import: turn discovered tools into workspace tools, optionally
published at once. New tools are enabled for suggested replies only unless `use_cases` says
otherwise, so nothing reaches customers without a choice. Already imported tools are returned as
they are."""

from typing import Literal

import jsonschema
from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, Field

from app.core.deps import DB
from app.features.ai.tools import STAFF, taken_tool_names
from app.features.mcp_connectors import service
from app.features.mcp_connectors.dependencies import ToolsManagerCtx, get_server_or_404, server_tools
from app.features.mcp_connectors.models import McpTool
from app.features.mcp_connectors.schemas import McpToolOut

router = APIRouter()


class ImportIn(BaseModel):
    names: list[str] = Field(min_length=1, max_length=100)  # tool names as the server lists them
    publish: bool = False
    use_cases: list[Literal["customer", "staff"]] | None = None  # default: suggested replies only


def _valid_schema(schema: object) -> bool:
    if not isinstance(schema, dict) or schema.get("type", "object") != "object":
        return False
    try:
        jsonschema.validators.validator_for(schema).check_schema(schema)
    except jsonschema.SchemaError:
        return False
    return True


@router.post("/{server_id}/import", response_model=list[McpToolOut])
async def import_tools(server_id: str, body: ImportIn, ctx: ToolsManagerCtx, db: DB):
    server = await get_server_or_404(db, server_id)
    discovered = {d["name"]: d for d in server.discovered or []}
    unknown = [n for n in body.names if n not in discovered]
    if unknown:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, f"Not in the last discovery: {', '.join(unknown[:10])}"
        )
    invalid = [n for n in body.names if not _valid_schema(discovered[n]["input_schema"])]
    if invalid:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            f"These tools have an invalid input schema: {', '.join(invalid[:10])}",
        )
    existing = {t.remote_name: t for t in await server_tools(db, server_id)}
    taken = await taken_tool_names(db)  # MCP and API tools share one namespace
    use_cases = sorted(set(body.use_cases)) if body.use_cases is not None else [STAFF]
    out = []
    for remote in dict.fromkeys(body.names):
        if remote in existing:
            out.append(existing[remote])
            continue
        found = discovered[remote]
        name = service.tool_name(server.slug, remote, taken)
        taken.add(name)
        tool = McpTool(
            server_id=server.id,
            remote_name=remote,
            name=name,
            display_name=(found.get("title") or remote)[:200],
            description=found.get("description") or "",
            input_schema=found["input_schema"],
            strict=service.strict_compatible(found["input_schema"]),
            read_only=bool(found.get("read_only")),
            published=body.publish,
            use_cases=use_cases,
        )
        db.add(tool)
        out.append(tool)
    await db.commit()
    return [McpToolOut.model_validate(t) for t in out]
