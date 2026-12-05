"""Knowledge base ingestion and retrieval.

Retrieval uses BM25 over stored chunks, computed per tenant at query time. That needs no
embedding service and is fine for small/medium knowledge bases (thousands of chunks).
For larger ones, add an embeddings provider + a vector store (pgvector / Qdrant, like the
.NET app) and implement `search` against it; callers don't change.

All functions take a workspace-bound session; tenant filtering is automatic (app.core.tenancy).
"""

import io
import math
import re
from collections import Counter

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.features.knowledge.models import KnowledgeChunk, KnowledgeDocument

_TOKEN_RE = re.compile(r"\w+", re.UNICODE)
_HEADING_RE = re.compile(r"^\s{0,3}#{1,6}\s+(.+)$")


def tokenize(text: str) -> list[str]:
    return [t for t in _TOKEN_RE.findall(text.lower()) if len(t) > 1]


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
    doc = KnowledgeDocument(
        title=title,
        tags=tags,
        source_filename=source_filename,
        mime_type=mime_type,
        char_count=len(content),
        created_by=created_by,
    )
    db.add(doc)
    await db.flush()
    pieces = chunk_text(content, s.knowledge_chunk_chars, s.knowledge_chunk_overlap)
    if not pieces:
        doc.status = "failed"
    for i, (text, heading) in enumerate(pieces):
        db.add(KnowledgeChunk(document_id=doc.id, chunk_index=i, text=text, heading=heading))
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
    top_k = top_k or get_settings().knowledge_top_k
    q_terms = tokenize(query)
    if not q_terms:
        return []
    rows = (
        await db.execute(
            select(KnowledgeChunk, KnowledgeDocument.title)
            .join(KnowledgeDocument, KnowledgeDocument.id == KnowledgeChunk.document_id)
            .where(KnowledgeDocument.status == "ready")
        )
    ).all()
    if not rows:
        return []

    k1, b = 1.5, 0.75
    docs_tokens = [tokenize(f"{title} {chunk.heading or ''} {chunk.text}") for chunk, title in rows]
    n = len(docs_tokens)
    avgdl = sum(len(t) for t in docs_tokens) / n or 1.0
    df: Counter[str] = Counter()
    for toks in docs_tokens:
        df.update(set(toks))

    scored = []
    for (chunk, title), toks in zip(rows, docs_tokens, strict=True):
        tf = Counter(toks)
        dl = len(toks) or 1
        score = 0.0
        for term in set(q_terms):
            if term not in tf:
                continue
            idf = math.log(1 + (n - df[term] + 0.5) / (df[term] + 0.5))
            score += idf * (tf[term] * (k1 + 1)) / (tf[term] + k1 * (1 - b + b * dl / avgdl))
        if score > 0:
            scored.append((score, chunk, title))

    scored.sort(key=lambda x: x[0], reverse=True)
    return [
        {
            "document_id": c.document_id,
            "document_title": title,
            "chunk_index": c.chunk_index,
            "text": c.text,
            "score": round(score, 4),
        }
        for score, c, title in scored[:top_k]
    ]
