"""GET /conversations/{id}: one conversation."""

from fastapi import APIRouter

from app.core.deps import DB
from app.features.conversations.dependencies import ConversationReaderCtx, get_conversation_or_404
from app.features.conversations.schemas import ConversationOut

router = APIRouter()


@router.get("/{conversation_id}", response_model=ConversationOut)
async def get_one(conversation_id: str, ctx: ConversationReaderCtx, db: DB):
    return await get_conversation_or_404(db, conversation_id)
