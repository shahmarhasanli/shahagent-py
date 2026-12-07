"""GET /ai/conversations/{id}/runs: the AI run log (tokens, tool calls, errors) for a conversation."""

from datetime import datetime
from decimal import Decimal

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select

from app.core.deps import DB
from app.features.ai.models import AiRun
from app.features.conversations.dependencies import ConversationReaderCtx, get_conversation_or_404

router = APIRouter()


class AiRunOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    provider: str | None  # null on runs from before providers were recorded
    model: str
    status: str
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cache_write_tokens: int = 0
    billed_tokens: int = 0  # what the monthly token limit counts
    cost_usd: Decimal | None = None  # null: the model has no price
    duration_ms: int = 0
    model_calls: int = 0
    finish: str | None = None  # tools | done | refused | truncated | paused
    steps: list[dict] = []  # timed model calls, tools and approval waits
    tool_calls: list
    error: str | None
    purpose: str = "reply"  # reply | draft | subagent | knowledge_*
    acting_user_id: str | None = None  # the team member a draft was written for
    parent_run_id: str | None = None  # subagent runs: the run that called the subagent
    workflow_run_id: str | None = None  # workflow AI steps: the workflow run
    created_at: datetime


@router.get("/conversations/{conversation_id}/runs", response_model=list[AiRunOut])
async def list_runs(conversation_id: str, ctx: ConversationReaderCtx, db: DB):
    await get_conversation_or_404(db, conversation_id)
    rows = await db.scalars(
        select(AiRun).where(AiRun.conversation_id == conversation_id).order_by(AiRun.created_at.desc()).limit(50)
    )
    return rows.all()
