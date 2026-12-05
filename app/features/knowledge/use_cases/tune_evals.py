"""POST /knowledge/evals/tune: find the reranker cut-off that suits this workspace's questions.

Each evaluation question is searched once with no cut-off; the metrics are then worked out for a
range of cut-offs (a higher one keeps a prefix of the same ranked results). `score` averages hit@k
over answerable questions and `no_answer_rate` over questions the knowledge base shouldn't answer,
so a cut-off that is too low (noise for unanswerable questions) and one that is too high (real
answers dropped) both score worse. `recommended` is the best score, the stricter one on ties.
Apply it with `PATCH /knowledge/settings {"rerank_min_score": ...}`.

`warnings`: `few_cases` (under 10 answerable questions: the result is noisy) and
`no_unanswerable` (without them nothing pushes the cut-off down from "as strict as possible").
409 when no reranker is configured. Chunk size and the other ingestion settings need a re-index
per value, so they aren't tuned here.
"""

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, Field

from app.config import get_settings
from app.core.deps import DB
from app.features.knowledge import evals, service
from app.features.knowledge.dependencies import KnowledgeReaderCtx, reader_of

router = APIRouter()


class TuneRequest(BaseModel):
    audience: service.Audience = "customer"
    top_k: int | None = Field(None, ge=1, le=20)


class TuneRow(BaseModel):
    min_score: float
    answerable: int
    unanswerable: int
    hit_at_1: float
    hit_at_k: float
    mrr: float
    no_answer_rate: float | None
    score: float


class TuneOut(BaseModel):
    current: float
    recommended: float
    rows: list[TuneRow]
    warnings: list[str]


@router.post("/evals/tune", response_model=TuneOut)
async def tune_evals(ctx: KnowledgeReaderCtx, db: DB, body: TuneRequest | None = None):
    body = body or TuneRequest()
    reader = reader_of(ctx)
    cases = await evals.load_cases(db, reader)
    if not cases:
        raise HTTPException(status.HTTP_409_CONFLICT, "Add evaluation questions first")
    try:
        return await evals.tune(db, cases, body.top_k or get_settings().knowledge_top_k, body.audience, reader)
    except evals.NoReranker:
        raise HTTPException(status.HTTP_409_CONFLICT, "Tuning needs the reranker (VOYAGE_API_KEY)") from None
