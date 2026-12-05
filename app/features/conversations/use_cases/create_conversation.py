"""POST /conversations: open a conversation, optionally for an existing contact."""

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel

from app.core.deps import DB
from app.features.contacts.models import ChannelType, Contact
from app.features.conversations.dependencies import ConversationReplierCtx
from app.features.conversations.models import Conversation
from app.features.conversations.schemas import ConversationOut

router = APIRouter()


class ConversationCreate(BaseModel):
    contact_id: str | None = None
    channel: ChannelType = ChannelType.web_widget
    title: str | None = None


@router.post("", response_model=ConversationOut, status_code=status.HTTP_201_CREATED)
async def create_conversation(body: ConversationCreate, ctx: ConversationReplierCtx, db: DB):
    if body.contact_id and await db.get(Contact, body.contact_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Contact not found")
    conv = Conversation(**body.model_dump())
    db.add(conv)
    await db.commit()
    await db.refresh(conv)
    return conv
