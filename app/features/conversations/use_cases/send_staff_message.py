"""POST /conversations/{id}/messages: staff reply or internal note. Replies reach the widget over SSE."""

from fastapi import APIRouter, status
from pydantic import BaseModel, Field

from app.core.deps import DB
from app.features.conversations.dependencies import ConversationReplierCtx, get_conversation_or_404
from app.features.conversations.models import SenderType
from app.features.conversations.schemas import MessageOut
from app.features.conversations.service import add_message

router = APIRouter()


class EmployeeMessageIn(BaseModel):
    body: str = Field(min_length=1, max_length=20000)
    is_internal: bool = False


@router.post("/{conversation_id}/messages", response_model=MessageOut, status_code=status.HTTP_201_CREATED)
async def send_employee_message(conversation_id: str, body: EmployeeMessageIn, ctx: ConversationReplierCtx, db: DB):
    """Staff reply (or internal note). Delivered to the widget over SSE."""
    conv = await get_conversation_or_404(db, conversation_id)
    return await add_message(
        db, conv, sender_type=SenderType.employee, sender_id=ctx.user.id, body=body.body, is_internal=body.is_internal
    )
