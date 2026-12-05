"""GET /knowledge/settings: the workspace's knowledge base options."""

from fastapi import APIRouter

from app.core.deps import DB, Ctx
from app.features.knowledge import context, service
from app.features.knowledge.schemas import KnowledgeSettingsOut

router = APIRouter()


@router.get("/settings", response_model=KnowledgeSettingsOut)
async def get_knowledge_settings(ctx: Ctx, db: DB):
    return KnowledgeSettingsOut(
        contextual_retrieval=await service.contextual_retrieval_on(db, ctx.tenant_id),
        context_model=context.context_model(),
    )
