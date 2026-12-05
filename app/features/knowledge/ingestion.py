"""Knowledge document lifecycle: store the upload, index it in the background, reprocess, delete.

    upload ──► file saved (app.core.storage) + document `uploaded` + job `queued`
                                   │
              worker claims job ◄──┘  (SELECT … FOR UPDATE SKIP LOCKED, so several workers are safe)
                                   │
              read file → parse blocks (+ Claude for scanned pages) → chunk → embed changed chunks
                                   │                     (no DB connection held meanwhile)
                                   │
              swap chunks in one transaction → document `ready`

Failures are either permanent (unreadable or empty file: fail now, retrying can't help) or
transient (embeddings API down, storage hiccup: retry with backoff, then dead-letter). On the last
attempt an embeddings failure no longer blocks the document: it is indexed keyword-only, with a
warning in `error`. Re-indexing a ready document keeps the old chunks searchable until the new ones
are written, and if it finally fails the old version keeps serving. Chunks whose embedding input
didn't change keep their vectors (matched by content_hash and embedding_model), so reprocessing
or editing a document only pays for what changed.
"""

import asyncio
import hashlib
import logging
from dataclasses import dataclass
from datetime import timedelta

import anthropic
from sqlalchemy import and_, delete, false, func, insert, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import undefer

from app.config import get_settings
from app.core import tracing
from app.core.storage import get_storage, storage_key
from app.core.tenancy import SKIP_TENANT_FILTER, TenantScopeError, session_tenant, tenant_session
from app.db import SessionLocal, new_id, utcnow
from app.features.ai import service as ai
from app.features.ai.models import ProviderPurpose
from app.features.knowledge import context, embeddings, ocr, parsing, service
from app.features.knowledge.chunking import chunk_blocks, embedding_text
from app.features.knowledge.models import (
    DocumentStatus,
    JobStatus,
    KnowledgeChunk,
    KnowledgeDocument,
    KnowledgeIngestionJob,
    KnowledgeSettings,
    Visibility,
)
from app.features.roles import service as roles
from app.features.roles.models import ResourceType

log = logging.getLogger(__name__)

# Raise this when a change to parsing, chunking or what goes into the index means every document
# should be indexed again: at startup the worker queues documents built with an older version.
INDEX_VERSION = 1

_ACTIVE_JOB_STATUSES = (JobStatus.QUEUED, JobStatus.PROCESSING, JobStatus.FAILED)
_MAX_ERROR_CHARS = 1000


class PermanentIngestionError(Exception):
    """Retrying can't help (unreadable, empty or missing file)."""


class TransientIngestionError(Exception):
    """Worth retrying (an external service failed)."""


class DeferredIngestion(Exception):
    """Not ready yet (a context batch is still running): run the job again after `delay` seconds,
    without counting an attempt."""

    def __init__(self, delay: int):
        super().__init__(f"waiting {delay}s")
        self.delay = delay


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
    visibility: str = Visibility.INTERNAL,
) -> KnowledgeDocument:
    """Store the file and queue it for indexing. Raises ValueError for an unsupported file type."""
    parsing.ensure_supported(filename, mime_type)
    doc = KnowledgeDocument(
        id=new_id(),
        title=title,
        tags=tags,
        visibility=visibility,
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


async def _has_active_job(db: AsyncSession, document_id: str) -> bool:
    return bool(
        await db.scalar(
            select(KnowledgeIngestionJob.id).where(
                KnowledgeIngestionJob.document_id == document_id,
                KnowledgeIngestionJob.status.in_(_ACTIVE_JOB_STATUSES),
            )
        )
    )


async def reprocess_document(db: AsyncSession, doc: KnowledgeDocument) -> KnowledgeDocument:
    """Queue a fresh index of the stored file. A ready document stays searchable meanwhile."""
    if not doc.storage_key:
        raise NoStoredFileError
    if await _has_active_job(db, doc.id):
        raise AlreadyQueuedError
    if doc.status == DocumentStatus.FAILED:
        doc.status = DocumentStatus.UPLOADED
    doc.error = None
    db.add(KnowledgeIngestionJob(document_id=doc.id))
    await db.commit()
    await db.refresh(doc)
    _notify_worker()
    return doc


async def update_document(
    db: AsyncSession,
    doc: KnowledgeDocument,
    *,
    title: str | None = None,
    tags: list[str] | None = None,
    visibility: str | None = None,
) -> KnowledgeDocument:
    """Change a document's details. Visibility and tags apply at once (search reads them from the
    document). A new title is part of every chunk's keyword vector and embedding: keyword vectors
    are rewritten now, and the document is queued for re-embedding when embeddings are on."""
    if tags is not None:
        doc.tags = tags
    if visibility is not None:
        doc.visibility = visibility
    retitled = title is not None and title != doc.title
    if retitled:
        doc.title = title
        chunks = (
            await db.execute(
                select(
                    KnowledgeChunk.id, KnowledgeChunk.heading_path, KnowledgeChunk.text, KnowledgeChunk.context
                ).where(KnowledgeChunk.document_id == doc.id)
            )
        ).all()
        for chunk_id, heading_path, text, chunk_context in chunks:
            await db.execute(
                update(KnowledgeChunk)
                .where(KnowledgeChunk.id == chunk_id)
                .values(search_vector=service.keyword_vector(title, heading_path, text, chunk_context))
            )
    queue = (
        retitled
        and doc.storage_key is not None
        and embeddings.get_embedder() is not None
        and not await _has_active_job(db, doc.id)
    )
    if queue:
        db.add(KnowledgeIngestionJob(document_id=doc.id))
    await db.commit()
    await db.refresh(doc)
    if queue:
        _notify_worker()
    return doc


async def queue_all_documents(db: AsyncSession) -> int:
    """Queue every indexed document of the session's workspace that has a stored file and no job
    yet (after a setting that changes the index, like contextual retrieval). Returns how many."""
    active = select(KnowledgeIngestionJob.document_id).where(KnowledgeIngestionJob.status.in_(_ACTIVE_JOB_STATUSES))
    ids = (
        await db.scalars(
            select(KnowledgeDocument.id).where(
                KnowledgeDocument.storage_key.is_not(None),
                KnowledgeDocument.status == DocumentStatus.READY,
                KnowledgeDocument.id.not_in(active),
            )
        )
    ).all()
    for document_id in ids:
        db.add(KnowledgeIngestionJob(document_id=document_id))
    await db.commit()
    if ids:
        _notify_worker()
    return len(ids)


async def queue_outdated_documents() -> int:
    """Queue every ready document, in every workspace, whose index was built differently from how
    it would be built now: an older INDEX_VERSION, another embedding model, or contextual
    retrieval switched on or off (or another context model) since. Run once when the worker
    starts, so changing EMBEDDING_MODEL or KNOWLEDGE_CONTEXT_MODEL re-indexes on the next deploy.
    Unchanged chunks keep their vectors, so this only pays for what actually differs."""
    s = get_settings()
    contextual = func.coalesce(KnowledgeSettings.contextual_retrieval, false())
    outdated = [
        KnowledgeDocument.index_version < INDEX_VERSION,
        and_(contextual, KnowledgeDocument.context_model.is_distinct_from(context.context_model())),
        and_(~contextual, KnowledgeDocument.context_model.is_not(None)),
    ]
    if embeddings.get_embedder() is not None:
        outdated.append(KnowledgeDocument.embedding_model.is_distinct_from(s.embedding_model))
    active = select(KnowledgeIngestionJob.document_id).where(KnowledgeIngestionJob.status.in_(_ACTIVE_JOB_STATUSES))
    async with SessionLocal() as db:
        rows = (
            await db.execute(
                select(KnowledgeDocument.id, KnowledgeDocument.tenant_id)
                .outerjoin(KnowledgeSettings, KnowledgeSettings.tenant_id == KnowledgeDocument.tenant_id)
                .where(
                    KnowledgeDocument.storage_key.is_not(None),
                    KnowledgeDocument.status == DocumentStatus.READY,
                    KnowledgeDocument.id.not_in(active),
                    or_(*outdated),
                )
                # A deploy-time sweep over every workspace: it only reads ids and tenant ids, and
                # each queued job is then processed in a session bound to its own workspace.
                .execution_options(**{SKIP_TENANT_FILTER: True})
            )
        ).all()
        if rows:
            # Core insert with each row's own tenant_id (the ORM would refuse an unbound session).
            await db.execute(
                insert(KnowledgeIngestionJob),
                [{"id": new_id(), "tenant_id": tenant_id, "document_id": doc_id} for doc_id, tenant_id in rows],
            )
        await db.commit()
    if rows:
        log.info("Queued %d knowledge document(s) built with an older index", len(rows))
        _notify_worker()
    return len(rows)


async def delete_document(db: AsyncSession, document_id: str) -> bool:
    doc = await db.get(KnowledgeDocument, document_id)
    if doc is None:
        return False
    key = doc.storage_key
    await db.execute(delete(KnowledgeChunk).where(KnowledgeChunk.document_id == doc.id))
    await roles.delete_grants(db, ResourceType.KNOWLEDGE_DOCUMENT, doc.id)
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
        with tracing.span(
            "knowledge.ingest",
            {"tenant.id": job.tenant_id, "knowledge.document_id": job.document_id, "knowledge.attempt": job.attempts},
        ):
            await _index_document(job.tenant_id, job.document_id, allow_missing_embeddings=final_attempt)
    except DeferredIngestion as e:
        await _defer(job, e.delay)
    except PermanentIngestionError as e:
        await _finish(job, JobStatus.DEAD_LETTER, e, give_up=True)
    except Exception as e:  # transient or unexpected: retry until attempts run out
        if not isinstance(e, TransientIngestionError):
            log.exception("Unexpected error indexing knowledge document %s", job.document_id)
        await _finish(job, JobStatus.DEAD_LETTER if final_attempt else JobStatus.FAILED, e, give_up=final_attempt)
    else:
        await _finish(job, JobStatus.COMPLETED, None, give_up=False)


async def _defer(job: ClaimedJob, delay: int) -> None:
    async with tenant_session(job.tenant_id) as db:
        row = await db.get(KnowledgeIngestionJob, job.id)
        if row is None:
            return
        row.status = JobStatus.QUEUED
        row.locked_at = None
        row.attempts = max(0, job.attempts - 1)
        row.next_attempt_at = utcnow() + timedelta(seconds=delay)
        await db.commit()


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


@dataclass
class _Previous:
    """What step 1 reads about the current index, for reuse in step 2."""

    title: str
    key: str
    mime: str
    ocr_cache: dict | None
    vectors: dict[tuple[str, str], list[float]]  # (content_hash, embedding_model) → vector
    contextual: bool  # the workspace has contextual retrieval on
    context_batch: dict | None  # a running context batch (context.submit_batch)
    contexts: dict[tuple[str, str], str]  # (heading_path, text) → context, written by context_model
    context_model: str | None


async def _index_document(tenant_id: str, document_id: str, *, allow_missing_embeddings: bool) -> None:
    # 1. Short session: mark processing and read what the work needs.
    previous = await _start_indexing(tenant_id, document_id)
    if previous is None:
        return  # deleted after it was queued
    s = get_settings()

    # A context batch from an earlier run: wait for it, then use its results.
    batch_contexts: dict[str, str] | None = None
    if previous.context_batch and previous.contextual:
        try:
            if not await context.batch_ended(previous.context_batch):
                raise DeferredIngestion(s.knowledge_context_batch_poll_seconds)
            batch_contexts = await context.collect_batch(tenant_id, document_id, previous.context_batch)
        except anthropic.APIError as e:
            raise TransientIngestionError(f"Could not read the context batch: {e}") from e

    # 2. No DB connection from here until the results are saved (OCR's usage record aside).
    try:
        data = await get_storage().read(previous.key)
    except FileNotFoundError as e:
        raise PermanentIngestionError("The stored file is missing; upload the document again.") from e
    except OSError as e:
        raise TransientIngestionError(f"Could not read the stored file: {e}") from e

    filename = previous.key.rsplit("/", 1)[-1]
    try:
        parsed = await asyncio.to_thread(parsing.parse_document, filename, previous.mime, data)
    except ValueError as e:
        raise PermanentIngestionError(str(e)) from e

    warnings: list[str] = []
    blocks = parsed.blocks
    if parsed.scanned_pages:
        try:
            result = await ocr.read_scanned_pages(
                tenant_id,
                document_id,
                data,
                parsed.scanned_pages,
                previous.ocr_cache,
                final_attempt=allow_missing_embeddings,
            )
        except ocr.OcrTemporarilyUnavailable as e:
            raise TransientIngestionError(str(e)) from e
        for page, text in result.pages.items():
            blocks = blocks + parsing.markdown_blocks(text, page=page)
        blocks = sorted(blocks, key=lambda b: b.page or 0)  # stable: keeps order within a page
        if result.warning:
            warnings.append(result.warning)

    chunks = chunk_blocks(blocks, s.knowledge_chunk_chars, s.knowledge_chunk_overlap)
    if not chunks:
        raise PermanentIngestionError(" ".join(["No text could be extracted from the file.", *warnings]))

    contexts: list[str | None] = [None] * len(chunks)
    contexts_complete = False
    new_batch: dict | None = None
    if previous.contextual:
        model = context.context_model()
        reuse = previous.contexts if previous.context_model == model else {}
        known = [reuse.get((c.heading_path or "", c.text)) for c in chunks]
        if batch_contexts:
            known = [
                k or batch_contexts.get(context.chunk_key(c.heading_path, c.text))
                for k, c in zip(known, chunks, strict=True)
            ]
        missing = [i for i, k in enumerate(known) if k is None]
        # A batch for a big job, unless one just ended (its gaps are filled live below).
        if (
            batch_contexts is None
            and s.knowledge_context_batch_min_chunks > 0
            and context.batches_supported(model)
            and len(missing) >= s.knowledge_context_batch_min_chunks
            and not await ai.budget_exceeded(tenant_id)
        ):
            try:
                new_batch = await context.submit_batch(previous.title, context.document_text(blocks), chunks, missing)
            except anthropic.APIError:
                log.warning("Could not start a context batch for %s; writing contexts live", document_id, exc_info=True)
    if new_batch is not None:
        contexts = known
        warnings.append(
            f"Context for {len(missing)} chunk(s) is being written in a batch; "
            "the document is searchable now and is indexed again when the batch ends."
        )
    elif previous.contextual:
        try:
            result = await context.write_contexts(
                tenant_id,
                document_id,
                previous.title,
                context.document_text(blocks),
                chunks,
                known,
                final_attempt=allow_missing_embeddings,
            )
        except context.ContextTemporarilyUnavailable as e:
            raise TransientIngestionError(str(e)) from e
        contexts, contexts_complete = result.contexts, result.complete
        if result.warning:
            warnings.append(result.warning)

    inputs = [
        embedding_text(previous.title, c.heading_path, f"{ctx}\n\n{c.text}" if ctx else c.text)
        for c, ctx in zip(chunks, contexts, strict=True)
    ]
    hashes = [hashlib.sha256(text.encode("utf-8")).hexdigest() for text in inputs]
    vectors: list[list[float] | None] = [None] * len(chunks)
    embedder = embeddings.get_embedder()
    if embedder is not None:
        for i, content_hash in enumerate(hashes):
            vectors[i] = previous.vectors.get((content_hash, s.embedding_model))
        missing = [i for i, v in enumerate(vectors) if v is None]
        if missing:
            before = embeddings.tokens_of(embedder)
            try:
                fresh = await embedder.embed([inputs[i] for i in missing], "document")
                for i, vector in zip(missing, fresh, strict=True):
                    vectors[i] = vector
            except Exception as e:
                if not allow_missing_embeddings:
                    raise TransientIngestionError(f"Embeddings failed: {_short(e)}") from e
                log.warning("Indexing document %s without embeddings after repeated failures", document_id)
                warnings.append(f"Indexed for keyword search only; embeddings failed: {_short(e)}")
            finally:
                await ai.record_provider_usage(
                    tenant_id,
                    purpose=ProviderPurpose.EMBEDDING,
                    model=s.embedding_model,
                    tokens=embeddings.tokens_of(embedder) - before,
                )

    # 3. One transaction swaps the old chunks for the new ones.
    async with tenant_session(tenant_id) as db:
        doc = await db.get(KnowledgeDocument, document_id)
        if doc is None:
            return
        await db.execute(delete(KnowledgeChunk).where(KnowledgeChunk.document_id == document_id))
        for i, chunk in enumerate(chunks):
            db.add(
                KnowledgeChunk(
                    document_id=document_id,
                    chunk_index=i,
                    text=chunk.text,
                    heading_path=chunk.heading_path,
                    page_start=chunk.page_start,
                    page_end=chunk.page_end,
                    context=contexts[i],
                    content_hash=hashes[i],
                    embedding_model=s.embedding_model if vectors[i] is not None else None,
                    embedding=vectors[i],
                    # The current title, in case it was edited while this run was working.
                    search_vector=service.keyword_vector(doc.title, chunk.heading_path, chunk.text, contexts[i]),
                )
            )
        doc.status = DocumentStatus.READY
        # What this index was built with, so outdated documents can be found and queued again.
        doc.index_version = INDEX_VERSION
        doc.embedding_model = s.embedding_model if all(v is not None for v in vectors) else None
        doc.context_model = context.context_model() if contexts_complete else None
        doc.context_batch = new_batch
        if new_batch is not None:  # the follow-up run that collects the batch's results
            db.add(
                KnowledgeIngestionJob(
                    document_id=document_id,
                    next_attempt_at=utcnow() + timedelta(seconds=s.knowledge_context_batch_poll_seconds),
                )
            )
        doc.char_count = sum(len(b.text) for b in blocks)
        doc.indexed_at = utcnow()
        doc.error = _short(" ".join(warnings)) if warnings else None
        await db.commit()


async def _start_indexing(tenant_id: str, document_id: str) -> _Previous | None:
    async with tenant_session(tenant_id) as db:
        doc = await db.get(
            KnowledgeDocument,
            document_id,
            options=[undefer(KnowledgeDocument.ocr_cache), undefer(KnowledgeDocument.context_batch)],
        )
        if doc is None:
            return None
        if not doc.storage_key:
            raise PermanentIngestionError("The original file is not stored; upload the document again.")
        if doc.status != DocumentStatus.READY:  # a ready document stays searchable while re-indexing
            doc.status = DocumentStatus.PROCESSING
        rows = (
            await db.execute(
                select(KnowledgeChunk.content_hash, KnowledgeChunk.embedding_model, KnowledgeChunk.embedding).where(
                    KnowledgeChunk.document_id == document_id,
                    KnowledgeChunk.content_hash.is_not(None),
                    KnowledgeChunk.embedding.is_not(None),
                )
            )
        ).all()
        contextual = await service.contextual_retrieval_on(db, tenant_id)
        context_rows = (
            (
                await db.execute(
                    select(KnowledgeChunk.heading_path, KnowledgeChunk.text, KnowledgeChunk.context).where(
                        KnowledgeChunk.document_id == document_id, KnowledgeChunk.context.is_not(None)
                    )
                )
            ).all()
            if contextual
            else []
        )
        previous = _Previous(
            title=doc.title,
            key=doc.storage_key,
            mime=doc.mime_type,
            ocr_cache=doc.ocr_cache,
            vectors={(h, m): list(v) for h, m, v in rows},
            contextual=contextual,
            context_batch=doc.context_batch,
            contexts={(path or "", text): ctx for path, text, ctx in context_rows},
            context_model=doc.context_model,
        )
        await db.commit()
        return previous
