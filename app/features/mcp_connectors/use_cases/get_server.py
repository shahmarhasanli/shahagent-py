"""GET /tools/mcp-servers/{id}: one server with the tools it listed at the last discovery and the
tools imported from it."""

from fastapi import APIRouter

from app.core.deps import DB
from app.features.mcp_connectors.dependencies import ToolsReaderCtx, get_server_or_404, server_tools
from app.features.mcp_connectors.schemas import McpServerDetailOut

router = APIRouter()


@router.get("/{server_id}", response_model=McpServerDetailOut)
async def get_server(server_id: str, ctx: ToolsReaderCtx, db: DB):
    server = await get_server_or_404(db, server_id)
    return McpServerDetailOut.detail(server, await server_tools(db, server_id))
