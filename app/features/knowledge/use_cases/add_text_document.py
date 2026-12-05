"""POST /knowledge/documents/text: add pasted text to the knowledge base (admins)."""

from fastapi import APIRouter, status
from pydantic import BaseModel, Field

from app.core.deps import DB, AdminCtx
from app.features.knowledge import service as knowledge
from app.features.knowledge.schemas import KnowledgeDocumentOut

router = APIRouter()


class KnowledgeTextIn(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    content: str = Field(min_length=1)
    tags: list[str] = []


@router.post("/documents/text", response_model=KnowledgeDocumentOut, status_code=status.HTTP_201_CREATED)
async def create_text_document(body: KnowledgeTextIn, ctx: AdminCtx, db: DB):
    return await knowledge.ingest_document(
        db, title=body.title, content=body.content, tags=body.tags, created_by=ctx.user.id
    )
