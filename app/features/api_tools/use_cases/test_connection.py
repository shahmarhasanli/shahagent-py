"""POST /tools/api-connections/{id}/test: send one GET to the base URL (or a path under it) with the
connection's headers and authentication, to check the address and credentials."""

from fastapi import APIRouter
from pydantic import BaseModel, Field

from app.core.deps import DB
from app.db import utcnow
from app.features.api_tools import service
from app.features.api_tools.dependencies import ToolsManagerCtx, get_connection_or_404

router = APIRouter()


class ConnectionTestIn(BaseModel):
    path: str = Field(default="", max_length=500)  # e.g. /health; empty: the base URL itself


class ConnectionTestOut(BaseModel):
    ok: bool  # answered with a status below 400
    status: int | None = None
    error: str | None = None
    body: str | None = None  # the start of the answer
    duration_ms: int | None = None


@router.post("/{connection_id}/test", response_model=ConnectionTestOut)
async def test_connection(connection_id: str, ctx: ToolsManagerCtx, db: DB, body: ConnectionTestIn | None = None):
    connection = await get_connection_or_404(db, connection_id)
    ref = service.ConnectionRef.of(connection)
    await db.commit()  # release the connection while the API answers
    try:
        result = await service.check_connection(ref, body.path if body else "")
    except service.ApiCallError as e:
        out = ConnectionTestOut(ok=False, error=str(e))
    else:
        error = None if result.status < 400 else f"HTTP {result.status}"
        if result.status in (401, 403):
            error += ": check the credentials"
        out = ConnectionTestOut(
            ok=error is None, status=result.status, error=error, body=result.text, duration_ms=result.duration_ms
        )
    connection.last_test_at, connection.last_error = utcnow(), out.error
    await db.commit()
    return out
