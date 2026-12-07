"""GET /tools/api-connections: the workspace's API connections with tool and published counts."""

from collections import defaultdict

from fastapi import APIRouter
from sqlalchemy import select

from app.core.deps import DB
from app.features.api_tools.dependencies import ToolsReaderCtx
from app.features.api_tools.models import ApiConnection, ApiTool
from app.features.api_tools.schemas import ApiConnectionOut

router = APIRouter()


@router.get("", response_model=list[ApiConnectionOut])
async def list_connections(ctx: ToolsReaderCtx, db: DB):
    connections = (await db.scalars(select(ApiConnection).order_by(ApiConnection.name))).all()
    by_connection: dict[str, list[ApiTool]] = defaultdict(list)
    for tool in (await db.scalars(select(ApiTool))).all():
        by_connection[tool.connection_id].append(tool)
    return [ApiConnectionOut.of(c, by_connection[c.id]) for c in connections]
