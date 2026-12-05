"""GET /knowledge/search: hybrid keyword + semantic search over the knowledge base (the same search the AI tool uses)."""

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
    score: float


@router.get("/search", response_model=list[KnowledgeSearchHit])
async def search(ctx: Ctx, db: DB, q: str, top_k: int = Query(5, ge=1, le=20)):
    return await knowledge.search(db, q, top_k)
