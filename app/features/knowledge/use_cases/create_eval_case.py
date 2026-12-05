"""POST /knowledge/evals: add an evaluation question (knowledge.manage).

`expected_document_id` names the document that should answer it; leave it out for a question the
knowledge base should not answer (search should come back empty, the AI should say it doesn't
know). `expected_facts` are what a correct answer states, for answer-level checks.

To turn a real search into a question, pass `retrieval_log_id` (from GET /knowledge/retrieval-logs)
instead of `question`: its first phrasing becomes the question.
"""

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, Field, model_validator

from app.core.deps import DB
from app.features.knowledge.dependencies import KnowledgeManagerCtx
from app.features.knowledge.models import KnowledgeDocument, KnowledgeEvalCase, KnowledgeRetrievalLog
from app.features.knowledge.schemas import EvalCaseOut

router = APIRouter()


class EvalCaseCreate(BaseModel):
    question: str | None = Field(None, min_length=1, max_length=500)
    retrieval_log_id: str | None = None
    expected_document_id: str | None = None
    expected_facts: list[str] = Field(default_factory=list, max_length=10)

    @model_validator(mode="after")
    def _question_or_log(self):
        if not (self.question and self.question.strip()) and not self.retrieval_log_id:
            raise ValueError("Give a question or a retrieval_log_id")
        return self


@router.post("/evals", response_model=EvalCaseOut, status_code=status.HTTP_201_CREATED)
async def create_eval_case(body: EvalCaseCreate, ctx: KnowledgeManagerCtx, db: DB):
    question = (body.question or "").strip()
    if not question:
        entry = await db.get(KnowledgeRetrievalLog, body.retrieval_log_id)
        if entry is None or not entry.queries:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Search not found")
        question = entry.queries[0]
    title = None
    if body.expected_document_id is not None:
        doc = await db.get(KnowledgeDocument, body.expected_document_id)
        if doc is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Document not found")
        title = doc.title
    case = KnowledgeEvalCase(
        question=question,
        expected_document_id=body.expected_document_id,
        expected_facts=[f.strip()[:300] for f in body.expected_facts if f.strip()],
        created_by=ctx.user.id,
    )
    db.add(case)
    await db.commit()
    return EvalCaseOut.model_validate(case).model_copy(update={"expected_document_title": title})
