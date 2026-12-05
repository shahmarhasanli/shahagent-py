"""Visitor live updates (public).

POST /public/widget/session/stream-ticket swaps the session token for a 60-second single-use
ticket, and GET /public/widget/session/stream opens SSE with it, so the long-lived token never
lands in a URL or server logs.
"""

from datetime import timedelta

from fastapi import APIRouter, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from app.config import get_settings
from app.core.deps import DB
from app.core.events import sse_stream
from app.features.widget.dependencies import WidgetSession, load_session, redeem_stream_ticket
from app.security import create_stream_ticket

router = APIRouter()


class StreamTicketOut(BaseModel):
    ticket: str
    expires_in: int


@router.post("/session/stream-ticket", response_model=StreamTicketOut)
async def stream_ticket(session: WidgetSession):
    """Exchange the session token for a short-lived, single-use ticket to open the SSE stream."""
    seconds = get_settings().widget_stream_ticket_seconds
    return StreamTicketOut(
        ticket=create_stream_ticket(session.id, session.tenant_id, timedelta(seconds=seconds)), expires_in=seconds
    )


@router.get("/session/stream")
async def visitor_stream(db: DB, ticket: str = Query(description="From POST /session/stream-ticket")):
    """SSE: `message` events (staff/AI replies) and `typing` events."""
    payload = redeem_stream_ticket(ticket)
    session = await load_session(db, payload["sub"], payload["tid"])
    conversation_id = session.conversation_id
    await db.close()  # don't hold a DB connection for the life of the stream
    return StreamingResponse(sse_stream(f"conv:{conversation_id}"), media_type="text/event-stream")
