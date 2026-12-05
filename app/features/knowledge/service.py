"""Knowledge base retrieval, used by the search slice and by the AI tools.

The rest of the pipeline lives beside it: parsing.py (files → blocks), chunking.py (blocks →
chunks), terms.py (AZ/TR/EN keyword terms), ocr.py (scanned pages via Claude), embeddings.py,
and ingestion.py (the document lifecycle and background indexing).

Search is hybrid and runs in PostgreSQL:
- keyword: full-text search over `search_vector` (GIN index). Both documents and queries go
  through terms.py, so "qiymetler" finds "qiymətlərimizdən" and a title match ranks higher.
- semantic: pgvector cosine distance over Voyage embeddings, when VOYAGE_API_KEY is set.
The two ranked lists are merged with reciprocal rank fusion. Without embeddings (no key, or the
embeddings call failed) search is keyword-only, so the knowledge base keeps working.

`audience="customer"` limits results to documents customers may see (customer_safe and public).
The customer-facing AI always searches that way; staff search everything and can test as a customer.

All functions take a workspace-bound session; tenant filtering is automatic (app.core.tenancy),
and it applies to the vector query too because it is an ordinary ORM select.
"""

from typing import Literal

from sqlalchemy import func, literal_column, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.features.knowledge import embeddings, terms
from app.features.knowledge.models import KnowledgeChunk, KnowledgeDocument, Visibility

Audience = Literal["staff", "customer"]

_RRF_K = 60  # standard reciprocal-rank-fusion constant
_CANDIDATES_PER_RESULT = 4  # each search fetches top_k * this from both lists before fusing


def keyword_vector(title: str, heading_path: str | None, text_: str):
    """SQL expression for KnowledgeChunk.search_vector: title and heading path weighted 'A'."""
    head = terms.index_terms(f"{title} {heading_path or ''}")
    return func.setweight(func.to_tsvector("simple", head), literal_column("'A'")).op("||")(
        func.to_tsvector("simple", terms.index_terms(text_))
    )


async def search(db: AsyncSession, query: str, top_k: int | None = None, audience: Audience = "staff") -> list[dict]:
    s = get_settings()
    top_k = top_k or s.knowledge_top_k
    query = query.strip()
    if not query:
        return []
    query_terms = terms.query_terms(query)  # may be empty ("how much is it?"): then semantic only
    candidates = top_k * _CANDIDATES_PER_RESULT

    # Embed before the first query, so no DB connection is held during the API call.
    vectors = await embeddings.embed_or_none([query], "query")
    if not query_terms and not vectors:
        return []

    ready = (
        select(KnowledgeChunk, KnowledgeDocument.title)
        .join(KnowledgeDocument, KnowledgeDocument.id == KnowledgeChunk.document_id)
        .where(KnowledgeDocument.status == "ready")
    )
    if audience == "customer":
        ready = ready.where(KnowledgeDocument.visibility.in_(Visibility.CUSTOMER_FACING))

    # Keyword: any query term. Terms are letters and digits only, so the OR expression can't
    # inject tsquery syntax.
    keyword_rows = []
    if query_terms:
        tsquery = func.to_tsquery("simple", " | ".join(query_terms))
        rank = func.ts_rank_cd(KnowledgeChunk.search_vector, tsquery)
        keyword_rows = (
            await db.execute(
                ready.add_columns(rank)
                .where(KnowledgeChunk.search_vector.op("@@")(tsquery))
                .order_by(rank.desc(), KnowledgeChunk.chunk_index)
                .limit(candidates)
            )
        ).all()

    semantic_rows = []
    if vectors:
        # HNSW finds nearest neighbours first and the workspace filter applies after; iterative
        # scan keeps searching until enough rows of this workspace are found (pgvector >= 0.8).
        await db.execute(text("SET LOCAL hnsw.iterative_scan = relaxed_order"))
        distance = KnowledgeChunk.embedding.cosine_distance(vectors[0])
        semantic_rows = (
            await db.execute(
                ready.add_columns(distance)
                .where(KnowledgeChunk.embedding.is_not(None), distance <= 1 - s.knowledge_min_similarity)
                .order_by(distance)
                .limit(candidates)
            )
        ).all()
        # relaxed_order may return rows slightly out of order.
        semantic_rows.sort(key=lambda row: row[2])

    fused: dict[str, dict] = {}
    for rows in (keyword_rows, semantic_rows):
        for position, (chunk, title, _) in enumerate(rows, start=1):
            hit = fused.setdefault(chunk.id, {"chunk": chunk, "title": title, "score": 0.0})
            hit["score"] += 1 / (_RRF_K + position)

    ranked = sorted(fused.values(), key=lambda h: h["score"], reverse=True)[:top_k]
    return [
        {
            "document_id": h["chunk"].document_id,
            "document_title": h["title"],
            "chunk_index": h["chunk"].chunk_index,
            "text": h["chunk"].text,
            "heading_path": h["chunk"].heading_path,
            "page_start": h["chunk"].page_start,
            "page_end": h["chunk"].page_end,
            "score": round(h["score"], 4),
        }
        for h in ranked
    ]
