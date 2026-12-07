"""GET /subagents/{id}: one subagent, with its warnings."""

from fastapi import APIRouter

from app.core.deps import DB
from app.features.subagents.dependencies import SubagentsReaderCtx, get_subagent_or_404, to_out
from app.features.subagents.schemas import SubagentOut

router = APIRouter()


@router.get("/{subagent_id}", response_model=SubagentOut)
async def get_subagent(subagent_id: str, ctx: SubagentsReaderCtx, db: DB):
    return await to_out(db, await get_subagent_or_404(db, subagent_id))
