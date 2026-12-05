"""Knowledge base ingestion and retrieval.

Search is hybrid and runs in PostgreSQL:
- keyword: Postgres full-text search (`simple` config, so EN, AZ and TR all work without stemming)
- semantic: pgvector cosine distance over Voyage embeddings, when VOYAGE_API_KEY is set
The two ranked lists are merged with reciprocal rank fusion. Without embeddings (no key, or the
embeddings call failed) search is keyword-only, so the knowledge base keeps working.

All functions take a workspace-bound session; tenant filtering is automatic (app.core.tenancy),
and it applies to the vector query too because it is an ordinary ORM select.
"""

import io
import re

from sqlalchemy import delete, func, literal_column, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.features.knowledge import embeddings
from app.features.knowledge.models import KnowledgeChunk, KnowledgeDocument

_TOKEN_RE = re.compile(r"\w+", re.UNICODE)
_HEADING_RE = re.compile(r"^\s{0,3}#{1,6}\s+(.+)$")
_RRF_K = 60  # standard reciprocal-rank-fusion constant
_CANDIDATES_PER_RESULT = 4  # each search fetches top_k * this from both lists before fusing


# Postgres' 'simple' config keeps every word and ts_rank has no IDF, so without this a question
# like "what are your hours?" would match every chunk containing "are" or "your".
_STOP_WORDS = frozenset(
    # English
    "a an and are as at be but by can do does for from have how i if in is it its me my no not of on or"
    " our so than that the their them then there these they this to us was we were what when where which"
    " who why will with you your much many any some about please"
    # Azerbaijani
    " və ilə bu o bir da də ki üçün nə necə niyə hansı mən sən siz biz onlar var yox mi mı mu mü"
    # Turkish
    " ve ile bu şu bir de da ki için ne nasıl neden hangi ben sen siz biz onlar var yok mi mı mu mü".split()
)


def tokenize(text: str) -> list[str]:
    return [t for t in _TOKEN_RE.findall(text.lower()) if len(t) > 1 and t not in _STOP_WORDS]


def extract_text(filename: str, mime_type: str, data: bytes) -> str:
    name = filename.lower()
    if mime_type == "application/pdf" or name.endswith(".pdf"):
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(data))
        return "\n\n".join((page.extract_text() or "") for page in reader.pages)
    if name.endswith((".txt", ".md", ".markdown", ".csv", ".json")) or mime_type.startswith("text/"):
        return data.decode("utf-8", errors="replace")
    raise ValueError(f"Unsupported file type: {filename} ({mime_type}). Use PDF, TXT, MD, CSV or JSON.")


def chunk_text(text: str, size: int, overlap: int) -> list[tuple[str, str | None]]:
    """Split on paragraphs, packing them into ~`size` char chunks. Returns (text, heading)."""
    text = text.replace("\r\n", "\n").strip()
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    chunks: list[tuple[str, str | None]] = []
    buf = ""
    heading: str | None = None
    buf_heading: str | None = None

    def flush() -> None:
        nonlocal buf
        if buf.strip():
            chunks.append((buf.strip(), buf_heading))
        buf = buf[-overlap:] if overlap and len(buf) > overlap else ""

    for para in paragraphs:
        m = _HEADING_RE.match(para.splitlines()[0])
        if m:
            heading = m.group(1).strip()[:300]
        # Hard-split paragraphs longer than the chunk size.
        pieces = [para[i : i + size] for i in range(0, len(para), size)] or [para]
        for piece in pieces:
            if len(buf) + len(piece) + 2 > size and buf:
                flush()
            if not buf.strip():
                buf_heading = heading
            buf = f"{buf}\n\n{piece}" if buf else piece
    if buf.strip():
        chunks.append((buf.strip(), buf_heading))
    return chunks


def _embedding_input(title: str, heading: str | None, chunk: str) -> str:
    # The title and heading give a short chunk the context it needs to match questions about it.
    return "\n".join(part for part in (title, heading, chunk) if part)


async def ingest_document(
    db: AsyncSession,
    *,
    title: str,
    content: str,
    tags: list[str],
    source_filename: str | None = None,
    mime_type: str = "text/plain",
    created_by: str | None = None,
) -> KnowledgeDocument:
    s = get_settings()
    pieces = chunk_text(content, s.knowledge_chunk_chars, s.knowledge_chunk_overlap)

    # End the request's read transaction so no connection is held while the embeddings API runs.
    await db.commit()
    vectors = await embeddings.embed_or_none(
        [_embedding_input(title, heading, chunk) for chunk, heading in pieces], "document"
    )

    doc = KnowledgeDocument(
        title=title,
        tags=tags,
        source_filename=source_filename,
        mime_type=mime_type,
        char_count=len(content),
        created_by=created_by,
        status="ready" if pieces else "failed",
    )
    db.add(doc)
    await db.flush()
    for i, (chunk, heading) in enumerate(pieces):
        db.add(
            KnowledgeChunk(
                document_id=doc.id,
                chunk_index=i,
                text=chunk,
                heading=heading,
                embedding=vectors[i] if vectors else None,
            )
        )
    await db.commit()
    await db.refresh(doc)
    return doc


async def delete_document(db: AsyncSession, document_id: str) -> bool:
    doc = await db.get(KnowledgeDocument, document_id)
    if doc is None:
        return False
    await db.execute(delete(KnowledgeChunk).where(KnowledgeChunk.document_id == doc.id))
    await db.delete(doc)
    await db.commit()
    return True


async def search(db: AsyncSession, query: str, top_k: int | None = None) -> list[dict]:
    s = get_settings()
    top_k = top_k or s.knowledge_top_k
    query = query.strip()
    if not query:
        return []
    terms = sorted(set(tokenize(query)))  # may be empty ("how much is it?"): then semantic only
    candidates = top_k * _CANDIDATES_PER_RESULT

    # Embed before the first query, so no DB connection is held during the API call.
    vectors = await embeddings.embed_or_none([query], "query")
    if not terms and not vectors:
        return []

    ready = (
        select(KnowledgeChunk, KnowledgeDocument.title)
        .join(KnowledgeDocument, KnowledgeDocument.id == KnowledgeChunk.document_id)
        .where(KnowledgeDocument.status == "ready")
    )

    # Keyword: any query word, in the chunk or its document's title. Tokens are \w+ only, so the
    # OR expression can't inject tsquery syntax.
    keyword_rows = []
    if terms:
        tsquery = func.to_tsquery("simple", " | ".join(terms))
        title_vector = func.setweight(func.to_tsvector("simple", KnowledgeDocument.title), literal_column("'A'"))
        rank = func.ts_rank_cd(KnowledgeChunk.search_vector.op("||")(title_vector), tsquery)
        keyword_rows = (
            await db.execute(
                ready.add_columns(rank)
                .where(or_(KnowledgeChunk.search_vector.op("@@")(tsquery), title_vector.op("@@")(tsquery)))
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
            "score": round(h["score"], 4),
        }
        for h in ranked
    ]
