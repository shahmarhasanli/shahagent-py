"""DELETE /knowledge/documents/{id}: remove a document, its chunks and its stored file (admins)."""

from fastapi import APIRouter, HTTPException, status

from app.core.deps import DB, AdminCtx
from app.features.knowledge import ingestion

router = APIRouter()


@router.delete("/documents/{document_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_document(document_id: str, ctx: AdminCtx, db: DB):
    if not await ingestion.delete_document(db, document_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Document not found")
