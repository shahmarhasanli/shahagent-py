"""POST /public/widget/{key}/sessions: start a visitor chat (public, rate limited per IP).

Creates a new contact and conversation and returns a session token.
"""

from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, EmailStr, Field

from app.config import get_settings
from app.core.deps import DB
from app.core.ratelimit import client_ip, enforce
from app.features.contacts.models import ChannelType, Contact, ContactChannel
from app.features.conversations.models import Conversation
from app.features.widget.dependencies import load_widget
from app.features.widget.models import WebchatSession
from app.security import create_widget_token

router = APIRouter()


class WidgetSessionIn(BaseModel):
    name: str | None = Field(default=None, max_length=200)
    email: EmailStr | None = None


class WidgetSessionOut(BaseModel):
    session_token: str
    conversation_id: str
    expires_at: datetime


@router.post("/{widget_key}/sessions", response_model=WidgetSessionOut, status_code=status.HTTP_201_CREATED)
async def start_session(widget_key: str, body: WidgetSessionIn, request: Request, db: DB):
    """Start a visitor chat: creates a contact + conversation and returns a session token."""
    s = get_settings()
    enforce(f"widget-session:{client_ip(request)}", s.widget_sessions_per_ip_per_hour, 3600)
    origin = request.headers.get("origin")
    widget = await load_widget(db, widget_key, origin)
    if widget.require_visitor_email and not body.email:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Email is required")

    # Always a new contact: anyone can type any email, so it must not attach this visitor to an
    # existing customer's record (their details would reach the AI prompt and identity checks).
    # The email is kept but marked unverified; staff can merge contacts. Linking returning visitors
    # needs an email one-time code first, as ShahAgent-BE does with VerifyVisitorEmail.
    email = body.email.lower() if body.email else None
    contact = Contact(
        name=body.name or "Website visitor",
        email=email,
        attributes={"unverified_fields": ["email"]} if email else {},
    )
    db.add(contact)
    await db.flush()
    db.add(ContactChannel(contact_id=contact.id, type=ChannelType.web_widget, value=contact.id))

    conversation = Conversation(
        contact_id=contact.id, channel=ChannelType.web_widget, title=f"Web chat - {contact.name}"
    )
    db.add(conversation)
    await db.flush()

    ttl = timedelta(hours=s.widget_session_hours)
    expires_at = datetime.now(UTC) + ttl
    session = WebchatSession(
        widget_id=widget.id,
        contact_id=contact.id,
        conversation_id=conversation.id,
        origin=origin,
        expires_at=expires_at,
    )
    db.add(session)
    await db.commit()
    return WidgetSessionOut(
        session_token=create_widget_token(session.id, widget.tenant_id, ttl),
        conversation_id=conversation.id,
        expires_at=expires_at,
    )
