"""GET /knowledge/search: the same search the AI tool runs, returning the passages it would read.

Hybrid keyword + semantic search, reranked when a reranker is configured, then shaped: at most two
hits per document, each merged with its neighbouring chunks, within a character budget. Repeat `q`
(up to 3 times) to search several phrasings of one question at once, as the AI does.

Staff see every document by default. `audience=customer` shows only what the customer-facing AI
can find (customer_safe and public documents), to test answers before customers ask.
"""

from typing import Literal

from fastapi import APIRouter, HTTPException, Query, status
from pydantic import BaseModel

from app.config import get_settings
from app.core.deps import DB
from app.features.knowledge import service as knowledge
from app.features.knowledge.dependencies import KnowledgeReaderCtx, reader_of

router = APIRouter()


class KnowledgeSearchHit(BaseModel):
    document_id: str
    document_title: str
    chunk_index: int
    text: str
    heading_path: str | None = None
    page_start: int | None = None
    page_end: int | None = None
    score: float


@router.get("/search", response_model=list[KnowledgeSearchHit])
async def search(
    ctx: KnowledgeReaderCtx,
    db: DB,
    q: list[str] = Query(..., description="The question; repeat for other phrasings (max 3)"),
    top_k: int = Query(5, ge=1, le=20),
    audience: Literal["staff", "customer"] = "staff",
):
    if len(q) > get_settings().knowledge_max_queries:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Too many phrasings (max 3)")
    return await knowledge.search(db, q, top_k, audience=audience, reader=reader_of(ctx))
