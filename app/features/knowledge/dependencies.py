"""Shared loaders for knowledge slices."""

from fastapi import HTTPException, status

from app.core.deps import DB, requires
from app.features.knowledge.models import KnowledgeDocument

# Staff who may add, edit, delete and restrict knowledge (owners and admins, plus custom roles
# that carry the permission).
KnowledgeManagerCtx = requires("knowledge.manage")


async def get_document_or_404(db: DB, document_id: str) -> KnowledgeDocument:
    doc = await db.get(KnowledgeDocument, document_id)
    if doc is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Document not found")
    return doc
