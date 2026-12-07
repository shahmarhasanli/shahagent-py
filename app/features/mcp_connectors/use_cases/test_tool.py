"""POST /tools/mcp-tools/{id}/test: run an MCP tool once with sample arguments and show what the AI
would receive. It really runs on the server, so a tool that changes data changes it."""

import time

import jsonschema
from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, Field

from app.core.deps import DB
from app.features.mcp_connectors import service
from app.features.mcp_connectors.dependencies import ToolsManagerCtx, get_server_or_404, get_tool_or_404

router = APIRouter()


class ToolTestIn(BaseModel):
    arguments: dict = Field(default_factory=dict)


class ToolTestOut(BaseModel):
    ok: bool  # reached the server and the tool didn't report an error
    result: str | None = None  # the text the AI would read
    error: str | None = None
    duration_ms: int


@router.post("/{tool_id}/test", response_model=ToolTestOut)
async def test_tool(tool_id: str, body: ToolTestIn, ctx: ToolsManagerCtx, db: DB):
    tool = await get_tool_or_404(db, tool_id)
    try:
        jsonschema.validate(body.arguments, tool.input_schema)
    except jsonschema.ValidationError as e:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, f"Invalid arguments: {e.message}") from None
    except jsonschema.SchemaError:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "The tool's input schema is invalid") from None
    ref = service.ServerRef.of(await get_server_or_404(db, tool.server_id))
    remote, max_chars = tool.remote_name, tool.max_result_chars
    await db.close()  # nothing more to save: release the connection while the server answers
    started = time.perf_counter()
    try:
        text, is_error = await service.call_tool(ref, remote, body.arguments, max_chars=max_chars)
    except service.McpCallError as e:
        return ToolTestOut(ok=False, error=str(e), duration_ms=round((time.perf_counter() - started) * 1000))
    ms = round((time.perf_counter() - started) * 1000)
    return ToolTestOut(ok=not is_error, result=text, error=text if is_error else None, duration_ms=ms)
