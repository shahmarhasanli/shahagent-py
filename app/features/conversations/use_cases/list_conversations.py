"""GET /conversations: the staff inbox list, newest activity first."""

from fastapi import APIRouter, Query
from sqlalchemy import select

from app.core.deps import DB
from app.features.conversations.dependencies import ConversationReaderCtx
from app.features.conversations.models import Conversation, ConversationStatus
from app.features.conversations.schemas import ConversationOut

router = APIRouter()


@router.get("", response_model=list[ConversationOut])
async def list_conversations(
    ctx: ConversationReaderCtx,
    db: DB,
    status_filter: ConversationStatus | None = Query(None, alias="status"),
    assigned_to_me: bool = False,
    limit: int = Query(50, le=200),
    offset: int = 0,
):
    stmt = select(Conversation)
    if status_filter:
        stmt = stmt.where(Conversation.status == status_filter)
    if assigned_to_me:
        stmt = stmt.where(Conversation.assigned_user_id == ctx.user.id)
    rows = await db.scalars(stmt.order_by(Conversation.last_activity_at.desc()).limit(limit).offset(offset))
    return rows.all()
