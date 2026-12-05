"""GET /knowledge/settings: the workspace's knowledge base options."""

from fastapi import APIRouter

from app.config import get_settings
from app.core.deps import DB
from app.features.knowledge import context, rerank, service
from app.features.knowledge.dependencies import KnowledgeReaderCtx
from app.features.knowledge.models import KnowledgeSettings
from app.features.knowledge.schemas import KnowledgeSettingsOut

router = APIRouter()


@router.get("/settings", response_model=KnowledgeSettingsOut)
async def get_knowledge_settings(ctx: KnowledgeReaderCtx, db: DB):
    settings = await db.get(KnowledgeSettings, ctx.tenant_id)
    return KnowledgeSettingsOut(
        contextual_retrieval=await service.contextual_retrieval_on(db, ctx.tenant_id),
        context_model=context.context_model(),
        rerank_min_score=settings.rerank_min_score if settings else None,
        default_rerank_min_score=get_settings().knowledge_rerank_min_score,
        reranker_enabled=rerank.get_reranker() is not None,
    )
