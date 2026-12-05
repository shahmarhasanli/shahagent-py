"""PATCH /knowledge/settings: change the workspace's knowledge base options (admins).

Turning contextual retrieval on or off changes how every chunk is embedded, so all indexed
documents with a stored file are queued for re-indexing (`queued_documents` says how many).
Writing contexts uses the workspace's monthly AI token budget.
"""

from fastapi import APIRouter
from pydantic import BaseModel

from app.core.deps import DB, AdminCtx
from app.features.knowledge import context, ingestion
from app.features.knowledge.models import KnowledgeSettings
from app.features.knowledge.schemas import KnowledgeSettingsOut

router = APIRouter()


class KnowledgeSettingsUpdate(BaseModel):
    contextual_retrieval: bool | None = None


@router.patch("/settings", response_model=KnowledgeSettingsOut)
async def update_knowledge_settings(body: KnowledgeSettingsUpdate, ctx: AdminCtx, db: DB):
    settings = await db.get(KnowledgeSettings, ctx.tenant_id)
    if settings is None:
        settings = KnowledgeSettings(tenant_id=ctx.tenant_id)
        db.add(settings)
    changed = body.contextual_retrieval is not None and body.contextual_retrieval != bool(settings.contextual_retrieval)
    if body.contextual_retrieval is not None:
        settings.contextual_retrieval = body.contextual_retrieval
    await db.commit()
    queued = await ingestion.queue_all_documents(db) if changed else 0
    return KnowledgeSettingsOut(
        contextual_retrieval=bool(settings.contextual_retrieval),
        context_model=context.context_model(),
        queued_documents=queued,
    )
