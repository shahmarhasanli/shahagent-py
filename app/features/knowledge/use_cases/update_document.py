"""PATCH /knowledge/documents/{id}: change a document's title, tags or visibility (knowledge.manage).

Visibility and tags apply at once. Making a document `internal` hides it from the customer-facing
AI straight away. A new title is applied to keyword search at once and, when embeddings are on,
the document is queued to re-embed with it (it stays searchable meanwhile).
"""

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from app.core.deps import DB
from app.features.knowledge import ingestion
from app.features.knowledge.dependencies import KnowledgeManagerCtx, get_document_or_404
from app.features.knowledge.models import KnowledgeDocument
from app.features.knowledge.schemas import KnowledgeDocumentOut, VisibilityValue

router = APIRouter()


class KnowledgeDocumentUpdate(BaseModel):
    title: str | None = Field(None, min_length=1, max_length=300)
    tags: list[str] | None = None
    visibility: VisibilityValue | None = None


@router.patch("/documents/{document_id}", response_model=KnowledgeDocumentOut)
async def update_document(
    body: KnowledgeDocumentUpdate,
    ctx: KnowledgeManagerCtx,
    db: DB,
    doc: KnowledgeDocument = Depends(get_document_or_404),
):
    return await ingestion.update_document(db, doc, title=body.title, tags=body.tags, visibility=body.visibility)
