"""GET /conversations/{id}/messages: the thread, oldest first, with `before` for paging back."""

from fastapi import APIRouter, Query
from sqlalchemy import select

from app.core.deps import DB
from app.features.conversations.dependencies import ConversationReaderCtx, get_conversation_or_404
from app.features.conversations.models import Message
from app.features.conversations.schemas import MessageOut

router = APIRouter()


@router.get("/{conversation_id}/messages", response_model=list[MessageOut])
async def list_messages(
    conversation_id: str, ctx: ConversationReaderCtx, db: DB, limit: int = Query(100, le=500), before: str | None = None
):
    await get_conversation_or_404(db, conversation_id)
    stmt = select(Message).where(Message.conversation_id == conversation_id)
    if before:
        pivot = await db.get(Message, before)
        if pivot:
            stmt = stmt.where(Message.created_at < pivot.created_at)
    rows = await db.scalars(stmt.order_by(Message.created_at.desc()).limit(limit))
    return list(reversed(rows.all()))
