from datetime import datetime

from pgvector.sqlalchemy import Vector
from sqlalchemy import JSON, Boolean, DateTime, Float, ForeignKey, Index, Integer, String, Text, false, func
from sqlalchemy.dialects.postgresql import TSVECTOR
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.config import get_settings
from app.core.tenancy import TenantOwned
from app.db import Base, new_id, utcnow


class DocumentStatus:
    UPLOADED = "uploaded"  # stored, waiting for the ingestion worker
    PROCESSING = "processing"  # being parsed, chunked and embedded
    READY = "ready"  # searchable
    FAILED = "failed"  # see `error`; reprocess to try again


class Visibility:
    """Who a document's answers may reach."""

    INTERNAL = "internal"  # staff only: never shown to customers, not used by the customer AI (default)
    CUSTOMER_SAFE = "customer_safe"  # the AI may use it when answering customers
    # Kept for parity with ShahAgent-BE and a future publishing feature. Today it behaves exactly
    # like CUSTOMER_SAFE, so the staff app offers only the two choices above.
    PUBLIC = "public"

    ALL = (INTERNAL, CUSTOMER_SAFE, PUBLIC)
    CUSTOMER_FACING = (CUSTOMER_SAFE, PUBLIC)


class KnowledgeDocument(TenantOwned, Base):
    __tablename__ = "knowledge_documents"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    title: Mapped[str] = mapped_column(String(300))
    source_filename: Mapped[str | None] = mapped_column(String(300), nullable=True)
    mime_type: Mapped[str] = mapped_column(String(100), default="text/plain")
    tags: Mapped[list] = mapped_column(JSON, default=list)
    visibility: Mapped[str] = mapped_column(String(20), default=Visibility.INTERNAL, server_default=Visibility.INTERNAL)
    # Only for internal documents: readable by the uploader, knowledge managers and the roles and
    # members granted access (roles.models.AccessGrant). Never searched for customers.
    access_restricted: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    status: Mapped[str] = mapped_column(String(20), default=DocumentStatus.UPLOADED)
    # Why the last ingestion failed, or a warning when it succeeded only partly. Shown to staff.
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    # The original file in app.core.storage. Null for documents created before files were kept.
    storage_key: Mapped[str | None] = mapped_column(String(500), nullable=True)
    size_bytes: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    char_count: Mapped[int] = mapped_column(Integer, default=0)
    created_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, server_default=func.now()
    )
    indexed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Text Claude read from scanned pages of the stored file: {"sha256": ..., "pages": {"3": "..."}}.
    ocr_cache: Mapped[dict | None] = mapped_column(JSON, nullable=True, deferred=True)
    # How the current index was built. When the code's INDEX_VERSION, the embedding model or the
    # workspace's contextual retrieval setting no longer match, the worker re-indexes the document.
    index_version: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    embedding_model: Mapped[str | None] = mapped_column(String(100), nullable=True)
    context_model: Mapped[str | None] = mapped_column(String(100), nullable=True)
    # A Message Batch writing chunk contexts: {"id", "model", "keys": {custom_id: chunk key}}.
    # Set while the batch runs; the follow-up job reads its results and clears it.
    context_batch: Mapped[dict | None] = mapped_column(JSON, nullable=True, deferred=True)

    chunks: Mapped[list["KnowledgeChunk"]] = relationship(
        back_populates="document", cascade="all, delete-orphan", lazy="raise"
    )

    @property
    def can_reprocess(self) -> bool:
        return self.storage_key is not None


class JobStatus:
    QUEUED = "queued"
    PROCESSING = "processing"
    COMPLETED = "completed"
    FAILED = "failed"  # retried once `next_attempt_at` passes
    DEAD_LETTER = "dead_letter"  # gave up; the document is marked failed


class KnowledgeIngestionJob(TenantOwned, Base):
    """One request to (re)index a document, claimed by the ingestion worker (see ingestion.py)."""

    __tablename__ = "knowledge_ingestion_jobs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    document_id: Mapped[str] = mapped_column(ForeignKey("knowledge_documents.id", ondelete="CASCADE"), index=True)
    status: Mapped[str] = mapped_column(String(20), default=JobStatus.QUEUED)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    locked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)

    __table_args__ = (
        # The worker's claim query: runnable jobs, oldest first.
        Index("ix_knowledge_ingestion_jobs_runnable", "status", "next_attempt_at"),
    )


class KnowledgeChunk(TenantOwned, Base):
    __tablename__ = "knowledge_chunks"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    document_id: Mapped[str] = mapped_column(ForeignKey("knowledge_documents.id", ondelete="CASCADE"), index=True)
    chunk_index: Mapped[int] = mapped_column(Integer)
    text: Mapped[str] = mapped_column(Text)
    # Headings the chunk sits under, outermost first: "Prices › Vaccination".
    heading_path: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    # Contextual retrieval: a sentence or two situating the chunk in its document, written by Claude
    # at ingestion when the workspace turns it on. Embedded and keyword-indexed with the chunk.
    context: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Pages (PDF) or slides (PPTX) the chunk spans; null for formats without pages.
    page_start: Mapped[int | None] = mapped_column(Integer, nullable=True)
    page_end: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # SHA-256 of the embedding input and the model that embedded it, so reindexing reuses vectors
    # of unchanged chunks instead of paying for them again.
    content_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    embedding_model: Mapped[str | None] = mapped_column(String(100), nullable=True)
    # Null when no embeddings provider is configured or embedding failed; keyword search still finds it.
    embedding: Mapped[list[float] | None] = mapped_column(
        Vector(get_settings().embedding_dimensions), nullable=True, deferred=True
    )
    # Keyword vector written at ingestion from terms.index_terms: title and heading path weighted
    # 'A', the text unweighted, each word with its AZ/TR folded form and stem (see terms.py).
    search_vector: Mapped[str] = mapped_column(TSVECTOR, deferred=True)

    document: Mapped[KnowledgeDocument] = relationship(back_populates="chunks")

    __table_args__ = (
        Index("ix_knowledge_chunks_search_vector", "search_vector", postgresql_using="gin"),
        Index(
            "ix_knowledge_chunks_embedding",
            "embedding",
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
    )


class RetrievalSource:
    STAFF = "staff_search"  # the knowledge page's test search
    AI = "ai"  # the customer-facing agent's search_knowledge_base tool
    EVAL = "eval"  # evaluation runs (not logged: they would flood the log)


class KnowledgeRetrievalLog(TenantOwned, Base):
    """One knowledge search: the queries, each stage's timing and counts, and what came back.

    Shown on the staff knowledge page so staff can see why the AI did or didn't find an answer.
    Entries older than KNOWLEDGE_RETRIEVAL_LOG_DAYS are deleted as new ones are written.
    """

    __tablename__ = "knowledge_retrieval_logs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    source: Mapped[str] = mapped_column(String(20))
    conversation_id: Mapped[str | None] = mapped_column(
        ForeignKey("conversations.id", ondelete="SET NULL"), nullable=True, index=True
    )
    queries: Mapped[list] = mapped_column(JSON, default=list)
    audience: Mapped[str] = mapped_column(String(20))
    reranked: Mapped[bool] = mapped_column(Boolean, default=False)
    # [{"name": "keyword", "ms": 4, "count": 12}, ...] in the order the stages ran.
    stages: Mapped[list] = mapped_column(JSON, default=list)
    # [{"document_id", "document_title", "heading_path", "pages", "score"}, ...] as returned.
    results: Mapped[list] = mapped_column(JSON, default=list)
    result_count: Mapped[int] = mapped_column(Integer, default=0)
    total_ms: Mapped[int] = mapped_column(Integer, default=0)
    # A stage that failed and was skipped (e.g. reranker unreachable), not a failed search.
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


class KnowledgeSettings(Base):
    """Per-workspace knowledge base options. Keyed by tenant id: read with `db.get(KnowledgeSettings, tenant_id)`."""

    __tablename__ = "knowledge_settings"

    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), primary_key=True)
    # Claude writes context for every chunk before it is embedded (billed to the AI budget).
    contextual_retrieval: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    # Reranker relevance cut-off for this workspace (from a tuning run); None uses
    # KNOWLEDGE_RERANK_MIN_SCORE.
    rerank_min_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class KnowledgeEvalCase(TenantOwned, Base):
    """A question with the document that should answer it, for measuring search quality."""

    __tablename__ = "knowledge_eval_cases"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    question: Mapped[str] = mapped_column(Text)
    # None: the knowledge base should have no answer (the search should come back empty).
    expected_document_id: Mapped[str | None] = mapped_column(
        ForeignKey("knowledge_documents.id", ondelete="CASCADE"), index=True, nullable=True
    )
    # Facts a correct answer contains ("Rabies vaccine costs 40 AZN"), for answer-level checks.
    expected_facts: Mapped[list[str]] = mapped_column(JSON, default=list)
    created_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
