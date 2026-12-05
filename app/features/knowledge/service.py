"""Knowledge base retrieval, used by the search slice and by the AI tools.

The rest of the pipeline lives beside it: parsing.py (files → blocks), chunking.py (blocks →
chunks), terms.py (AZ/TR/EN keyword terms), ocr.py (scanned pages via Claude), embeddings.py,
rerank.py, shaping.py (hits → passages) and ingestion.py (the document lifecycle).

One search, for 1 to KNOWLEDGE_MAX_QUERIES phrasings of the same question:

    embed all queries (one call)
      → per query: keyword (full-text, GIN) + semantic (pgvector) candidates
      → reciprocal rank fusion over every list
      → neighbour chunks loaded, DB connection released
      → rerank with Voyage (best score over the queries), drop below KNOWLEDGE_RERANK_MIN_SCORE
      → shape: ≤ 2 hits per document, merged with neighbours, within KNOWLEDGE_CONTEXT_CHARS
      → retrieval log written

Without a reranker (no key, or it failed) candidates keep their fusion order, and semantic hits
below KNOWLEDGE_MIN_SIMILARITY are dropped instead. Without embeddings, search is keyword-only.

`audience="customer"` limits results to documents customers may see (customer_safe and public).
The customer-facing AI always searches that way; staff search everything they may read and can
test as a customer. Restricted internal documents are found only by readers allowed to read them
(`readable`); with no reader, or for customers, they are never searched.

Tenant filtering is automatic (app.core.tenancy) and applies to the vector query too, because it
is an ordinary ORM select.
"""

import asyncio
import logging
import time
from dataclasses import replace
from datetime import timedelta
from typing import Literal

from sqlalchemy import ColumnElement, and_, delete, func, literal_column, or_, select, text, true, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.core import metrics, tracing
from app.core.tenancy import session_tenant, tenant_session
from app.db import utcnow
from app.features.ai import service as ai
from app.features.ai.models import ProviderPurpose
from app.features.knowledge import embeddings, rerank, shaping, terms
from app.features.knowledge.chunking import embedding_text
from app.features.knowledge.models import (
    KnowledgeChunk,
    KnowledgeDocument,
    KnowledgeRetrievalLog,
    KnowledgeSettings,
    RetrievalSource,
    Visibility,
)
from app.features.roles.models import ResourceType
from app.features.roles.service import NOBODY, Reader, grant_exists

log = logging.getLogger(__name__)

Audience = Literal["staff", "customer"]

_RRF_K = 60  # standard reciprocal-rank-fusion constant
_CANDIDATES_PER_RESULT = 4  # each list fetches top_k * this before fusing
_MAX_QUERY_CHARS = 500


def keyword_vector(title: str, heading_path: str | None, text_: str, context: str | None = None):
    """SQL expression for KnowledgeChunk.search_vector: title and heading path weighted 'A', the
    chunk's text and its contextual-retrieval context (if any) as body text."""
    head = terms.index_terms(f"{title} {heading_path or ''}")
    body = f"{context}\n{text_}" if context else text_
    return func.setweight(func.to_tsvector("simple", head), literal_column("'A'")).op("||")(
        func.to_tsvector("simple", terms.index_terms(body))
    )


async def workspace_min_score(db: AsyncSession, tenant_id: str | None) -> float:
    """The reranker cut-off for this workspace: its tuned value, else KNOWLEDGE_RERANK_MIN_SCORE."""
    settings = await db.get(KnowledgeSettings, tenant_id) if tenant_id else None
    if settings is not None and settings.rerank_min_score is not None:
        return settings.rerank_min_score
    return get_settings().knowledge_rerank_min_score


async def contextual_retrieval_on(db: AsyncSession, tenant_id: str) -> bool:
    settings = await db.get(KnowledgeSettings, tenant_id)
    return bool(settings and settings.contextual_retrieval)


class _Trace:
    """Timings and counts per stage, for the retrieval log."""

    def __init__(self) -> None:
        self.started = time.perf_counter()
        self.stages: list[dict] = []
        self.errors: list[str] = []
        self._mark = self.started

    def stage(self, name: str, **info) -> None:
        now = time.perf_counter()
        self.stages.append({"name": name, "ms": round((now - self._mark) * 1000), **info})
        self._mark = now

    @property
    def total_ms(self) -> int:
        return round((time.perf_counter() - self.started) * 1000)


def readable(reader: Reader) -> ColumnElement[bool]:
    """SQL: the reader may read the KnowledgeDocument row. Unrestricted documents are open to all
    staff; a restricted one to its uploader, knowledge managers and those granted access."""
    if reader.can_manage:
        return true()
    if reader.user_id is None:
        return KnowledgeDocument.access_restricted.is_(False)
    return or_(
        KnowledgeDocument.access_restricted.is_(False),
        # Never NULL, so `~readable(...)` is safe too: created_by is NULL for some documents.
        and_(KnowledgeDocument.created_by.is_not(None), KnowledgeDocument.created_by == reader.user_id),
        grant_exists(ResourceType.KNOWLEDGE_DOCUMENT, KnowledgeDocument.id, reader),
    )


def clean_queries(queries: str | list[str]) -> list[str]:
    """Trimmed, de-duplicated, at most KNOWLEDGE_MAX_QUERIES."""
    raw = [queries] if isinstance(queries, str) else list(queries)
    out: list[str] = []
    for q in raw:
        q = (q or "").strip()[:_MAX_QUERY_CHARS]
        if q and q.lower() not in (seen.lower() for seen in out):
            out.append(q)
    return out[: get_settings().knowledge_max_queries]


async def search(
    db: AsyncSession,
    queries: str | list[str],
    top_k: int | None = None,
    audience: Audience = "staff",
    **kwargs,
) -> list[dict]:
    """Passages for one question asked in 1-3 phrasings (see `_search`), in a trace span."""
    phrasings = [queries] if isinstance(queries, str) else queries
    attrs = {
        "knowledge.audience": audience,
        "knowledge.phrasings": len(phrasings),
        "knowledge.source": kwargs.get("source"),
    }
    if tracing.capture_content():
        attrs["knowledge.queries"] = tracing.content(phrasings)
    with tracing.span("knowledge.search", attrs) as current:
        started = time.perf_counter()
        results = await _search(db, queries, top_k, audience, **kwargs)
        metrics.search_done(time.perf_counter() - started)
        current.set_attribute("knowledge.results", len(results))
        return results


async def _search(
    db: AsyncSession,
    queries: str | list[str],
    top_k: int | None = None,
    audience: Audience = "staff",
    *,
    source: str = RetrievalSource.STAFF,
    conversation_id: str | None = None,
    min_score: float | None = None,
    reader: Reader = NOBODY,
) -> list[dict]:
    """Passages for one question asked in 1-3 phrasings. Commits `db` midway so no connection is
    held during the rerank call; don't call it with unsaved changes in the session.

    `min_score` overrides the reranker cut-off (the workspace's tuned value, else
    KNOWLEDGE_RERANK_MIN_SCORE); evaluation tuning passes 0 to see every candidate's score.

    `reader`: who is searching, for restricted documents. The default finds none of them."""
    s = get_settings()
    queries = clean_queries(queries)
    if not queries:
        return []
    top_k = top_k or s.knowledge_top_k
    trace = _Trace()
    tenant_id = session_tenant(db)

    # Embed before the first query, so no DB connection is held during the API call.
    vectors, embed_tokens, embed_model = await embeddings.embed_or_none(queries, "query")
    trace.stage("embed", queries=len(queries), ok=vectors is not None)
    if embed_model:
        await ai.record_provider_usage(
            tenant_id, purpose=ProviderPurpose.EMBEDDING, model=embed_model, tokens=embed_tokens
        )

    reranker = rerank.get_reranker()
    if min_score is None and reranker is not None:
        min_score = await workspace_min_score(db, tenant_id)
    pool, neighbours = await _candidates(
        db, queries, vectors, top_k, audience, reader, use_similarity_cut=reranker is None, trace=trace
    )
    await db.commit()  # release the connection before calling the reranker

    reranked = False
    if reranker is not None and pool:
        before = embeddings.tokens_of(reranker)
        try:
            pool = await _rerank(reranker, queries, pool, min_score)
            reranked = True
            trace.stage("rerank", model=reranker.model, kept=len(pool))
        except Exception as e:  # provider down or bad response: keep the fusion order
            log.warning("Reranking failed; using fusion order", exc_info=True)
            trace.errors.append(f"rerank skipped: {type(e).__name__}: {e}"[:500])
            trace.stage("rerank", model=reranker.model, error=True)
        await ai.record_provider_usage(
            tenant_id,
            purpose=ProviderPurpose.RERANK,
            model=reranker.model,
            tokens=embeddings.tokens_of(reranker) - before,
            requests=len(queries),
        )

    selected = shaping.select_with_document_cap(pool, top_k, s.knowledge_max_chunks_per_document)
    passages = shaping.apply_budget(
        shaping.build_passages(selected, neighbours, s.knowledge_neighbor_chunks), s.knowledge_context_chars
    )
    trace.stage("shape", hits=len(selected), passages=len(passages), chars=sum(len(p.text) for p in passages))

    results = [
        {
            "document_id": p.document_id,
            "document_title": p.document_title,
            "chunk_index": p.chunk_index,
            "text": p.text,
            "heading_path": p.heading_path,
            "page_start": p.page_start,
            "page_end": p.page_end,
            "score": round(p.score, 4),
        }
        for p in passages
    ]
    if tenant_id is not None and source != RetrievalSource.EVAL:
        await _write_log(tenant_id, source, conversation_id, queries, audience, reranked, trace, results)
    return results


async def _candidates(
    db: AsyncSession,
    queries: list[str],
    vectors: list[list[float]] | None,
    top_k: int,
    audience: Audience,
    reader: Reader,
    *,
    use_similarity_cut: bool,
    trace: _Trace,
) -> tuple[list[shaping.Candidate], dict[tuple[str, int], shaping.Candidate]]:
    s = get_settings()
    per_list = top_k * _CANDIDATES_PER_RESULT
    ready = (
        select(KnowledgeChunk, KnowledgeDocument.title)
        .join(KnowledgeDocument, KnowledgeDocument.id == KnowledgeChunk.document_id)
        .where(KnowledgeDocument.status == "ready")
    )
    if audience == "customer":
        # Restricted documents are internal, so the visibility filter already drops them; the
        # second condition keeps it that way if a restricted one ever slips through.
        ready = ready.where(
            KnowledgeDocument.visibility.in_(Visibility.CUSTOMER_FACING), KnowledgeDocument.access_restricted.is_(False)
        )
    else:
        ready = ready.where(readable(reader))

    ranked_lists: list[list] = []
    keyword_count = 0
    for query in queries:
        query_terms = terms.query_terms(query)  # may be empty ("how much is it?"): then semantic only
        if not query_terms:
            continue
        # Terms are letters and digits only, so the OR expression can't inject tsquery syntax.
        tsquery = func.to_tsquery("simple", " | ".join(query_terms))
        rank = func.ts_rank_cd(KnowledgeChunk.search_vector, tsquery)
        rows = (
            await db.execute(
                ready.add_columns(rank)
                .where(KnowledgeChunk.search_vector.op("@@")(tsquery))
                .order_by(rank.desc(), KnowledgeChunk.chunk_index)
                .limit(per_list)
            )
        ).all()
        keyword_count += len(rows)
        ranked_lists.append(rows)
    trace.stage("keyword", count=keyword_count)

    if vectors:
        # HNSW finds nearest neighbours first and the workspace filter applies after; iterative
        # scan keeps searching until enough rows of this workspace are found (pgvector >= 0.8).
        await db.execute(text("SET LOCAL hnsw.iterative_scan = relaxed_order"))
        semantic_count = 0
        for vector in vectors:
            distance = KnowledgeChunk.embedding.cosine_distance(vector)
            query = ready.add_columns(distance).where(KnowledgeChunk.embedding.is_not(None))
            if use_similarity_cut:
                query = query.where(distance <= 1 - s.knowledge_min_similarity)
            rows = (await db.execute(query.order_by(distance).limit(per_list))).all()
            rows.sort(key=lambda row: row[2])  # relaxed_order may return rows slightly out of order
            semantic_count += len(rows)
            ranked_lists.append(rows)
        trace.stage("semantic", count=semantic_count)

    fused: dict[str, dict] = {}
    for rows in ranked_lists:
        for position, (chunk, title, _) in enumerate(rows, start=1):
            hit = fused.setdefault(chunk.id, {"chunk": chunk, "title": title, "score": 0.0})
            hit["score"] += 1 / (_RRF_K + position)
    pool_size = max(top_k * _CANDIDATES_PER_RESULT, s.knowledge_rerank_candidates)
    best = sorted(fused.values(), key=lambda h: h["score"], reverse=True)[:pool_size]
    pool = [_candidate(h["chunk"], h["title"], h["score"]) for h in best]
    trace.stage("fuse", candidates=len(fused), pool=len(pool))

    # Neighbours of every candidate, loaded now so nothing touches the DB after reranking.
    neighbours: dict[tuple[str, int], shaping.Candidate] = {}
    keys = shaping.neighbor_keys(pool, s.knowledge_neighbor_chunks)
    if keys:
        rows = (
            await db.execute(
                select(KnowledgeChunk, KnowledgeDocument.title)
                .join(KnowledgeDocument, KnowledgeDocument.id == KnowledgeChunk.document_id)
                .where(tuple_(KnowledgeChunk.document_id, KnowledgeChunk.chunk_index).in_(list(keys)))
            )
        ).all()
        for chunk, title in rows:
            neighbours[(chunk.document_id, chunk.chunk_index)] = _candidate(chunk, title, 0.0)
    for candidate in pool:
        neighbours[(candidate.document_id, candidate.chunk_index)] = candidate
    trace.stage("neighbours", loaded=len(keys))
    return pool, neighbours


def _candidate(chunk: KnowledgeChunk, title: str, score: float) -> shaping.Candidate:
    return shaping.Candidate(
        chunk_id=chunk.id,
        document_id=chunk.document_id,
        document_title=title,
        chunk_index=chunk.chunk_index,
        text=chunk.text,
        heading_path=chunk.heading_path,
        page_start=chunk.page_start,
        page_end=chunk.page_end,
        score=score,
    )


async def _rerank(
    reranker: rerank.Reranker, queries: list[str], pool: list[shaping.Candidate], min_score: float
) -> list[shaping.Candidate]:
    """Score every candidate against each phrasing, keep its best score, drop the irrelevant."""
    documents = [embedding_text(c.document_title, c.heading_path, c.text) for c in pool]
    per_query = await asyncio.gather(*(reranker.rerank(q, documents) for q in queries))
    scored = [replace(c, score=max(scores[i] for scores in per_query)) for i, c in enumerate(pool)]
    return sorted((c for c in scored if c.score >= min_score), key=lambda c: c.score, reverse=True)


async def _write_log(
    tenant_id: str,
    source: str,
    conversation_id: str | None,
    queries: list[str],
    audience: str,
    reranked: bool,
    trace: _Trace,
    results: list[dict],
) -> None:
    """Best effort: a failed log write never fails the search."""
    s = get_settings()
    try:
        async with tenant_session(tenant_id) as db:
            db.add(
                KnowledgeRetrievalLog(
                    source=source,
                    conversation_id=conversation_id,
                    queries=queries,
                    audience=audience,
                    reranked=reranked,
                    stages=trace.stages,
                    results=[
                        {
                            "document_id": r["document_id"],
                            "document_title": r["document_title"],
                            "heading_path": r["heading_path"],
                            "page_start": r["page_start"],
                            "page_end": r["page_end"],
                            "score": r["score"],
                        }
                        for r in results
                    ],
                    result_count=len(results),
                    total_ms=trace.total_ms,
                    error="; ".join(trace.errors) or None,
                )
            )
            cutoff = utcnow() - timedelta(days=s.knowledge_retrieval_log_days)
            await db.execute(delete(KnowledgeRetrievalLog).where(KnowledgeRetrievalLog.created_at < cutoff))
            await db.commit()
    except Exception:
        log.warning("Could not write the knowledge retrieval log", exc_info=True)
