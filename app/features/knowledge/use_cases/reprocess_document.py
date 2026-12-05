"""POST /knowledge/documents/{id}/reprocess: index the stored file again (knowledge.manage).

Use it after a failure, or to pick up indexing improvements. A ready document stays searchable
on its current version until the new one is written. 409 if a run is already queued or running,
or if the document predates stored files (upload it again).
"""

from fastapi import APIRouter, Depends, HTTPException, status

from app.core.deps import DB
from app.features.knowledge import ingestion
from app.features.knowledge.dependencies import KnowledgeManagerCtx, get_document_or_404
from app.features.knowledge.models import KnowledgeDocument
from app.features.knowledge.schemas import KnowledgeDocumentOut

router = APIRouter()


@router.post(
    "/documents/{document_id}/reprocess", response_model=KnowledgeDocumentOut, status_code=status.HTTP_202_ACCEPTED
)
async def reprocess_document(ctx: KnowledgeManagerCtx, db: DB, doc: KnowledgeDocument = Depends(get_document_or_404)):
    try:
        return await ingestion.reprocess_document(db, doc)
    except ingestion.AlreadyQueuedError:
        raise HTTPException(status.HTTP_409_CONFLICT, "This document is already being processed") from None
    except ingestion.NoStoredFileError:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "The original file of this document isn't stored; upload it again"
        ) from None
