"""DELETE /subagents/{id}: remove a subagent with its access rule. Its tools are offered to the main
AI on their own again."""

from fastapi import APIRouter, Response, status

from app.core.deps import DB
from app.features.subagents.dependencies import SubagentsManagerCtx, forget, get_subagent_or_404

router = APIRouter()


@router.delete("/{subagent_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_subagent(subagent_id: str, ctx: SubagentsManagerCtx, db: DB):
    sub = await get_subagent_or_404(db, subagent_id)
    await forget(db, sub.name)
    await db.delete(sub)
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
