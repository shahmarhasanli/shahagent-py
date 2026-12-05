"""Retrieval quality: several phrasings, reranking with a relevance cut-off, passage shaping and the
retrieval log."""

from datetime import timedelta

import pytest

from app.config import get_settings
from app.core.tenancy import tenant_session
from app.db import utcnow
from app.features.knowledge import shaping
from app.features.knowledge.models import KnowledgeRetrievalLog
from tests.conftest import response, text_block, tool_block
from tests.test_hardening import _second_workspace


async def _search(client, headers, *queries, audience="staff"):
    r = await client.get("/api/knowledge/search", params={"q": list(queries), "audience": audience}, headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


async def _logs(client, headers, **params):
    r = await client.get("/api/knowledge/retrieval-logs", params=params, headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


# ---------- several phrasings ----------


async def test_a_second_phrasing_finds_what_the_first_misses(client, owner, add_knowledge):
    await add_knowledge("Prices", "Rabies vaccination costs 40 AZN.")
    assert await _search(client, owner, "jab price") == []  # no shared words, no embeddings
    hits = await _search(client, owner, "jab price", "rabies vaccination price")
    assert [h["document_title"] for h in hits] == ["Prices"]


async def test_more_than_three_phrasings_are_refused(client, owner):
    r = await client.get("/api/knowledge/search", params={"q": ["a", "b", "c", "d"]}, headers=owner)
    assert r.status_code == 422


async def test_ai_searches_with_several_phrasings_and_it_is_logged(client, owner, fake_claude, add_knowledge):
    await add_knowledge("Prices", "Rabies vaccination costs 40 AZN.")
    conv = (await client.post("/api/conversations", headers=owner, json={})).json()
    fake = fake_claude(
        response(
            [tool_block("t1", "search_knowledge_base", {"queries": ["jab price", "rabies vaccination cost"]})],
            "tool_use",
        ),
        response([text_block("It is 40 AZN.")]),
    )
    await client.post(
        f"/api/conversations/{conv['id']}/inbound", headers=owner, json={"body": "Jab price?", "auto_reply": False}
    )
    await client.post(f"/api/ai/conversations/{conv['id']}/reply", headers=owner)

    assert "40 AZN" in fake.calls[1]["messages"][-1]["content"][0]["content"]
    entry = (await _logs(client, owner, source="ai"))[0]
    assert entry["conversation_id"] == conv["id"] and entry["audience"] == "customer"
    assert entry["queries"] == ["jab price", "rabies vaccination cost"] and entry["result_count"] == 1


# ---------- reranking ----------


async def test_reranker_drops_candidates_below_the_relevance_cut_off(
    client, owner, add_knowledge, fake_reranker, monkeypatch
):
    monkeypatch.setattr(get_settings(), "knowledge_rerank_min_score", 0.5)
    await add_knowledge("Prices", "Rabies vaccination costs 40 AZN.")
    await add_knowledge("Grooming", "A full groom is 60 AZN.")
    assert len(await _search(client, owner, "rabies AZN")) == 2  # without a reranker both match "AZN"

    fake_reranker()
    hits = await _search(client, owner, "rabies AZN")
    assert [h["document_title"] for h in hits] == ["Prices"]  # "AZN" alone isn't enough
    assert (await _logs(client, owner))[0]["reranked"] is True


async def test_reranker_puts_the_best_answer_first(client, owner, add_knowledge, fake_reranker):
    # Keyword ranking favours the chunk that repeats "hours"; the reranker reads both whole.
    await add_knowledge("Hours", "Hours: our hours are listed below. Hours change in summer.")
    await add_knowledge("Opening times", "We are open Monday to Saturday, opening hours 9:00 to 18:00.")
    assert (await _search(client, owner, "opening hours saturday"))[0]["document_title"] == "Hours"

    fake_reranker()
    hits = await _search(client, owner, "opening hours saturday")
    assert hits[0]["document_title"] == "Opening times" and hits[0]["score"] > hits[-1]["score"]


async def test_reranker_outage_falls_back_to_fusion_order(client, owner, add_knowledge, fake_reranker):
    fake_reranker(fail=True)
    await add_knowledge("Prices", "Rabies vaccination costs 40 AZN.")
    assert [h["document_title"] for h in await _search(client, owner, "rabies")] == ["Prices"]
    entry = (await _logs(client, owner))[0]
    assert entry["reranked"] is False and "rerank skipped" in entry["error"]


# ---------- shaping ----------


async def test_hit_is_returned_with_its_neighbouring_chunk(client, owner, add_knowledge):
    await add_knowledge(
        "Vaccination",
        "## Rabies\n\nRabies vaccination costs 40 AZN.\n\n## Aftercare\n\nKeep your pet calm for a day.",
    )
    hit = (await _search(client, owner, "rabies"))[0]
    assert "Rabies vaccination costs 40 AZN." in hit["text"] and "Keep your pet calm" in hit["text"]
    assert hit["text"].count("Rabies vaccination") == 1
    assert hit["heading_path"] == "Rabies"


async def test_passages_stay_within_the_character_budget(client, owner, add_knowledge, monkeypatch):
    monkeypatch.setattr(get_settings(), "knowledge_context_chars", 400)
    for n in range(4):
        await add_knowledge(f"Policy {n}", f"Refund policy {n}. " + "Refunds take five working days. " * 20)
    hits = await _search(client, owner, "refund policy")
    assert hits and sum(len(h["text"]) for h in hits) <= 400 + 2  # + the "…" marker


def _candidate(doc: str, index: int, score: float = 1.0, text: str | None = None) -> shaping.Candidate:
    return shaping.Candidate(
        chunk_id=f"{doc}-{index}",
        document_id=doc,
        document_title=doc.upper(),
        chunk_index=index,
        text=text or f"{doc} chunk {index}.",
        heading_path=None,
        page_start=None,
        page_end=None,
        score=score,
    )


def test_one_document_gives_at_most_two_hits_while_others_wait():
    ranked = [_candidate("a", i) for i in range(4)] + [_candidate("b", 0), _candidate("c", 0)]
    picked = shaping.select_with_document_cap(ranked, limit=4, max_per_document=2)
    assert [(c.document_id, c.chunk_index) for c in picked] == [("a", 0), ("a", 1), ("b", 0), ("c", 0)]


def test_a_single_document_still_fills_every_slot():
    ranked = [_candidate("a", i) for i in range(5)]
    assert len(shaping.select_with_document_cap(ranked, limit=4, max_per_document=2)) == 4


def test_nearby_hits_of_one_document_become_one_passage_without_repeating_overlap():
    first = _candidate("a", 0, text="Intro sentence. Shared overlap sentence here.")
    second = _candidate("a", 1, text="Shared overlap sentence here.\n\nNew text in the second chunk.")
    far = _candidate("a", 9, text="Far away chunk.")
    passages = shaping.build_passages([first, far], {("a", 1): second}, neighbors=1)
    assert [p.chunk_indexes for p in passages] == [(0,), (9,)]
    assert passages[0].text == "Intro sentence. Shared overlap sentence here.\n\nNew text in the second chunk."


# ---------- retrieval log ----------


async def test_staff_search_is_logged_with_its_stages(client, owner, add_knowledge):
    await add_knowledge("Prices", "Rabies vaccination costs 40 AZN.")
    await _search(client, owner, "rabies")
    entry = (await _logs(client, owner))[0]
    assert entry["source"] == "staff_search" and entry["queries"] == ["rabies"]
    assert {"embed", "keyword", "fuse", "shape"} <= {s["name"] for s in entry["stages"]}
    assert entry["results"][0]["document_title"] == "Prices"


async def test_other_workspace_cannot_see_the_retrieval_log(client, owner, add_knowledge):
    await add_knowledge("Prices", "Rabies vaccination costs 40 AZN.")
    await _search(client, owner, "rabies")
    other = await _second_workspace(client)
    assert await _logs(client, other) == []


async def test_old_log_entries_are_deleted(client, owner, add_knowledge):
    async with tenant_session(owner["X-Tenant-Id"]) as db:
        db.add(
            KnowledgeRetrievalLog(
                source="ai",
                queries=["old"],
                audience="customer",
                created_at=utcnow() - timedelta(days=get_settings().knowledge_retrieval_log_days + 1),
            )
        )
        await db.commit()
    await _search(client, owner, "anything")
    assert [e["queries"] for e in await _logs(client, owner)] == [["anything"]]


@pytest.mark.parametrize("queries", [["  "], []])
async def test_ai_tool_rejects_empty_queries(client, owner, fake_claude, queries):
    conv = (await client.post("/api/conversations", headers=owner, json={})).json()
    fake = fake_claude(
        response([tool_block("t1", "search_knowledge_base", {"queries": queries})], "tool_use"),
        response([text_block("Sorry?")]),
    )
    await client.post(
        f"/api/conversations/{conv['id']}/inbound", headers=owner, json={"body": "hi", "auto_reply": False}
    )
    await client.post(f"/api/ai/conversations/{conv['id']}/reply", headers=owner)
    result = fake.calls[1]["messages"][-1]["content"][0]
    assert result.get("is_error") and "validation" in result["content"]
