import secrets
from datetime import datetime

from sqlalchemy import JSON, Boolean, DateTime, ForeignKey, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.tenancy import TenantOwned
from app.db import Base, new_id, utcnow


def _widget_key() -> str:
    return "wk_" + secrets.token_urlsafe(18)


class WebWidget(TenantOwned, Base):
    __tablename__ = "web_widgets"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    widget_key: Mapped[str] = mapped_column(String(64), unique=True, index=True, default=_widget_key)
    name: Mapped[str] = mapped_column(String(200))
    brand_name: Mapped[str] = mapped_column(String(200), default="")
    welcome_title: Mapped[str] = mapped_column(String(200), default="Hi there 👋")
    welcome_message: Mapped[str] = mapped_column(Text, default="How can we help you today?")
    primary_color: Mapped[str] = mapped_column(String(20), default="#4F46E5")
    allowed_origins: Mapped[list] = mapped_column(JSON, default=list)  # empty = any origin
    require_visitor_email: Mapped[bool] = mapped_column(Boolean, default=False)
    is_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class WebchatSession(TenantOwned, Base):
    __tablename__ = "webchat_sessions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    widget_id: Mapped[str] = mapped_column(ForeignKey("web_widgets.id", ondelete="CASCADE"), index=True)
    contact_id: Mapped[str] = mapped_column(ForeignKey("contacts.id", ondelete="CASCADE"))
    conversation_id: Mapped[str] = mapped_column(ForeignKey("conversations.id", ondelete="CASCADE"))
    origin: Mapped[str | None] = mapped_column(String(300), nullable=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
