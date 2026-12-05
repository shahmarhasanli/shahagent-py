from fastapi import HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import requires
from app.features.conversations.models import Conversation
from app.features.conversations.service import get_conversation

ConversationReaderCtx = requires("conversations.read")
ConversationReplierCtx = requires("conversations.reply")


async def get_conversation_or_404(db: AsyncSession, conversation_id: str) -> Conversation:
    """Load a conversation in the bound workspace, or 404. Used by slices in this and other modules."""
    conv = await get_conversation(db, conversation_id)
    if conv is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Conversation not found")
    return conv
