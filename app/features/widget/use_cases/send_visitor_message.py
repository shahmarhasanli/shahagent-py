"""POST /public/widget/session/messages: a visitor sends a message; the AI replies in the background.

Rate limited per IP and per session, since every message can trigger a paid Claude call.
"""

from fastapi import APIRouter, BackgroundTasks, HTTPException, Request, status
from pydantic import BaseModel, Field

from app.config import get_settings
from app.core.deps import DB
from app.core.ratelimit import client_ip, enforce
from app.features.ai import agent
from app.features.conversations.models import SenderType
from app.features.conversations.schemas import MessageOut
from app.features.conversations.service import add_message, get_conversation
from app.features.widget.dependencies import WidgetSession

router = APIRouter()


class WidgetMessageIn(BaseModel):
    body: str = Field(min_length=1, max_length=5000)


@router.post("/session/messages", response_model=MessageOut, status_code=status.HTTP_201_CREATED)
async def visitor_send(
    body: WidgetMessageIn, request: Request, session: WidgetSession, db: DB, background: BackgroundTasks
):
    s = get_settings()
    enforce(f"widget-msg-ip:{client_ip(request)}", s.widget_messages_per_ip_per_minute, 60)
    enforce(f"widget-msg-session:{session.id}", s.widget_messages_per_session_per_minute, 60)
    conversation = await get_conversation(db, session.conversation_id)
    if conversation is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Conversation not found")
    msg = await add_message(
        db, conversation, sender_type=SenderType.contact, sender_id=session.contact_id, body=body.body
    )
    background.add_task(agent.respond, session.tenant_id, conversation.id)
    return msg
