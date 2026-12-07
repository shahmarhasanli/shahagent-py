"""POST /tools/mcp-servers/{id}/test: connect to the server and list its tools, to check the
endpoint and credentials. The result is saved as the server's status."""

from fastapi import APIRouter
from pydantic import BaseModel

from app.core.deps import DB
from app.db import utcnow
from app.features.mcp_connectors import service
from app.features.mcp_connectors.dependencies import ToolsManagerCtx, get_server_or_404

router = APIRouter()


class ConnectionTestOut(BaseModel):
    ok: bool
    error: str | None = None
    server_name: str | None = None
    server_version: str | None = None
    tool_count: int | None = None


@router.post("/{server_id}/test", response_model=ConnectionTestOut)
async def test_server(server_id: str, ctx: ToolsManagerCtx, db: DB):
    server = await get_server_or_404(db, server_id)
    ref = service.ServerRef.of(server)
    await db.commit()  # release the connection while the server answers
    try:
        out = ConnectionTestOut(ok=True, **await service.test_connection(ref))
    except service.McpCallError as e:
        out = ConnectionTestOut(ok=False, error=str(e))
    server.last_test_at, server.last_error = utcnow(), out.error
    await db.commit()
    return out
