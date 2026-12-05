"""GET /knowledge/evals: the workspace's evaluation questions, each with the document that should answer it."""

from fastapi import APIRouter
from sqlalchemy import select

from app.core.deps import DB, Ctx
from app.features.knowledge.models import KnowledgeDocument, KnowledgeEvalCase
from app.features.knowledge.schemas import EvalCaseOut

router = APIRouter()


@router.get("/evals", response_model=list[EvalCaseOut])
async def list_eval_cases(ctx: Ctx, db: DB):
    rows = (
        await db.execute(
            select(KnowledgeEvalCase, KnowledgeDocument.title)
            .join(KnowledgeDocument, KnowledgeDocument.id == KnowledgeEvalCase.expected_document_id)
            .order_by(KnowledgeEvalCase.created_at)
        )
    ).all()
    return [
        EvalCaseOut.model_validate(case).model_copy(update={"expected_document_title": title}) for case, title in rows
    ]
