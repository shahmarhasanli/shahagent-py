"""PATCH /conversations/{id}: title, status, assignee, AI mute (staff takeover), instruction override."""

from fastapi import APIRouter
from pydantic import BaseModel

from app.core.deps import DB
from app.features.conversations.dependencies import ConversationReplierCtx, get_conversation_or_404
from app.features.conversations.models import ConversationStatus
from app.features.conversations.schemas import ConversationOut

router = APIRouter()


class ConversationUpdate(BaseModel):
    title: str | None = None
    status: ConversationStatus | None = None
    assigned_user_id: str | None = None
    is_ai_muted: bool | None = None
    ai_instruction_override: str | None = None


@router.patch("/{conversation_id}", response_model=ConversationOut)
async def update_conversation(conversation_id: str, body: ConversationUpdate, ctx: ConversationReplierCtx, db: DB):
    conv = await get_conversation_or_404(db, conversation_id)
    for key, value in body.model_dump(exclude_unset=True).items():
        setattr(conv, key, value)
    await db.commit()
    await db.refresh(conv)
    return conv
