"""DELETE /tools/api-connections/{id}: remove a connection and all of its tools, which leave every
use case along with their access rules."""

from fastapi import APIRouter, Response, status

from app.core.deps import DB
from app.features.api_tools.dependencies import (
    ToolsManagerCtx,
    connection_tools,
    forget_tools,
    get_connection_or_404,
)

router = APIRouter()


@router.delete("/{connection_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_connection(connection_id: str, ctx: ToolsManagerCtx, db: DB):
    connection = await get_connection_or_404(db, connection_id)
    await forget_tools(db, [t.name for t in await connection_tools(db, connection_id)])
    await db.delete(connection)
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
