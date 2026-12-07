"""GET /tools/mcp-servers: the workspace's MCP servers with imported and published tool counts."""

from collections import defaultdict

from fastapi import APIRouter
from sqlalchemy import select

from app.core.deps import DB
from app.features.mcp_connectors.dependencies import ToolsReaderCtx
from app.features.mcp_connectors.models import McpServer, McpTool
from app.features.mcp_connectors.schemas import McpServerOut

router = APIRouter()


@router.get("", response_model=list[McpServerOut])
async def list_servers(ctx: ToolsReaderCtx, db: DB):
    servers = (await db.scalars(select(McpServer).order_by(McpServer.name))).all()
    by_server: dict[str, list[McpTool]] = defaultdict(list)
    for tool in (await db.scalars(select(McpTool))).all():
        by_server[tool.server_id].append(tool)
    return [McpServerOut.of(s, by_server[s.id]) for s in servers]
