"""GET /knowledge/retrieval-logs: recent knowledge searches, newest first, with stage timings and results.

Lets staff see what the AI searched for in a conversation and what it got back, so a wrong or
missing answer can be traced to missing knowledge, a weak query or a strict relevance cut-off.

Results from restricted documents the member may not read are left out of each entry.
"""

from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Query
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select

from app.core.deps import DB
from app.features.knowledge.dependencies import KnowledgeReaderCtx, reader_of
from app.features.knowledge.models import KnowledgeDocument, KnowledgeRetrievalLog
from app.features.knowledge.service import readable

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
    ctx: KnowledgeReaderCtx,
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
    entries = (await db.scalars(query)).all()
    ids = {r.get("document_id") for e in entries for r in e.results or []} - {None}
    hidden: set[str] = set()
    if ids:
        hidden = set(
            (
                await db.scalars(
                    select(KnowledgeDocument.id).where(KnowledgeDocument.id.in_(ids), ~readable(reader_of(ctx)))
                )
            ).all()
        )
    out = []
    for entry in entries:
        item = RetrievalLogOut.model_validate(entry)
        if hidden:
            kept = [r for r in item.results if r.get("document_id") not in hidden]
            if len(kept) != len(item.results):
                item = item.model_copy(update={"results": kept, "result_count": len(kept)})
        out.append(item)
    return out
