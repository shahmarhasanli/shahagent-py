"""POST /tools/mcp-servers/{id}/discover: ask the server which tools it offers and remember the list
(imported tools are unchanged). 502 with the reason when the server can't be reached."""

from fastapi import APIRouter, HTTPException, status

from app.core.deps import DB
from app.db import utcnow
from app.features.mcp_connectors import service
from app.features.mcp_connectors.dependencies import ToolsManagerCtx, get_server_or_404, server_tools
from app.features.mcp_connectors.schemas import McpServerDetailOut

router = APIRouter()


@router.post("/{server_id}/discover", response_model=McpServerDetailOut)
async def discover_tools(server_id: str, ctx: ToolsManagerCtx, db: DB):
    server = await get_server_or_404(db, server_id)
    ref = service.ServerRef.of(server)
    await db.commit()  # release the connection while the server answers
    try:
        found = await service.discover(ref)
    except service.McpCallError as e:
        server.last_test_at, server.last_error = utcnow(), str(e)
        await db.commit()
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(e)) from None
    server.discovered, server.discovered_at = found, utcnow()
    server.last_test_at, server.last_error = utcnow(), None
    await db.commit()
    return McpServerDetailOut.detail(server, await server_tools(db, server_id))
