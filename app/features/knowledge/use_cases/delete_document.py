"""DELETE /knowledge/documents/{id}: remove a document, its chunks and its stored file (knowledge.manage)."""

from fastapi import APIRouter, HTTPException, status

from app.core.deps import DB
from app.features.knowledge import ingestion
from app.features.knowledge.dependencies import KnowledgeManagerCtx

router = APIRouter()


@router.delete("/documents/{document_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_document(document_id: str, ctx: KnowledgeManagerCtx, db: DB):
    if not await ingestion.delete_document(db, document_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Document not found")
