"""GET /knowledge/documents/{id}/access: whether a document is restricted and to which roles and
members. 404 for a document the member may not read."""

from fastapi import APIRouter, Depends

from app.core.deps import DB
from app.features.knowledge.dependencies import KnowledgeReaderCtx, get_document_or_404
from app.features.knowledge.models import KnowledgeDocument
from app.features.knowledge.schemas import DocumentAccessOut
from app.features.roles import service as roles
from app.features.roles.models import ResourceType

router = APIRouter()


@router.get("/documents/{document_id}/access", response_model=DocumentAccessOut)
async def get_document_access(ctx: KnowledgeReaderCtx, db: DB, doc: KnowledgeDocument = Depends(get_document_or_404)):
    role_ids, user_ids = await roles.grants_for(db, ResourceType.KNOWLEDGE_DOCUMENT, doc.id)
    return DocumentAccessOut(document_id=doc.id, restricted=doc.access_restricted, role_ids=role_ids, user_ids=user_ids)
