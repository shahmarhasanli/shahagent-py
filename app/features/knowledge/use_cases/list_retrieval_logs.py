"""GET /knowledge/retrieval-logs: recent knowledge searches, newest first, with stage timings and results.

Lets staff see what the AI searched for in a conversation and what it got back, so a wrong or
missing answer can be traced to missing knowledge, a weak query or a strict relevance cut-off.
"""

from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Query
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select

from app.core.deps import DB, Ctx
from app.features.knowledge.models import KnowledgeRetrievalLog

router = APIRouter()


class RetrievalLogOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    source: str  # staff_search | ai
    conversation_id: str | None
    queries: list[str]
    audience: str
    reranked: bool
    stages: list[dict]
    results: list[dict]
    result_count: int
    total_ms: int
    error: str | None
    created_at: datetime


@router.get("/retrieval-logs", response_model=list[RetrievalLogOut])
async def list_retrieval_logs(
    ctx: Ctx,
    db: DB,
    source: Literal["staff_search", "ai"] | None = None,
    conversation_id: str | None = None,
    limit: int = Query(50, ge=1, le=200),
):
    query = select(KnowledgeRetrievalLog).order_by(KnowledgeRetrievalLog.created_at.desc()).limit(limit)
    if source:
        query = query.where(KnowledgeRetrievalLog.source == source)
    if conversation_id:
        query = query.where(KnowledgeRetrievalLog.conversation_id == conversation_id)
    return (await db.scalars(query)).all()
