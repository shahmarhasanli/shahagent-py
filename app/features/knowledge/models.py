from datetime import datetime

from pgvector.sqlalchemy import Vector
from sqlalchemy import JSON, Computed, DateTime, ForeignKey, Index, Integer, String, Text, func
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


class KnowledgeDocument(TenantOwned, Base):
    __tablename__ = "knowledge_documents"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    title: Mapped[str] = mapped_column(String(300))
    source_filename: Mapped[str | None] = mapped_column(String(300), nullable=True)
    mime_type: Mapped[str] = mapped_column(String(100), default="text/plain")
    tags: Mapped[list] = mapped_column(JSON, default=list)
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
    heading: Mapped[str | None] = mapped_column(String(300), nullable=True)
    # Null when no embeddings provider is configured or embedding failed; keyword search still finds it.
    embedding: Mapped[list[float] | None] = mapped_column(
        Vector(get_settings().embedding_dimensions), nullable=True, deferred=True
    )
    # Keyword vector, kept up to date by Postgres. 'simple' = no stemming, so EN, AZ and TR all work.
    # Search ORs it with the document title, so it is scanned per workspace (via the tenant_id
    # index) rather than through a GIN index. Fine at per-workspace sizes.
    search_vector: Mapped[str] = mapped_column(
        TSVECTOR,
        Computed("to_tsvector('simple', coalesce(heading, '') || ' ' || text)", persisted=True),
        deferred=True,
    )

    document: Mapped[KnowledgeDocument] = relationship(back_populates="chunks")

    __table_args__ = (
        Index(
            "ix_knowledge_chunks_embedding",
            "embedding",
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
    )
