"""DTOs shared by several slices or other modules. Slice-only requests live in their slice."""

from datetime import datetime

from pydantic import BaseModel, ConfigDict

from app.features.contacts.models import ChannelType
from app.features.conversations.models import ConversationStatus, SenderType


class ConversationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    contact_id: str | None
    channel: ChannelType
    title: str | None
    status: ConversationStatus
    assigned_user_id: str | None
    is_ai_muted: bool
    last_activity_at: datetime
    created_at: datetime


class MessageOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    conversation_id: str
    sender_type: SenderType
    sender_id: str | None
    body: str
    is_internal: bool
    meta: dict
    created_at: datetime
