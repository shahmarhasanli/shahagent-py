"""POST /knowledge/evals/run: search every evaluation question and report how often the expected
document comes back, to measure the effect of a change (settings, chunking, contextual retrieval).

Each question goes through the same search the AI uses (`audience=customer` by default), so the
result reflects what customers' AI would find. Metrics, over all questions:

- hit@1: the expected document is the first passage.
- hit@k: it is among the top `top_k` passages.
- MRR: mean of 1 / rank of the first passage from the expected document (0 when missing).

Runs are not written to the retrieval log. With embeddings and the reranker on, every question
costs one embedding and one rerank call.
"""

from fastapi import APIRouter
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.config import get_settings
from app.core.deps import DB, Ctx
from app.features.knowledge import service
from app.features.knowledge.models import KnowledgeDocument, KnowledgeEvalCase, RetrievalSource

router = APIRouter()

_MAX_CASES = 200


class EvalRunRequest(BaseModel):
    audience: service.Audience = "customer"
    top_k: int | None = Field(None, ge=1, le=20)


class EvalCaseResult(BaseModel):
    case_id: str
    question: str
    expected_document_id: str
    expected_document_title: str
    rank: int | None  # 1-based position of the expected document, None if it wasn't returned
    returned: list[str]  # document titles, in order


class EvalRunOut(BaseModel):
    cases: int
    top_k: int
    audience: str
    hit_at_1: float
    hit_at_k: float
    mrr: float
    results: list[EvalCaseResult]


@router.post("/evals/run", response_model=EvalRunOut)
async def run_evals(ctx: Ctx, db: DB, body: EvalRunRequest | None = None):
    body = body or EvalRunRequest()
    top_k = body.top_k or get_settings().knowledge_top_k
    cases = (
        await db.execute(
            select(
                KnowledgeEvalCase.id,
                KnowledgeEvalCase.question,
                KnowledgeEvalCase.expected_document_id,
                KnowledgeDocument.title,
            )
            .join(KnowledgeDocument, KnowledgeDocument.id == KnowledgeEvalCase.expected_document_id)
            .order_by(KnowledgeEvalCase.created_at)
            .limit(_MAX_CASES)
        )
    ).all()

    results: list[EvalCaseResult] = []
    for case_id, question, expected_id, expected_title in cases:
        hits = await service.search(db, question, top_k, body.audience, source=RetrievalSource.EVAL)
        rank = next((i for i, h in enumerate(hits, start=1) if h["document_id"] == expected_id), None)
        results.append(
            EvalCaseResult(
                case_id=case_id,
                question=question,
                expected_document_id=expected_id,
                expected_document_title=expected_title,
                rank=rank,
                returned=[h["document_title"] for h in hits],
            )
        )

    n = len(results)
    return EvalRunOut(
        cases=n,
        top_k=top_k,
        audience=body.audience,
        hit_at_1=round(sum(r.rank == 1 for r in results) / n, 3) if n else 0.0,
        hit_at_k=round(sum(r.rank is not None for r in results) / n, 3) if n else 0.0,
        mrr=round(sum(1 / r.rank for r in results if r.rank) / n, 3) if n else 0.0,
        results=results,
    )
