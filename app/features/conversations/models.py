import enum
from datetime import datetime

from sqlalchemy import JSON, Boolean, DateTime, Enum, ForeignKey, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.tenancy import TenantOwned
from app.db import Base, new_id, utcnow
from app.features.contacts.models import ChannelType, Contact


class ConversationStatus(str, enum.Enum):
    open = "open"
    pending_human = "pending_human"
    closed = "closed"


class Conversation(TenantOwned, Base):
    __tablename__ = "conversations"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    contact_id: Mapped[str | None] = mapped_column(ForeignKey("contacts.id", ondelete="SET NULL"), index=True)
    channel: Mapped[ChannelType] = mapped_column(Enum(ChannelType), default=ChannelType.web_widget)
    title: Mapped[str | None] = mapped_column(String(300), nullable=True)
    status: Mapped[ConversationStatus] = mapped_column(Enum(ConversationStatus), default=ConversationStatus.open)
    assigned_user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    is_ai_muted: Mapped[bool] = mapped_column(Boolean, default=False)
    ai_instruction_override: Mapped[str | None] = mapped_column(Text, nullable=True)
    ai_memory: Mapped[str | None] = mapped_column(Text, nullable=True)  # facts the agent chose to remember
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)
    last_activity_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)

    contact: Mapped[Contact | None] = relationship(lazy="selectin")


class SenderType(str, enum.Enum):
    contact = "contact"  # the customer / visitor
    employee = "employee"
    ai = "ai"
    system = "system"


class Message(TenantOwned, Base):
    __tablename__ = "messages"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    conversation_id: Mapped[str] = mapped_column(ForeignKey("conversations.id", ondelete="CASCADE"), index=True)
    sender_type: Mapped[SenderType] = mapped_column(Enum(SenderType))
    sender_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    body: Mapped[str] = mapped_column(Text)
    # Internal notes are visible to staff only, never to the customer or the model.
    is_internal: Mapped[bool] = mapped_column(Boolean, default=False)
    meta: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
