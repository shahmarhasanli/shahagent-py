"""Contextual retrieval, provider usage in AI usage, automatic re-indexing and evaluation sets."""

import json

from sqlalchemy import select, update

from app.config import get_settings
from app.core.tenancy import tenant_session
from app.db import utcnow
from app.features.knowledge import ingestion
from app.features.knowledge.models import KnowledgeChunk, KnowledgeDocument, KnowledgeIngestionJob
from tests.conftest import response, text_block, tool_block
from tests.test_hardening import _second_workspace

CONTEXT = "Rabies vaccination prices for dogs at the clinic."


async def _search_titles(client, headers, query):
    r = await client.get("/api/knowledge/search", params={"q": query}, headers=headers)
    assert r.status_code == 200, r.text
    return [hit["document_title"] for hit in r.json()]


async def _set_contextual(client, headers, on: bool) -> dict:
    r = await client.patch("/api/knowledge/settings", headers=headers, json={"contextual_retrieval": on})
    assert r.status_code == 200, r.text
    return r.json()


async def _chunks(tenant_id: str) -> list[KnowledgeChunk]:
    async with tenant_session(tenant_id) as db:
        return list((await db.scalars(select(KnowledgeChunk))).all())


# ---------- contextual retrieval ----------


async def test_contextual_retrieval_is_off_by_default(client, owner):
    r = await client.get("/api/knowledge/settings", headers=owner)
    assert r.status_code == 200
    assert r.json()["contextual_retrieval"] is False
    assert r.json()["context_model"] == get_settings().knowledge_context_model


async def test_chunk_context_makes_a_chunk_findable_by_what_it_is_about(client, owner, fake_claude, add_knowledge):
    await _set_contextual(client, owner, True)
    fake = fake_claude(response([text_block(CONTEXT)]))
    await add_knowledge("Price list", "Dogs: 40 AZN per dose.")

    assert await _search_titles(client, owner, "rabies") == ["Price list"]
    # The AI reads the chunk as written; the context only helps find it.
    r = await client.get("/api/knowledge/search", params={"q": "rabies"}, headers=owner)
    assert CONTEXT not in r.json()[0]["text"]
    call = fake.calls[0]
    assert call["model"] == get_settings().knowledge_context_model
    assert call["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert "Dogs: 40 AZN per dose." in call["system"][0]["text"]


async def test_writing_contexts_counts_against_the_ai_budget(client, owner, fake_claude, add_knowledge):
    await _set_contextual(client, owner, True)
    fake_claude(response([text_block(CONTEXT)]))
    await add_knowledge("Price list", "Dogs: 40 AZN per dose.")
    usage = (await client.get("/api/ai/usage", headers=owner)).json()
    assert usage["tokens_used"] == 120 and usage["runs"] == 1


async def test_reprocessing_reuses_contexts_of_unchanged_chunks(client, owner, fake_claude, add_knowledge, ingest):
    await _set_contextual(client, owner, True)
    fake = fake_claude(response([text_block(CONTEXT)]))
    doc = await add_knowledge("Price list", "Dogs: 40 AZN per dose.")
    r = await client.post(f"/api/knowledge/documents/{doc['id']}/reprocess", headers=owner)
    assert r.status_code == 202
    await ingest()
    assert len(fake.calls) == 1
    assert [c.context for c in await _chunks(owner["X-Tenant-Id"])] == [CONTEXT]


async def test_turning_contextual_retrieval_off_reindexes_without_contexts(
    client, owner, fake_claude, add_knowledge, ingest
):
    await _set_contextual(client, owner, True)
    fake_claude(response([text_block(CONTEXT)]))
    await add_knowledge("Price list", "Dogs: 40 AZN per dose.")

    assert (await _set_contextual(client, owner, False))["queued_documents"] == 1
    await ingest()
    assert await _search_titles(client, owner, "rabies") == []
    assert [c.context for c in await _chunks(owner["X-Tenant-Id"])] == [None]


async def test_turning_contextual_retrieval_on_needs_an_admin(client, owner):
    member = await _second_workspace(client)
    # The second workspace's owner can't change the first workspace's settings.
    r = await client.patch(
        "/api/knowledge/settings",
        headers={**member, "X-Tenant-Id": owner["X-Tenant-Id"]},
        json={"contextual_retrieval": True},
    )
    assert r.status_code in (403, 404)


async def test_over_budget_documents_are_indexed_without_contexts(client, owner, fake_claude, add_knowledge):
    await _set_contextual(client, owner, True)
    r = await client.patch("/api/ai/settings", headers=owner, json={"monthly_token_limit": 0})
    assert r.status_code == 200, r.text
    fake = fake_claude()
    doc = await add_knowledge("Price list", "Dogs: 40 AZN per dose.")
    listed = (await client.get("/api/knowledge/documents", headers=owner)).json()
    stored = next(d for d in listed if d["id"] == doc["id"])
    assert stored["status"] == "ready" and "budget" in stored["error"]
    assert fake.calls == []


# ---------- provider usage ----------


async def test_embedding_and_rerank_tokens_show_in_ai_usage(client, owner, add_knowledge, fake_embedder, fake_reranker):
    fake_embedder()
    fake_reranker()
    await add_knowledge("Prices", "Rabies vaccination costs 40 AZN.")
    await _search_titles(client, owner, "rabies vaccine")

    usage = (await client.get("/api/ai/usage", headers=owner)).json()
    by_purpose = {row["purpose"]: row for row in usage["provider_usage"]}
    assert by_purpose["embedding"]["tokens"] > 0 and by_purpose["embedding"]["requests"] == 2
    assert by_purpose["rerank"]["tokens"] > 0 and by_purpose["rerank"]["model"] == "fake-rerank"
    assert usage["tokens_used"] == 0  # Voyage tokens don't use the Claude budget

    other = await _second_workspace(client)
    assert (await client.get("/api/ai/usage", headers=other)).json()["provider_usage"] == []


# ---------- automatic re-indexing ----------


async def test_documents_built_with_an_older_index_version_are_queued(client, owner, add_knowledge, monkeypatch):
    await add_knowledge("Prices", "Rabies vaccination costs 40 AZN.")
    assert await ingestion.queue_outdated_documents() == 0
    monkeypatch.setattr(ingestion, "INDEX_VERSION", ingestion.INDEX_VERSION + 1)
    assert await ingestion.queue_outdated_documents() == 1
    assert await ingestion.queue_outdated_documents() == 0  # already queued


async def test_changing_the_embedding_model_reindexes_and_records_the_model(
    client, owner, add_knowledge, fake_embedder, ingest, monkeypatch
):
    fake_embedder()
    doc = await add_knowledge("Prices", "Rabies vaccination costs 40 AZN.")
    assert await ingestion.queue_outdated_documents() == 0

    monkeypatch.setattr(get_settings(), "embedding_model", "voyage-next")
    assert await ingestion.queue_outdated_documents() == 1
    await ingest()
    async with tenant_session(owner["X-Tenant-Id"]) as db:
        stored = await db.get(KnowledgeDocument, doc["id"])
        assert stored.embedding_model == "voyage-next"
        assert stored.index_version == ingestion.INDEX_VERSION


# ---------- evaluation sets ----------


async def _add_case(client, headers, question, document_id):
    r = await client.post(
        "/api/knowledge/evals", headers=headers, json={"question": question, "expected_document_id": document_id}
    )
    assert r.status_code == 201, r.text
    return r.json()


async def _run(client, headers, **body):
    r = await client.post("/api/knowledge/evals/run", headers=headers, json=body)
    assert r.status_code == 200, r.text
    return r.json()


async def test_eval_run_reports_hits_and_ranks(client, owner, add_knowledge):
    prices = await add_knowledge("Prices", "Rabies vaccination costs 40 AZN.")
    hours = await add_knowledge("Opening hours", "We are open on Saturday until 14:00.")
    await _add_case(client, owner, "rabies price", prices["id"])
    await _add_case(client, owner, "saturday", hours["id"])
    await _add_case(client, owner, "parking for cars", hours["id"])

    run = await _run(client, owner)
    assert run["cases"] == 3
    assert [r["rank"] for r in run["results"]] == [1, 1, None]
    assert run["hit_at_1"] == run["hit_at_k"] == round(2 / 3, 3)
    assert run["mrr"] == round(2 / 3, 3)


async def test_eval_runs_are_not_written_to_the_retrieval_log(client, owner, add_knowledge):
    prices = await add_knowledge("Prices", "Rabies vaccination costs 40 AZN.")
    await _add_case(client, owner, "rabies", prices["id"])
    await _run(client, owner)
    r = await client.get("/api/knowledge/retrieval-logs", headers=owner)
    assert r.json() == []


async def test_eval_as_customer_misses_internal_documents(client, owner, add_knowledge):
    doc = await add_knowledge("Staff rota", "Dr Aliyev works on Saturday.")
    await client.patch(f"/api/knowledge/documents/{doc['id']}", headers=owner, json={"visibility": "internal"})
    await _add_case(client, owner, "saturday rota", doc["id"])
    assert (await _run(client, owner))["results"][0]["rank"] is None
    assert (await _run(client, owner, audience="staff"))["results"][0]["rank"] == 1


async def test_eval_cases_belong_to_their_workspace(client, owner, add_knowledge):
    doc = await add_knowledge("Prices", "Rabies vaccination costs 40 AZN.")
    case = await _add_case(client, owner, "rabies", doc["id"])
    other = await _second_workspace(client)

    assert (await client.get("/api/knowledge/evals", headers=other)).json() == []
    assert (await _run(client, other))["cases"] == 0
    r = await client.post(
        "/api/knowledge/evals", headers=other, json={"question": "rabies", "expected_document_id": doc["id"]}
    )
    assert r.status_code == 404
    assert (await client.delete(f"/api/knowledge/evals/{case['id']}", headers=other)).status_code == 404
    assert len((await client.get("/api/knowledge/evals", headers=owner)).json()) == 1


async def test_deleting_an_eval_case(client, owner, add_knowledge):
    doc = await add_knowledge("Prices", "Rabies vaccination costs 40 AZN.")
    case = await _add_case(client, owner, "rabies", doc["id"])
    assert (await client.delete(f"/api/knowledge/evals/{case['id']}", headers=owner)).status_code == 204
    assert (await client.get("/api/knowledge/evals", headers=owner)).json() == []


# ---------- retrieval quality on a small dataset (keyword path, no API keys) ----------

DATASET_DOCUMENTS = {
    "Opening hours": "We are open Monday to Friday from 9:00 to 18:00 and on Saturday until 14:00.",
    "Vaccination prices": "Rabies vaccination costs 40 AZN. The complex vaccine for puppies costs 55 AZN.",
    "Grooming": "Bathing and a haircut cost 30 AZN for small dogs and 50 AZN for large dogs.",
    "Peyvənd qiymətləri": "Quduzluq peyvəndi 40 AZN-dir. Küçüklər üçün kompleks peyvənd 55 AZN-dir.",
    "Ünvan": "Klinikamız Yasamal rayonunda, Şərifzadə küçəsi 12 ünvanında yerləşir.",
}
DATASET_QUESTIONS = [
    ("When are you open on Saturday?", "Opening hours"),
    ("rabies vaccination price", "Vaccination prices"),
    ("haircut for a large dog", "Grooming"),
    ("peyvend qiymetleri", "Peyvənd qiymətləri"),
    ("quduzluq peyvəndinin qiyməti", "Peyvənd qiymətləri"),
    ("klinika harada yerləşir", "Ünvan"),
]


async def test_dataset_questions_find_their_documents(client, owner, add_knowledge):
    ids = {title: (await add_knowledge(title, text))["id"] for title, text in DATASET_DOCUMENTS.items()}
    for question, title in DATASET_QUESTIONS:
        await _add_case(client, owner, question, ids[title])

    run = await _run(client, owner)
    misses = [(r["question"], r["returned"]) for r in run["results"] if r["rank"] != 1]
    assert run["hit_at_k"] == 1.0, misses
    assert run["hit_at_1"] >= 0.8, misses


# ---------- context batches ----------


async def _make_jobs_due(tenant_id: str) -> None:
    async with tenant_session(tenant_id) as db:
        await db.execute(update(KnowledgeIngestionJob).values(next_attempt_at=utcnow()))
        await db.commit()


async def _document(tenant_id: str, document_id: str) -> KnowledgeDocument:
    async with tenant_session(tenant_id) as db:
        return await db.get(KnowledgeDocument, document_id)


async def test_big_documents_get_contexts_from_a_batch_and_stay_searchable_meanwhile(
    client, owner, fake_claude, add_knowledge, ingest, monkeypatch
):
    monkeypatch.setattr(get_settings(), "knowledge_context_batch_min_chunks", 1)
    tenant_id = owner["X-Tenant-Id"]
    await _set_contextual(client, owner, True)
    fake = fake_claude()
    doc = await add_knowledge("Price list", "Dogs: 40 AZN per dose.")

    # Indexed at once without context, and the batch is running.
    assert (await _document(tenant_id, doc["id"])).status == "ready"
    assert await _search_titles(client, owner, "dogs") == ["Price list"]
    assert await _search_titles(client, owner, "rabies") == []
    ((batch_id, requests),) = fake.batches.created.items()
    assert requests[0]["params"]["system"][0]["cache_control"] == {"type": "ephemeral", "ttl": "1h"}

    await _make_jobs_due(tenant_id)
    await ingest()  # still running: the job waits again without using up an attempt
    async with tenant_session(tenant_id) as db:
        job = await db.scalar(select(KnowledgeIngestionJob).where(KnowledgeIngestionJob.status == "queued"))
        assert job is not None and job.attempts == 0

    fake.batches.finish(batch_id, lambda request: CONTEXT)
    await _make_jobs_due(tenant_id)
    await ingest()
    assert await _search_titles(client, owner, "rabies") == ["Price list"]
    stored = await _document(tenant_id, doc["id"])
    assert stored.error is None and stored.context_model == get_settings().knowledge_context_model
    assert fake.calls == []  # no live calls
    usage = (await client.get("/api/ai/usage", headers=owner)).json()
    assert usage["tokens_used"] == 60  # batch price: half of 100 in + 20 out


async def test_chunks_a_batch_failed_on_are_written_live(
    client, owner, fake_claude, add_knowledge, ingest, monkeypatch
):
    monkeypatch.setattr(get_settings(), "knowledge_context_batch_min_chunks", 1)
    await _set_contextual(client, owner, True)
    fake = fake_claude(response([text_block(CONTEXT)]))
    await add_knowledge("Price list", "Dogs: 40 AZN per dose.")
    (batch_id,) = fake.batches.created
    fake.batches.finish(batch_id, lambda request: None)  # every request errored
    await _make_jobs_due(owner["X-Tenant-Id"])
    await ingest()
    assert len(fake.calls) == 1
    assert [c.context for c in await _chunks(owner["X-Tenant-Id"])] == [CONTEXT]


# ---------- unanswerable questions, facts, questions from real searches ----------


async def test_unanswerable_questions_count_when_search_returns_nothing(client, owner, add_knowledge):
    prices = await add_knowledge("Prices", "Rabies vaccination costs 40 AZN.")
    await _add_case(client, owner, "rabies", prices["id"])
    r = await client.post("/api/knowledge/evals", headers=owner, json={"question": "parking for cars"})
    assert r.status_code == 201 and r.json()["expected_document_id"] is None
    r = await client.post("/api/knowledge/evals", headers=owner, json={"question": "rabies in cats"})

    run = await _run(client, owner)
    assert run["answerable"] == 1 and run["unanswerable"] == 2
    assert run["hit_at_1"] == 1.0
    assert run["no_answer_rate"] == 0.5  # "rabies in cats" still finds the price list
    assert run["score"] == 0.75


async def test_a_real_search_can_become_a_question(client, owner, add_knowledge):
    doc = await add_knowledge("Prices", "Rabies vaccination costs 40 AZN.")
    await _search_titles(client, owner, "how much is rabies")
    log_id = (await client.get("/api/knowledge/retrieval-logs", headers=owner)).json()[0]["id"]
    r = await client.post(
        "/api/knowledge/evals", headers=owner, json={"retrieval_log_id": log_id, "expected_document_id": doc["id"]}
    )
    assert r.status_code == 201
    assert r.json()["question"] == "how much is rabies"

    other = await _second_workspace(client)
    r = await client.post("/api/knowledge/evals", headers=other, json={"retrieval_log_id": log_id})
    assert r.status_code == 404


async def test_expected_facts_can_be_edited(client, owner, add_knowledge):
    doc = await add_knowledge("Prices", "Rabies vaccination costs 40 AZN.")
    case = await _add_case(client, owner, "rabies", doc["id"])
    r = await client.patch(
        f"/api/knowledge/evals/{case['id']}", headers=owner, json={"expected_facts": ["Rabies vaccine: 40 AZN", " "]}
    )
    assert r.status_code == 200 and r.json()["expected_facts"] == ["Rabies vaccine: 40 AZN"]
    other = await _second_workspace(client)
    assert (await client.patch(f"/api/knowledge/evals/{case['id']}", headers=other, json={})).status_code == 404


# ---------- answer-level checks ----------


def _verdict(facts: list[tuple[str, bool]], *, declines: bool = False) -> dict:
    return {
        "facts": [{"fact": f, "present": p} for f, p in facts],
        "contradicts": False,
        "declines": declines,
        "note": "",
    }


async def test_answer_check_grades_answers_against_expected_facts(
    client, owner, add_knowledge, fake_claude, monkeypatch
):
    monkeypatch.setattr(get_settings(), "knowledge_eval_concurrency", 1)
    doc = await add_knowledge("Prices", "Rabies vaccination costs 40 AZN.")
    r = await client.post(
        "/api/knowledge/evals",
        headers=owner,
        json={
            "question": "rabies price",
            "expected_document_id": doc["id"],
            "expected_facts": ["Rabies vaccine costs 40 AZN"],
        },
    )
    assert r.status_code == 201
    await client.post("/api/knowledge/evals", headers=owner, json={"question": "do you sell cars?"})
    fake = fake_claude(
        response([tool_block("t1", "search_knowledge_base", {"queries": ["rabies price"]})], stop_reason="tool_use"),
        response([text_block("The rabies vaccine costs 40 AZN.")]),
        response([text_block(json.dumps(_verdict([("Rabies vaccine costs 40 AZN", True)])))]),
        response([text_block("I'm not sure; I can ask a colleague.")]),
        response([text_block(json.dumps(_verdict([], declines=True)))]),
    )

    run = await _run(client, owner, mode="answer")
    assert run["answer_pass_rate"] == 1.0 and run["fact_recall"] == 1.0
    assert run["results"][0]["answer"] == "The rabies vaccine costs 40 AZN."
    assert run["results"][1]["passed"] is True
    # The AI only had the knowledge tool, and the grader returned JSON to a schema.
    assert [t["name"] for t in fake.calls[0]["tools"]] == ["search_knowledge_base"]
    assert fake.calls[2]["output_config"]["format"]["type"] == "json_schema"
    # Nothing was logged as an AI search, and the run counts against the AI budget.
    assert (await client.get("/api/knowledge/retrieval-logs", headers=owner)).json() == []
    assert (await client.get("/api/ai/usage", headers=owner)).json()["tokens_used"] > 0


async def test_an_answer_missing_a_fact_fails(client, owner, add_knowledge, fake_claude):
    doc = await add_knowledge("Prices", "Rabies vaccination costs 40 AZN.")
    await client.post(
        "/api/knowledge/evals",
        headers=owner,
        json={"question": "rabies price", "expected_document_id": doc["id"], "expected_facts": ["40 AZN"]},
    )
    fake_claude(
        response([text_block("Please call us for prices.")]),
        response([text_block(json.dumps(_verdict([("40 AZN", False)])))]),
    )
    run = await _run(client, owner, mode="answer")
    assert run["answer_pass_rate"] == 0.0 and run["results"][0]["passed"] is False


async def test_answer_check_needs_ai_budget(client, owner, add_knowledge, fake_claude):
    doc = await add_knowledge("Prices", "Rabies vaccination costs 40 AZN.")
    await _add_case(client, owner, "rabies", doc["id"])
    await client.patch("/api/ai/settings", headers=owner, json={"monthly_token_limit": 0})
    fake = fake_claude()
    r = await client.post("/api/knowledge/evals/run", headers=owner, json={"mode": "answer"})
    assert r.status_code == 409 and fake.calls == []


# ---------- tuning the reranker cut-off ----------


async def _tuning_cases(client, owner, add_knowledge):
    prices = await add_knowledge("Prices", "Rabies vaccination costs 40 AZN.")
    hours = await add_knowledge("Opening hours", "We are open on Saturday until 14:00.")
    await _add_case(client, owner, "rabies vaccination price", prices["id"])
    await _add_case(client, owner, "saturday opening", hours["id"])
    await client.post("/api/knowledge/evals", headers=owner, json={"question": "rabies in cats symptoms"})


async def test_tuning_recommends_a_cut_off_that_drops_loose_matches(client, owner, add_knowledge, fake_reranker):
    fake_reranker()
    await _tuning_cases(client, owner, add_knowledge)
    r = await client.post("/api/knowledge/evals/tune", headers=owner, json={})
    assert r.status_code == 200, r.text
    tuned = r.json()
    rows = {row["min_score"]: row for row in tuned["rows"]}
    assert rows[0.0]["no_answer_rate"] == 0.0  # "rabies in cats" matches the price list loosely
    assert rows[tuned["recommended"]]["score"] == 1.0
    assert tuned["recommended"] > tuned["current"] == get_settings().knowledge_rerank_min_score
    assert tuned["warnings"] == ["few_cases"]

    r = await client.patch("/api/knowledge/settings", headers=owner, json={"rerank_min_score": tuned["recommended"]})
    assert r.json()["rerank_min_score"] == tuned["recommended"]
    assert await _search_titles(client, owner, "rabies in cats symptoms") == []
    assert await _search_titles(client, owner, "rabies vaccination price") == ["Prices"]

    r = await client.patch("/api/knowledge/settings", headers=owner, json={"rerank_min_score": None})
    assert r.json()["rerank_min_score"] is None
    assert await _search_titles(client, owner, "rabies in cats symptoms") == ["Prices"]


async def test_tuning_needs_a_reranker(client, owner, add_knowledge):
    await _tuning_cases(client, owner, add_knowledge)
    assert (await client.post("/api/knowledge/evals/tune", headers=owner, json={})).status_code == 409


async def test_a_workspace_cut_off_does_not_affect_other_workspaces(client, owner, add_knowledge, fake_reranker):
    fake_reranker()
    await client.patch("/api/knowledge/settings", headers=owner, json={"rerank_min_score": 0.9})
    other = await _second_workspace(client)
    await add_knowledge("Prices", "Rabies vaccination costs 40 AZN.", headers=other)
    assert await _search_titles(client, other, "rabies in cats symptoms") == ["Prices"]
