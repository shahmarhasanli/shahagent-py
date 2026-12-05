"""POST /knowledge/evals/run: run every evaluation question and report how well the knowledge base
answers them, to measure the effect of a change (documents, settings, contextual retrieval).

- `mode: "retrieval"` (default): search each question the way the AI does (`audience=customer` by
  default). hit@1, hit@k and MRR over answerable questions: is the expected document first, in the
  top `top_k`, and its mean reciprocal rank. `no_answer_rate`: how often a question the knowledge
  base shouldn't answer came back empty. `score` combines the two.
- `mode: "answer"`: also has the customer AI answer each question (knowledge tool only, nothing
  saved or sent) and Claude grade the answer against the expected facts. `answer_pass_rate` and
  `fact_recall` over the graded questions. Uses the AI token budget (409 when it is spent); at
  most 50 questions.

Runs are not written to the retrieval log.
"""

from typing import Literal

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, Field

from app.config import get_settings
from app.core.deps import DB
from app.features.knowledge import evals, service
from app.features.knowledge.dependencies import KnowledgeReaderCtx, reader_of

router = APIRouter()


class EvalRunRequest(BaseModel):
    mode: Literal["retrieval", "answer"] = "retrieval"
    audience: service.Audience = "customer"
    top_k: int | None = Field(None, ge=1, le=20)


class EvalCaseResult(BaseModel):
    case_id: str
    question: str
    expected_document_id: str | None
    expected_document_title: str | None
    rank: int | None  # 1-based position of the expected document, None if it wasn't returned
    returned: list[str]  # document titles, in order
    answer: str | None = None
    facts: list[dict] = []  # [{"fact", "present"}]
    passed: bool | None = None  # None: not graded (no expected facts)
    note: str | None = None


class EvalRunOut(BaseModel):
    mode: str
    cases: int
    answerable: int
    unanswerable: int
    top_k: int
    audience: str
    hit_at_1: float
    hit_at_k: float
    mrr: float
    no_answer_rate: float | None
    score: float
    answer_pass_rate: float | None = None
    fact_recall: float | None = None
    results: list[EvalCaseResult]


@router.post("/evals/run", response_model=EvalRunOut)
async def run_evals(ctx: KnowledgeReaderCtx, db: DB, body: EvalRunRequest | None = None):
    body = body or EvalRunRequest()
    top_k = body.top_k or get_settings().knowledge_top_k
    reader = reader_of(ctx)
    cases = await evals.load_cases(db, reader, evals.MAX_ANSWER_CASES if body.mode == "answer" else evals.MAX_CASES)
    hits = await evals.search_all(db, cases, top_k, body.audience, reader=reader)
    results = [
        EvalCaseResult(
            case_id=c.id,
            question=c.question,
            expected_document_id=c.expected_document_id,
            expected_document_title=c.expected_document_title,
            rank=evals.rank_of(c, h),
            returned=[hit["document_title"] for hit in h],
        )
        for c, h in zip(cases, hits, strict=True)
    ]
    out = EvalRunOut(
        mode=body.mode,
        cases=len(cases),
        top_k=top_k,
        audience=body.audience,
        results=results,
        **evals.metrics(cases, hits),
    )
    if body.mode == "answer" and cases:
        try:
            graded = await evals.grade_answers(db, cases)
        except evals.EvalBudgetExceeded:
            raise HTTPException(status.HTTP_409_CONFLICT, "The monthly AI token limit is used up") from None
        for result, g in zip(results, graded, strict=True):
            result.answer, result.facts, result.passed, result.note = g.answer, g.facts, g.passed, g.note
        judged = [g for g in graded if g.passed is not None]
        facts = [f for g in graded for f in g.facts]
        out.answer_pass_rate = round(sum(g.passed for g in judged) / len(judged), 3) if judged else None
        out.fact_recall = round(sum(f["present"] for f in facts) / len(facts), 3) if facts else None
    return out
