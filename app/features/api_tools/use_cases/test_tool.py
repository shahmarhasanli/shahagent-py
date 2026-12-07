"""POST /tools/api-tools/{id}/test: call the API once with sample arguments and show the request and
what the AI would read. It really calls the API, so a tool that changes data changes it."""

import jsonschema
from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, Field

from app.core.deps import DB
from app.features.ai.tools import ToolError
from app.features.api_tools import service
from app.features.api_tools.dependencies import ToolsManagerCtx, get_connection_or_404, get_tool_or_404

router = APIRouter()


class ToolTestIn(BaseModel):
    arguments: dict = Field(default_factory=dict)


class ToolTestOut(BaseModel):
    ok: bool  # answered with a status below 400
    status: int | None = None
    result: str | None = None  # the text the AI would read
    error: str | None = None
    request: str | None = None  # method and URL, without headers (they may hold credentials)
    duration_ms: int | None = None


@router.post("/{tool_id}/test", response_model=ToolTestOut)
async def test_tool(tool_id: str, body: ToolTestIn, ctx: ToolsManagerCtx, db: DB):
    tool = await get_tool_or_404(db, tool_id)
    try:
        jsonschema.validate(body.arguments, tool.input_schema)
    except jsonschema.ValidationError as e:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, f"Invalid arguments: {e.message}") from None
    conn = service.ConnectionRef.of(await get_connection_or_404(db, tool.connection_id))
    spec = service.ToolSpec.of(tool)
    await db.close()  # nothing more to save: release the connection while the API answers
    try:
        req = service.build_request(conn, spec, body.arguments)
        result = await service.send(conn, spec, body.arguments)
    except ToolError as e:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(e)) from None
    except service.ApiCallError as e:
        return ToolTestOut(ok=False, error=str(e))
    error = service.status_error(result.status, result.text)
    return ToolTestOut(
        ok=error is None,
        status=result.status,
        result=result.text,
        error=str(error) if error else None,
        request=f"{req.method} {req.url}",
        duration_ms=result.duration_ms,
    )
