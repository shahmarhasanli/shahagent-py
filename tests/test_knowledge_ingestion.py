"""Background ingestion of knowledge documents: queue, retries, reprocess, stored files."""

from datetime import timedelta

import pytest
from sqlalchemy import update

from app.config import get_settings
from app.core.storage import get_storage
from app.core.tenancy import tenant_session
from app.db import utcnow
from app.features.knowledge import ingestion
from app.features.knowledge.models import KnowledgeDocument, KnowledgeIngestionJob
from tests.test_hardening import _second_workspace


@pytest.fixture
def no_backoff(monkeypatch):
    """Retries come due at once, so one drain() runs every attempt."""
    monkeypatch.setattr(get_settings(), "knowledge_ingestion_backoff_seconds", 0)


async def _upload(client, headers, name="prices.txt", data=b"Rabies vaccination costs 40 AZN.", mime="text/plain"):
    return await client.post(
        "/api/knowledge/documents/upload", headers=headers, files={"file": (name, data, mime)}, data={"tags": "[]"}
    )


async def _doc(client, headers, doc_id) -> dict:
    docs = (await client.get("/api/knowledge/documents", headers=headers)).json()
    return next(d for d in docs if d["id"] == doc_id)


async def _search(client, headers, q):
    return (await client.get("/api/knowledge/search", params={"q": q}, headers=headers)).json()


async def test_upload_is_accepted_now_and_searchable_after_indexing(client, owner, ingest):
    r = await _upload(client, owner)
    assert r.status_code == 202
    doc = r.json()
    assert doc["status"] == "uploaded" and doc["can_reprocess"] and doc["size_bytes"] > 0
    assert await _search(client, owner, "rabies") == []  # not indexed yet

    assert await ingest() == 1
    doc = await _doc(client, owner, doc["id"])
    assert doc["status"] == "ready" and doc["indexed_at"] and doc["error"] is None
    assert (await _search(client, owner, "rabies"))[0]["document_title"] == "prices.txt"


async def test_unsupported_file_type_is_refused_at_upload(client, owner):
    r = await _upload(client, owner, name="setup.exe", data=b"MZ...", mime="application/octet-stream")
    assert r.status_code == 415
    assert (await client.get("/api/knowledge/documents", headers=owner)).json() == []


async def test_unreadable_file_fails_without_retrying(client, owner, ingest, no_backoff):
    doc = (await _upload(client, owner, name="broken.pdf", data=b"not really a pdf", mime="application/pdf")).json()
    assert await ingest() == 1  # one attempt only: retrying can't fix a broken file
    doc = await _doc(client, owner, doc["id"])
    assert doc["status"] == "failed" and "PDF" in doc["error"]


async def test_embeddings_outage_is_retried_and_recovers(client, owner, ingest, fake_embedder, no_backoff):
    fake = fake_embedder(fail_times=1)
    doc = (await _upload(client, owner)).json()
    assert await ingest() == 2  # failed once, succeeded on the retry
    doc = await _doc(client, owner, doc["id"])
    assert doc["status"] == "ready" and doc["error"] is None
    assert len(fake.calls) == 2
    assert (await _search(client, owner, "how much is the jab"))[0]["document_id"] == doc["id"]  # has vectors


async def test_lasting_embeddings_outage_ends_in_keyword_only_index(client, owner, ingest, fake_embedder, no_backoff):
    fake_embedder(fail=True)
    doc = (await _upload(client, owner)).json()
    assert await ingest() == get_settings().knowledge_ingestion_max_attempts
    doc = await _doc(client, owner, doc["id"])
    assert doc["status"] == "ready" and "keyword search only" in doc["error"]
    assert await _search(client, owner, "rabies")


async def test_waiting_retry_shows_the_reason_to_staff(client, owner, ingest, fake_embedder):
    fake_embedder(fail=True)
    doc = (await _upload(client, owner)).json()
    assert await ingest() == 1  # the retry isn't due yet (15 s backoff)
    doc = await _doc(client, owner, doc["id"])
    assert doc["status"] == "uploaded" and "retrying" in doc["error"]


async def test_reprocess_reindexes_the_stored_file_and_keeps_serving_meanwhile(client, owner, add_knowledge, ingest):
    doc = await add_knowledge("Hours", "We are open Monday to Saturday.")
    r = await client.post(f"/api/knowledge/documents/{doc['id']}/reprocess", headers=owner)
    assert r.status_code == 202 and r.json()["status"] == "ready"
    again = await client.post(f"/api/knowledge/documents/{doc['id']}/reprocess", headers=owner)
    assert again.status_code == 409  # already queued
    assert await _search(client, owner, "saturday")  # still searchable before the new index

    assert await ingest() == 1
    hits = await _search(client, owner, "saturday")
    assert [h["document_id"] for h in hits] == [doc["id"]]  # old chunks replaced, not duplicated


async def test_document_without_a_stored_file_cannot_be_reprocessed(client, owner):
    async with tenant_session(owner["X-Tenant-Id"]) as db:
        legacy = KnowledgeDocument(title="Old", status="ready")  # created before files were stored
        db.add(legacy)
        await db.commit()
    r = await client.post(f"/api/knowledge/documents/{legacy.id}/reprocess", headers=owner)
    assert r.status_code == 409


async def test_deleting_a_document_removes_its_stored_file(client, owner, add_knowledge):
    doc = await add_knowledge("Hours", "Open daily.")
    async with tenant_session(owner["X-Tenant-Id"]) as db:
        key = (await db.get(KnowledgeDocument, doc["id"])).storage_key
    assert await get_storage().read(key)

    assert (await client.delete(f"/api/knowledge/documents/{doc['id']}", headers=owner)).status_code == 204
    with pytest.raises(FileNotFoundError):
        await get_storage().read(key)


async def test_document_deleted_while_queued_is_skipped(client, owner, ingest):
    doc = (await _upload(client, owner)).json()
    await client.delete(f"/api/knowledge/documents/{doc['id']}", headers=owner)
    assert await ingest() == 0  # its job went with it


async def test_job_abandoned_by_a_crashed_worker_is_picked_up_again(client, owner, ingest):
    doc = (await _upload(client, owner)).json()
    claimed = await ingestion.claim_next_job()  # a worker took it, then died without finishing
    assert claimed is not None and await ingest() == 0  # still leased

    lease = get_settings().knowledge_ingestion_lease_seconds
    async with tenant_session(owner["X-Tenant-Id"]) as db:
        await db.execute(
            update(KnowledgeIngestionJob)
            .where(KnowledgeIngestionJob.id == claimed.id)
            .values(locked_at=utcnow() - timedelta(seconds=lease + 1))
        )
        await db.commit()
    assert await ingest() == 1
    assert (await _doc(client, owner, doc["id"]))["status"] == "ready"


async def test_other_workspace_cannot_reprocess_or_see_documents(client, owner, add_knowledge):
    doc = await add_knowledge("Prices", "Rabies 40 AZN")
    other = await _second_workspace(client)
    assert (await client.post(f"/api/knowledge/documents/{doc['id']}/reprocess", headers=other)).status_code == 404
    assert (await client.get("/api/knowledge/documents", headers=other)).json() == []


async def test_worker_indexes_each_document_in_its_own_workspace(client, owner, ingest):
    other = await _second_workspace(client)
    mine = (await _upload(client, owner, data=b"Rabies 40 AZN")).json()
    theirs = (await _upload(client, other, data=b"Grooming 60 AZN")).json()
    assert await ingest() == 2
    assert [h["document_id"] for h in await _search(client, owner, "rabies grooming")] == [mine["id"]]
    assert [h["document_id"] for h in await _search(client, other, "rabies grooming")] == [theirs["id"]]
