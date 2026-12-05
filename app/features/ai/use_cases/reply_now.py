"""POST /ai/conversations/{id}/reply: run the agent now and return its reply (null if it chose not to)."""

from fastapi import APIRouter

from app.core.deps import DB
from app.features.ai import agent
from app.features.conversations.dependencies import ConversationReplierCtx, get_conversation_or_404
from app.features.conversations.schemas import MessageOut

router = APIRouter()


@router.post("/conversations/{conversation_id}/reply", response_model=MessageOut | None)
async def reply_now(conversation_id: str, ctx: ConversationReplierCtx, db: DB):
    """Run the agent now and return its reply (null if it decided not to reply)."""
    await get_conversation_or_404(db, conversation_id)
    await db.close()  # release the pooled connection; the agent opens its own short sessions
    return await agent.respond(ctx.tenant_id, conversation_id)
