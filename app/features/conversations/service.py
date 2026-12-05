from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.events import broker
from app.db import utcnow
from app.features.conversations.models import Conversation, Message, SenderType
from app.features.conversations.schemas import MessageOut


async def get_conversation(db: AsyncSession, conversation_id: str) -> Conversation | None:
    """Scoped to the session's workspace automatically."""
    return await db.get(Conversation, conversation_id)


async def add_message(
    db: AsyncSession,
    conversation: Conversation,
    *,
    sender_type: SenderType,
    body: str,
    sender_id: str | None = None,
    is_internal: bool = False,
    meta: dict | None = None,
) -> Message:
    msg = Message(
        tenant_id=conversation.tenant_id,
        conversation_id=conversation.id,
        sender_type=sender_type,
        sender_id=sender_id,
        body=body,
        is_internal=is_internal,
        meta=meta or {},
    )
    db.add(msg)
    conversation.last_activity_at = utcnow()
    await db.commit()
    await db.refresh(msg)
    publish_message(msg)
    return msg


def publish_message(msg: Message) -> None:
    data = MessageOut.model_validate(msg).model_dump(mode="json")
    broker.publish(f"tenant:{msg.tenant_id}", "message", data)
    if not msg.is_internal:
        broker.publish(f"conv:{msg.conversation_id}", "message", data)


async def recent_messages(db: AsyncSession, conversation_id: str, limit: int) -> list[Message]:
    rows = await db.scalars(
        select(Message)
        .where(Message.conversation_id == conversation_id)
        .order_by(Message.created_at.desc())
        .limit(limit)
    )
    return list(reversed(rows.all()))
