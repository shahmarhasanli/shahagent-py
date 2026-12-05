"""PATCH /knowledge/evals/{id}: change an evaluation question, its expected document or its
expected facts (knowledge.manage). Send `expected_document_id: null` to make it a question the knowledge
base should not answer."""

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, Field

from app.core.deps import DB
from app.features.knowledge.dependencies import KnowledgeManagerCtx
from app.features.knowledge.models import KnowledgeDocument, KnowledgeEvalCase
from app.features.knowledge.schemas import EvalCaseOut

router = APIRouter()


class EvalCaseUpdate(BaseModel):
    question: str | None = Field(None, min_length=1, max_length=500)
    expected_document_id: str | None = None
    expected_facts: list[str] | None = Field(None, max_length=10)


@router.patch("/evals/{case_id}", response_model=EvalCaseOut)
async def update_eval_case(case_id: str, body: EvalCaseUpdate, ctx: KnowledgeManagerCtx, db: DB):
    case = await db.get(KnowledgeEvalCase, case_id)
    if case is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Evaluation question not found")
    if body.question is not None:
        case.question = body.question.strip()
    if "expected_document_id" in body.model_fields_set:
        if body.expected_document_id is not None and await db.get(KnowledgeDocument, body.expected_document_id) is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Document not found")
        case.expected_document_id = body.expected_document_id
    if body.expected_facts is not None:
        case.expected_facts = [f.strip()[:300] for f in body.expected_facts if f.strip()]
    await db.commit()
    doc = await db.get(KnowledgeDocument, case.expected_document_id) if case.expected_document_id else None
    return EvalCaseOut.model_validate(case).model_copy(update={"expected_document_title": doc.title if doc else None})
