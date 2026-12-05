"""GET /knowledge/documents: documents in the workspace's knowledge base that the member may read
(restricted documents only for those allowed)."""

from fastapi import APIRouter
from sqlalchemy import select

from app.core.deps import DB
from app.features.knowledge.dependencies import KnowledgeReaderCtx, reader_of
from app.features.knowledge.models import KnowledgeDocument
from app.features.knowledge.schemas import KnowledgeDocumentOut
from app.features.knowledge.service import readable

router = APIRouter()


@router.get("/documents", response_model=list[KnowledgeDocumentOut])
async def list_documents(ctx: KnowledgeReaderCtx, db: DB):
    rows = await db.scalars(
        select(KnowledgeDocument).where(readable(reader_of(ctx))).order_by(KnowledgeDocument.created_at.desc())
    )
    return rows.all()
