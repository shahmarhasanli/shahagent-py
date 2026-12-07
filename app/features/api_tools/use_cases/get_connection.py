"""GET /tools/api-connections/{id}: one connection with its tools."""

from fastapi import APIRouter

from app.core.deps import DB
from app.features.api_tools.dependencies import ToolsReaderCtx, connection_tools, get_connection_or_404
from app.features.api_tools.schemas import ApiConnectionDetailOut

router = APIRouter()


@router.get("/{connection_id}", response_model=ApiConnectionDetailOut)
async def get_connection(connection_id: str, ctx: ToolsReaderCtx, db: DB):
    connection = await get_connection_or_404(db, connection_id)
    return ApiConnectionDetailOut.detail(connection, await connection_tools(db, connection_id))
