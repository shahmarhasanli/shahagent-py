"""Knowledge document lifecycle: store the upload, index it in the background, reprocess, delete.

    upload ──► file saved (app.core.storage) + document `uploaded` + job `queued`
                                   │
              worker claims job ◄──┘  (SELECT … FOR UPDATE SKIP LOCKED, so several workers are safe)
                                   │
              read file → extract text → chunk → embed  (no DB connection held meanwhile)
                                   │
              swap chunks in one transaction → document `ready`

Failures are either permanent (unreadable or empty file: fail now, retrying can't help) or
transient (embeddings API down, storage hiccup: retry with backoff, then dead-letter). On the last
attempt an embeddings failure no longer blocks the document: it is indexed keyword-only, with a
warning in `error`. Re-indexing a ready document keeps the old chunks searchable until the new ones
are written, and if it finally fails the old version keeps serving.
"""

import asyncio
import logging
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import and_, delete, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.core.storage import get_storage, storage_key
from app.core.tenancy import SKIP_TENANT_FILTER, TenantScopeError, session_tenant, tenant_session
from app.db import SessionLocal, new_id, utcnow
from app.features.knowledge import embeddings, service
from app.features.knowledge.models import (
    DocumentStatus,
    JobStatus,
    KnowledgeChunk,
    KnowledgeDocument,
    KnowledgeIngestionJob,
)

log = logging.getLogger(__name__)

_ACTIVE_JOB_STATUSES = (JobStatus.QUEUED, JobStatus.PROCESSING, JobStatus.FAILED)
_MAX_ERROR_CHARS = 1000


class PermanentIngestionError(Exception):
    """Retrying can't help (unreadable, empty or missing file)."""


class TransientIngestionError(Exception):
    """Worth retrying (an external service failed)."""


class AlreadyQueuedError(Exception):
    pass


class NoStoredFileError(Exception):
    pass


# Callbacks run after a job is queued; worker.py adds one so the job starts without waiting to poll.
enqueue_listeners: list = []


def _notify_worker() -> None:
    for callback in enqueue_listeners:
        callback()


def _short(error: BaseException | str) -> str:
    text = str(error) or type(error).__name__
    return text[:_MAX_ERROR_CHARS]


# ---------- called by the slices (request session, workspace already bound) ----------


async def create_document(
    db: AsyncSession,
    *,
    title: str,
    data: bytes,
    filename: str,
    mime_type: str,
    tags: list[str],
    source_filename: str | None,
    created_by: str | None,
) -> KnowledgeDocument:
    """Store the file and queue it for indexing. Raises ValueError for an unsupported file type."""
    service.ensure_supported(filename, mime_type)
    doc = KnowledgeDocument(
        id=new_id(),
        title=title,
        tags=tags,
        source_filename=source_filename,
        mime_type=mime_type,
        size_bytes=len(data),
        created_by=created_by,
        status=DocumentStatus.UPLOADED,
    )
    tenant_id = session_tenant(db)
    if tenant_id is None:
        raise TenantScopeError("create_document needs a workspace-bound session")
    doc.storage_key = storage_key(tenant_id, "knowledge", doc.id, filename)
    storage = get_storage()
    await storage.save(doc.storage_key, data)
    try:
        db.add(doc)
        db.add(KnowledgeIngestionJob(document_id=doc.id))
        await db.commit()
    except Exception:
        await storage.delete(doc.storage_key)
        raise
    await db.refresh(doc)
    _notify_worker()
    return doc


async def reprocess_document(db: AsyncSession, doc: KnowledgeDocument) -> KnowledgeDocument:
    """Queue a fresh index of the stored file. A ready document stays searchable meanwhile."""
    if not doc.storage_key:
        raise NoStoredFileError
    active = await db.scalar(
        select(KnowledgeIngestionJob.id).where(
            KnowledgeIngestionJob.document_id == doc.id, KnowledgeIngestionJob.status.in_(_ACTIVE_JOB_STATUSES)
        )
    )
    if active:
        raise AlreadyQueuedError
    if doc.status == DocumentStatus.FAILED:
        doc.status = DocumentStatus.UPLOADED
    doc.error = None
    db.add(KnowledgeIngestionJob(document_id=doc.id))
    await db.commit()
    await db.refresh(doc)
    _notify_worker()
    return doc


async def delete_document(db: AsyncSession, document_id: str) -> bool:
    doc = await db.get(KnowledgeDocument, document_id)
    if doc is None:
        return False
    key = doc.storage_key
    await db.execute(delete(KnowledgeChunk).where(KnowledgeChunk.document_id == doc.id))
    await db.delete(doc)  # jobs go with it (ON DELETE CASCADE); a running job finds no document
    await db.commit()
    if key:
        await get_storage().delete(key)
    return True


# ---------- called by the worker ----------


@dataclass(frozen=True)
class ClaimedJob:
    id: str
    tenant_id: str
    document_id: str
    attempts: int


async def claim_next_job() -> ClaimedJob | None:
    """Take the oldest runnable job of any workspace, or None. A crashed worker's job (processing
    past its lease) is runnable again."""
    s = get_settings()
    now = utcnow()
    async with SessionLocal() as db:
        job = await db.scalar(
            select(KnowledgeIngestionJob)
            .where(
                or_(
                    and_(
                        KnowledgeIngestionJob.status.in_((JobStatus.QUEUED, JobStatus.FAILED)),
                        KnowledgeIngestionJob.next_attempt_at <= now,
                    ),
                    and_(
                        KnowledgeIngestionJob.status == JobStatus.PROCESSING,
                        KnowledgeIngestionJob.locked_at < now - timedelta(seconds=s.knowledge_ingestion_lease_seconds),
                    ),
                )
            )
            .order_by(KnowledgeIngestionJob.next_attempt_at)
            .limit(1)
            .with_for_update(skip_locked=True)
            # The worker serves every workspace, so it must look across them to find work. It only
            # reads the job row here; the document is then processed in a session bound to the
            # job's own workspace (tenant_session below).
            .execution_options(**{SKIP_TENANT_FILTER: True})
        )
        if job is None:
            return None
        job.status = JobStatus.PROCESSING
        job.locked_at = now
        job.attempts += 1
        claimed = ClaimedJob(job.id, job.tenant_id, job.document_id, job.attempts)
        await db.commit()
        return claimed


async def process_job(job: ClaimedJob) -> None:
    s = get_settings()
    final_attempt = job.attempts >= s.knowledge_ingestion_max_attempts
    try:
        await _index_document(job.tenant_id, job.document_id, allow_missing_embeddings=final_attempt)
    except PermanentIngestionError as e:
        await _finish(job, JobStatus.DEAD_LETTER, e, give_up=True)
    except Exception as e:  # transient or unexpected: retry until attempts run out
        if not isinstance(e, TransientIngestionError):
            log.exception("Unexpected error indexing knowledge document %s", job.document_id)
        await _finish(job, JobStatus.DEAD_LETTER if final_attempt else JobStatus.FAILED, e, give_up=final_attempt)
    else:
        await _finish(job, JobStatus.COMPLETED, None, give_up=False)


async def _finish(job: ClaimedJob, status: str, error: BaseException | None, *, give_up: bool) -> None:
    s = get_settings()
    async with tenant_session(job.tenant_id) as db:
        row = await db.get(KnowledgeIngestionJob, job.id)
        if row is None:  # document deleted meanwhile
            return
        row.status = status
        row.locked_at = None
        row.last_error = _short(error) if error else None
        if status == JobStatus.FAILED:
            delay = min(
                s.knowledge_ingestion_backoff_seconds * 2 ** (job.attempts - 1),
                s.knowledge_ingestion_backoff_max_seconds,
            )
            row.next_attempt_at = utcnow() + timedelta(seconds=delay)
        doc = await db.get(KnowledgeDocument, job.document_id)
        if doc is not None and error is not None:
            if doc.status == DocumentStatus.READY:
                # Re-index of a working document failed: keep serving the previous version.
                prefix = "Reprocessing failed; the previous version is still searchable" if give_up else "Retrying"
                doc.error = f"{prefix}: {_short(error)}"
            elif give_up:
                doc.status, doc.error = DocumentStatus.FAILED, _short(error)
            else:
                doc.status = DocumentStatus.UPLOADED
                doc.error = (
                    f"Attempt {job.attempts} of {s.knowledge_ingestion_max_attempts} failed, retrying: {_short(error)}"
                )
        await db.commit()


async def _index_document(tenant_id: str, document_id: str, *, allow_missing_embeddings: bool) -> None:
    s = get_settings()

    # 1. Short session: mark processing and read what the work needs.
    async with tenant_session(tenant_id) as db:
        doc = await db.get(KnowledgeDocument, document_id)
        if doc is None:
            return  # deleted after it was queued
        if not doc.storage_key:
            raise PermanentIngestionError("The original file is not stored; upload the document again.")
        if doc.status != DocumentStatus.READY:  # a ready document stays searchable while re-indexing
            doc.status = DocumentStatus.PROCESSING
        title, key, mime = doc.title, doc.storage_key, doc.mime_type
        await db.commit()

    # 2. No DB connection from here until the results are saved.
    try:
        data = await get_storage().read(key)
    except FileNotFoundError as e:
        raise PermanentIngestionError("The stored file is missing; upload the document again.") from e
    except OSError as e:
        raise TransientIngestionError(f"Could not read the stored file: {e}") from e

    filename = key.rsplit("/", 1)[-1]
    try:
        text = await asyncio.to_thread(service.extract_text, filename, mime, data)
    except ValueError as e:
        raise PermanentIngestionError(str(e)) from e
    if not text.strip():
        raise PermanentIngestionError("No text could be extracted from the file.")

    pieces = service.chunk_text(text, s.knowledge_chunk_chars, s.knowledge_chunk_overlap)
    if not pieces:
        raise PermanentIngestionError("The document produced no searchable text.")

    vectors, warning = None, None
    embedder = embeddings.get_embedder()
    if embedder is not None:
        inputs = [service.embedding_input(title, heading, chunk) for chunk, heading in pieces]
        try:
            vectors = await embedder.embed(inputs, "document")
        except Exception as e:
            if not allow_missing_embeddings:
                raise TransientIngestionError(f"Embeddings failed: {_short(e)}") from e
            log.warning("Indexing document %s without embeddings after repeated failures", document_id)
            warning = f"Indexed for keyword search only; embeddings failed: {_short(e)}"

    # 3. One transaction swaps the old chunks for the new ones.
    async with tenant_session(tenant_id) as db:
        doc = await db.get(KnowledgeDocument, document_id)
        if doc is None:
            return
        await db.execute(delete(KnowledgeChunk).where(KnowledgeChunk.document_id == document_id))
        for i, (chunk, heading) in enumerate(pieces):
            db.add(
                KnowledgeChunk(
                    document_id=document_id,
                    chunk_index=i,
                    text=chunk,
                    heading=heading,
                    embedding=vectors[i] if vectors else None,
                )
            )
        doc.status = DocumentStatus.READY
        doc.char_count = len(text)
        doc.indexed_at = utcnow()
        doc.error = warning
        await db.commit()
