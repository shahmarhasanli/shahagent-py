"""DELETE /tools/mcp-servers/{id}: disconnect a server. Its tools leave every use case, and their
access rules go with them."""

from fastapi import APIRouter, Response, status

from app.core.deps import DB
from app.features.mcp_connectors.dependencies import ToolsManagerCtx, forget_tools, get_server_or_404, server_tools

router = APIRouter()


@router.delete("/{server_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_server(server_id: str, ctx: ToolsManagerCtx, db: DB):
    server = await get_server_or_404(db, server_id)
    await forget_tools(db, [t.name for t in await server_tools(db, server_id)])
    await db.delete(server)
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
