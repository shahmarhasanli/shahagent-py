"""GET /public/widget/session/messages: the visitor's thread, without internal notes (public)."""

from fastapi import APIRouter
from sqlalchemy import select

from app.core.deps import DB
from app.features.conversations.models import Message
from app.features.conversations.schemas import MessageOut
from app.features.widget.dependencies import WidgetSession

router = APIRouter()


@router.get("/session/messages", response_model=list[MessageOut])
async def visitor_messages(session: WidgetSession, db: DB):
    rows = await db.scalars(
        select(Message)
        .where(Message.conversation_id == session.conversation_id, Message.is_internal.is_(False))
        .order_by(Message.created_at)
        .limit(500)
    )
    return rows.all()
