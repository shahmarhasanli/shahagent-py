"""PATCH /knowledge/settings: change the workspace's knowledge base options (knowledge.manage).

- `contextual_retrieval`: turning it on or off changes how every chunk is embedded, so all indexed
  documents with a stored file are queued for re-indexing (`queued_documents` says how many).
  Writing contexts uses the workspace's monthly AI token budget.
- `rerank_min_score`: the reranker's relevance cut-off for this workspace (0-1), usually the value
  `POST /knowledge/evals/tune` recommends. `null` goes back to KNOWLEDGE_RERANK_MIN_SCORE.
"""

from fastapi import APIRouter
from pydantic import BaseModel, Field

from app.config import get_settings
from app.core.deps import DB
from app.features.knowledge import context, ingestion, rerank
from app.features.knowledge.dependencies import KnowledgeManagerCtx
from app.features.knowledge.models import KnowledgeSettings
from app.features.knowledge.schemas import KnowledgeSettingsOut

router = APIRouter()


class KnowledgeSettingsUpdate(BaseModel):
    contextual_retrieval: bool | None = None
    rerank_min_score: float | None = Field(None, ge=0, le=1)


@router.patch("/settings", response_model=KnowledgeSettingsOut)
async def update_knowledge_settings(body: KnowledgeSettingsUpdate, ctx: KnowledgeManagerCtx, db: DB):
    settings = await db.get(KnowledgeSettings, ctx.tenant_id)
    if settings is None:
        settings = KnowledgeSettings(tenant_id=ctx.tenant_id)
        db.add(settings)
    changed = body.contextual_retrieval is not None and body.contextual_retrieval != bool(settings.contextual_retrieval)
    if body.contextual_retrieval is not None:
        settings.contextual_retrieval = body.contextual_retrieval
    if "rerank_min_score" in body.model_fields_set:  # an explicit null resets it
        settings.rerank_min_score = body.rerank_min_score
    await db.commit()
    queued = await ingestion.queue_all_documents(db) if changed else 0
    return KnowledgeSettingsOut(
        contextual_retrieval=bool(settings.contextual_retrieval),
        context_model=context.context_model(),
        queued_documents=queued,
        rerank_min_score=settings.rerank_min_score,
        default_rerank_min_score=get_settings().knowledge_rerank_min_score,
        reranker_enabled=rerank.get_reranker() is not None,
    )
