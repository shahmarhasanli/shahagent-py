"""Evaluation runs over a workspace's saved questions: retrieval metrics, answer grading and
reranker threshold tuning. Used by the run_evals and tune_evals slices.

A question either names the document that should answer it, or none: then the knowledge base
should have no answer, and search should come back empty (or the AI should say it doesn't know).

- Retrieval: hit@1, hit@k and MRR over answerable questions; for the others, how often search
  correctly returned nothing.
- Answers: the customer AI answers each question (knowledge tool only, nothing saved), and Claude
  grades the answer against the question's expected facts. Uses the AI token budget.
- Tuning: one search per question with no cut-off, then the metrics for each candidate reranker
  cut-off. Results are sorted by score, so a higher cut-off keeps a prefix of the same list and
  needs no new searches.
"""

import asyncio
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal

from langchain_core.messages import HumanMessage
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.core.tenancy import session_tenant
from app.features.ai import llm, pricing
from app.features.ai import service as ai
from app.features.ai.models import RunPurpose
from app.features.knowledge import rerank, service
from app.features.knowledge.models import KnowledgeDocument, KnowledgeEvalCase, RetrievalSource
from app.features.roles.service import NOBODY, Reader

log = logging.getLogger(__name__)

MAX_CASES = 200
MAX_ANSWER_CASES = 50
THRESHOLDS = (0.0, 0.05, 0.1, 0.15, 0.2, 0.25, 0.3, 0.35, 0.4, 0.5, 0.6, 0.7)
MIN_TUNING_CASES = 10

JUDGE_PROMPT = """\
You are checking a customer-support assistant's answer against what the business expects.

<question>{question}</question>
<answer>{answer}</answer>
<expected_facts>
{facts}
</expected_facts>

For each expected fact, say whether the answer states it (wording may differ; the same meaning \
counts). Set "contradicts" if the answer states something that conflicts with an expected fact. \
Set "declines" if the answer says it doesn't know, can't find the information or offers a human \
instead of answering. Keep "note" to one short sentence about what is wrong, or empty."""

JUDGE_SCHEMA = {
    "title": "grade",
    "description": "How the answer compares with the expected facts.",
    "type": "object",
    "properties": {
        "facts": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"fact": {"type": "string"}, "present": {"type": "boolean"}},
                "required": ["fact", "present"],
                "additionalProperties": False,
            },
        },
        "contradicts": {"type": "boolean"},
        "declines": {"type": "boolean"},
        "note": {"type": "string"},
    },
    "required": ["facts", "contradicts", "declines", "note"],
    "additionalProperties": False,
}


class EvalBudgetExceeded(Exception):
    pass


class NoReranker(Exception):
    pass


@dataclass
class Case:
    id: str
    question: str
    expected_document_id: str | None
    expected_document_title: str | None
    expected_facts: list[str]
    created_at: datetime


@dataclass
class Graded:
    answer: str | None = None
    facts: list[dict] = field(default_factory=list)
    passed: bool | None = None  # None: nothing to grade against
    note: str | None = None


async def load_cases(db: AsyncSession, reader: Reader, limit: int = MAX_CASES) -> list[Case]:
    """Cases the reader may see: a case about a restricted document they can't read is left out."""
    rows = (
        await db.execute(
            select(KnowledgeEvalCase, KnowledgeDocument.title)
            .outerjoin(KnowledgeDocument, KnowledgeDocument.id == KnowledgeEvalCase.expected_document_id)
            .where(or_(KnowledgeDocument.id.is_(None), service.readable(reader)))
            .order_by(KnowledgeEvalCase.created_at)
            .limit(limit)
        )
    ).all()
    return [
        Case(c.id, c.question, c.expected_document_id, title, list(c.expected_facts or []), c.created_at)
        for c, title in rows
    ]


def rank_of(case: Case, hits: list[dict]) -> int | None:
    if case.expected_document_id is None:
        return None
    return next((i for i, h in enumerate(hits, start=1) if h["document_id"] == case.expected_document_id), None)


def metrics(cases: list[Case], hits_per_case: list[list[dict]]) -> dict:
    """hit@1, hit@k, MRR over answerable questions; no_answer_rate over the unanswerable ones."""
    answerable = [(c, h) for c, h in zip(cases, hits_per_case, strict=True) if c.expected_document_id]
    unanswerable = [h for c, h in zip(cases, hits_per_case, strict=True) if not c.expected_document_id]
    ranks = [rank_of(c, h) for c, h in answerable]
    n = len(ranks)
    out = {
        "answerable": n,
        "unanswerable": len(unanswerable),
        "hit_at_1": round(sum(r == 1 for r in ranks) / n, 3) if n else 0.0,
        "hit_at_k": round(sum(r is not None for r in ranks) / n, 3) if n else 0.0,
        "mrr": round(sum(1 / r for r in ranks if r) / n, 3) if n else 0.0,
        "no_answer_rate": round(sum(not h for h in unanswerable) / len(unanswerable), 3) if unanswerable else None,
    }
    # One number to compare settings by: finding answers, and staying quiet when there is none.
    parts = [out["hit_at_k"]] if n else []
    if out["no_answer_rate"] is not None:
        parts.append(out["no_answer_rate"])
    out["score"] = round(sum(parts) / len(parts), 3) if parts else 0.0
    return out


async def search_all(
    db: AsyncSession,
    cases: list[Case],
    top_k: int,
    audience: str,
    min_score: float | None = None,
    reader: Reader = NOBODY,
) -> list[list[dict]]:
    return [
        await service.search(
            db, c.question, top_k, audience, source=RetrievalSource.EVAL, min_score=min_score, reader=reader
        )
        for c in cases
    ]


# ---------- answers ----------


async def grade_answers(db: AsyncSession, cases: list[Case]) -> list[Graded]:
    """Answer and grade each case (at most MAX_ANSWER_CASES). Commits `db` first: no connection is
    held while Claude works."""
    tenant_id = session_tenant(db)
    await db.commit()
    if await ai.budget_exceeded(tenant_id):
        raise EvalBudgetExceeded
    s = get_settings()
    gate = asyncio.Semaphore(max(1, s.knowledge_eval_concurrency))
    judge = llm.ModelRef.parse(s.knowledge_eval_judge_model or s.ai_model)
    totals = llm.TokenUsage()
    # Answers and grading may use different providers and models, so each part is weighted and
    # priced as its own; the cost is None once any part has no price.
    billed = calls = 0
    cost: Decimal | None = Decimal(0)
    started = time.perf_counter()

    async def one(case: Case) -> Graded:
        nonlocal billed, totals, cost, calls
        async with gate:
            answer, run = await ai.answer_for_eval(tenant_id, case.question)
            totals += llm.TokenUsage(run.input_tokens, run.output_tokens, run.cache_read_tokens, run.cache_write_tokens)
            billed += run.billed_tokens
            calls += run.model_calls
            unused = run.billed_tokens == 0 and run.cost_usd is None
            cost = _plus(cost, Decimal(0) if unused else run.cost_usd)
            if run.status != "completed":
                return Graded(answer=answer or None, passed=False, note=run.error or run.status)
            if not case.expected_facts and case.expected_document_id:
                return Graded(answer=answer)  # nothing to grade against
            try:
                verdict, usage = await _judge(case, answer)
            except Exception as e:
                if not (llm.is_model_error(e) or isinstance(e, ValueError)):
                    raise
                log.warning("Grading eval case %s failed", case.id, exc_info=True)
                return Graded(answer=answer, note=f"Not graded: {type(e).__name__}")
            totals += usage
            billed += llm.billed_tokens(judge.provider, usage)
            calls += 1
            cost = _plus(cost, pricing.cost_usd(judge.provider, judge.model, usage))
            if case.expected_document_id is None:  # should say it doesn't know
                passed = verdict["declines"]
            else:
                passed = all(f["present"] for f in verdict["facts"]) and not verdict["contradicts"]
            return Graded(answer=answer, facts=verdict["facts"], passed=passed, note=verdict["note"] or None)

    try:
        return list(await asyncio.gather(*(one(c) for c in cases[:MAX_ANSWER_CASES])))
    finally:
        if billed or totals.input or totals.output:
            await ai.record_usage(
                tenant_id,
                purpose=RunPurpose.KNOWLEDGE_EVAL,
                provider=judge.provider,
                model=judge.model,
                usage=totals,
                billed=billed,
                cost=cost,
                duration_ms=round((time.perf_counter() - started) * 1000),
                model_calls=calls,
                details=[{"cases": min(len(cases), MAX_ANSWER_CASES)}],
            )


def _plus(total: Decimal | None, part: Decimal | None) -> Decimal | None:
    return None if total is None or part is None else total + part


async def _judge(case: Case, answer: str) -> tuple[dict, llm.TokenUsage]:
    s = get_settings()
    facts = case.expected_facts or ["(none: the knowledge base has no answer to this question)"]
    prompt = JUDGE_PROMPT.format(
        question=case.question, answer=answer or "(no answer)", facts="\n".join(f"- {f}" for f in facts)
    )
    verdict, usage = await llm.structured(  # ValueError if the grader didn't return the JSON
        llm.ModelRef.parse(s.knowledge_eval_judge_model or s.ai_model),
        [HumanMessage(prompt)],
        JUDGE_SCHEMA,
        max_tokens=4000,
        effort=s.knowledge_eval_judge_effort,
    )
    return verdict, usage


# ---------- tuning ----------


async def tune(db: AsyncSession, cases: list[Case], top_k: int, audience: str, reader: Reader = NOBODY) -> dict:
    if rerank.get_reranker() is None:
        raise NoReranker
    current = await service.workspace_min_score(db, session_tenant(db))
    unfiltered = await search_all(db, cases, top_k, audience, min_score=0.0, reader=reader)
    rows = []
    for threshold in sorted({*THRESHOLDS, round(current, 3)}):
        kept = [[h for h in hits if h["score"] >= threshold] for hits in unfiltered]
        rows.append({"min_score": threshold, **metrics(cases, kept)})
    best = max(rows, key=lambda r: (r["score"], r["min_score"]))  # ties: the stricter cut-off
    warnings = []
    answerable = rows[0]["answerable"]
    if answerable < MIN_TUNING_CASES:
        warnings.append("few_cases")
    if rows[0]["unanswerable"] == 0:
        warnings.append("no_unanswerable")
    return {
        "current": current,
        "recommended": best["min_score"],
        "rows": rows,
        "warnings": warnings,
    }
