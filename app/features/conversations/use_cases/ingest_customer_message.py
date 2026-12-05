"""POST /conversations/{id}/inbound: record a customer message and let the AI reply.

Channel integrations (WhatsApp, Telegram, ...) and tests use this path.
"""

from fastapi import APIRouter, BackgroundTasks, status
from pydantic import BaseModel, Field

from app.core.deps import DB
from app.features.ai import agent
from app.features.conversations.dependencies import ConversationReplierCtx, get_conversation_or_404
from app.features.conversations.models import SenderType
from app.features.conversations.schemas import MessageOut
from app.features.conversations.service import add_message

router = APIRouter()


class InboundMessageIn(BaseModel):
    """Simulate / ingest a customer message (channels call this internally)."""

    body: str = Field(min_length=1, max_length=20000)
    auto_reply: bool = True


@router.post("/{conversation_id}/inbound", response_model=MessageOut, status_code=status.HTTP_201_CREATED)
async def ingest_customer_message(
    conversation_id: str, body: InboundMessageIn, ctx: ConversationReplierCtx, db: DB, background: BackgroundTasks
):
    """Record a customer message (for channel integrations and testing) and trigger the AI."""
    conv = await get_conversation_or_404(db, conversation_id)
    msg = await add_message(db, conv, sender_type=SenderType.contact, sender_id=conv.contact_id, body=body.body)
    if body.auto_reply:
        background.add_task(agent.respond, ctx.tenant_id, conv.id)
    return msg
