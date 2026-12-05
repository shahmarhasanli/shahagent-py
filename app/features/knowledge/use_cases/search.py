"""GET /knowledge/search: hybrid keyword + semantic search over the knowledge base (the same search the AI tool uses).

Staff see every document by default. `audience=customer` shows only what the customer-facing AI
can find (customer_safe and public documents), to test answers before customers ask.
"""

from typing import Literal

from fastapi import APIRouter, Query
from pydantic import BaseModel

from app.core.deps import DB, Ctx
from app.features.knowledge import service as knowledge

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
    ctx: Ctx,
    db: DB,
    q: str,
    top_k: int = Query(5, ge=1, le=20),
    audience: Literal["staff", "customer"] = "staff",
):
    return await knowledge.search(db, q, top_k, audience=audience)
