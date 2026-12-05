"""GET /knowledge/documents: documents in the workspace's knowledge base."""

from fastapi import APIRouter
from sqlalchemy import select

from app.core.deps import DB, Ctx
from app.features.knowledge.models import KnowledgeDocument
from app.features.knowledge.schemas import KnowledgeDocumentOut

router = APIRouter()


@router.get("/documents", response_model=list[KnowledgeDocumentOut])
async def list_documents(ctx: Ctx, db: DB):
    rows = await db.scalars(select(KnowledgeDocument).order_by(KnowledgeDocument.created_at.desc()))
    return rows.all()
