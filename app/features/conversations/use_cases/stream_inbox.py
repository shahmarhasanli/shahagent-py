"""GET /conversations/stream: SSE feed of every message in the workspace, for the staff inbox."""

from fastapi import APIRouter
from fastapi.responses import StreamingResponse

from app.core.deps import DB
from app.core.events import sse_stream
from app.features.conversations.dependencies import ConversationReaderCtx

router = APIRouter()


@router.get("/stream")
async def inbox_stream(ctx: ConversationReaderCtx, db: DB):
    """SSE feed of every message in the workspace, for the staff inbox."""
    await db.close()  # don't hold a DB connection for the life of the stream
    return StreamingResponse(sse_stream(f"tenant:{ctx.tenant_id}"), media_type="text/event-stream")
