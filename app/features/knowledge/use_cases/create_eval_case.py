"""POST /knowledge/evals: add an evaluation question and the document that should answer it (admins)."""

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, Field

from app.core.deps import DB, AdminCtx
from app.features.knowledge.models import KnowledgeDocument, KnowledgeEvalCase
from app.features.knowledge.schemas import EvalCaseOut

router = APIRouter()


class EvalCaseCreate(BaseModel):
    question: str = Field(min_length=1, max_length=500)
    expected_document_id: str


@router.post("/evals", response_model=EvalCaseOut, status_code=status.HTTP_201_CREATED)
async def create_eval_case(body: EvalCaseCreate, ctx: AdminCtx, db: DB):
    doc = await db.get(KnowledgeDocument, body.expected_document_id)
    if doc is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Document not found")
    case = KnowledgeEvalCase(question=body.question.strip(), expected_document_id=doc.id, created_by=ctx.user.id)
    db.add(case)
    await db.commit()
    return EvalCaseOut.model_validate(case).model_copy(update={"expected_document_title": doc.title})
