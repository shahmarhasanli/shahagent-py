"""Shared loaders for knowledge slices."""

from fastapi import HTTPException, status
from sqlalchemy import select

from app.core.deps import DB, Ctx, requires
from app.features.knowledge.models import KnowledgeDocument
from app.features.knowledge.service import readable
from app.features.roles.service import Reader

MANAGE = "knowledge.manage"

# Staff who may add, edit, delete and restrict knowledge (owners and admins, plus custom roles
# that carry the permission).
KnowledgeManagerCtx = requires(MANAGE)
KnowledgeReaderCtx = requires("knowledge.read")


def reader_of(ctx: Ctx) -> Reader:
    """The staff member as a reader of restricted documents."""
    return Reader.from_ctx(ctx, MANAGE)


async def get_document_or_404(db: DB, ctx: Ctx, document_id: str) -> KnowledgeDocument:
    """The document, or 404 when it doesn't exist or the member may not read it (a restricted
    document's existence isn't revealed)."""
    doc = await db.scalar(
        select(KnowledgeDocument).where(KnowledgeDocument.id == document_id, readable(reader_of(ctx)))
    )
    if doc is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Document not found")
    return doc
