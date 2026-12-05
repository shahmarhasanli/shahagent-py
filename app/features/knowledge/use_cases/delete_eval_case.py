"""DELETE /knowledge/evals/{id}: remove an evaluation question (knowledge.manage)."""

from fastapi import APIRouter, HTTPException, status

from app.core.deps import DB
from app.features.knowledge.dependencies import KnowledgeManagerCtx
from app.features.knowledge.models import KnowledgeEvalCase

router = APIRouter()


@router.delete("/evals/{case_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_eval_case(case_id: str, ctx: KnowledgeManagerCtx, db: DB):
    case = await db.get(KnowledgeEvalCase, case_id)
    if case is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Evaluation question not found")
    await db.delete(case)
    await db.commit()
