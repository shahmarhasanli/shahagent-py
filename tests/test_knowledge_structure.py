"""Structured knowledge: file formats, heading paths and pages, AZ/TR keyword terms, visibility,
scanned pages read by Claude, and vector reuse on reindexing."""

import io

import pytest
from sqlalchemy import select

from app.core.tenancy import tenant_session
from app.features.knowledge.models import KnowledgeChunk, KnowledgeIngestionJob
from tests.conftest import response, text_block, tool_block
from tests.test_hardening import _second_workspace


async def _search(client, headers, q, audience="staff"):
    r = await client.get("/api/knowledge/search", params={"q": q, "audience": audience}, headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


async def _upload(client, headers, name, data, mime="application/octet-stream", visibility=None):
    form = {"tags": "[]", **({"visibility": visibility} if visibility else {})}
    r = await client.post(
        "/api/knowledge/documents/upload", headers=headers, files={"file": (name, data, mime)}, data=form
    )
    assert r.status_code == 202, r.text
    return r.json()


async def _doc(client, headers, doc_id) -> dict:
    return next(d for d in (await client.get("/api/knowledge/documents", headers=headers)).json() if d["id"] == doc_id)


async def _chunks(tenant_id, doc_id) -> list[KnowledgeChunk]:
    async with tenant_session(tenant_id) as db:
        rows = await db.scalars(
            select(KnowledgeChunk).where(KnowledgeChunk.document_id == doc_id).order_by(KnowledgeChunk.chunk_index)
        )
        return list(rows)


def _text_pdf(pages: list[str]) -> bytes:
    """A minimal PDF with one line of text per page."""
    objects = ["<< /Type /Catalog /Pages 2 0 R >>", "", "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    kids = []
    for text in pages:
        stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode("latin-1")
        objects.append(f"<< /Length {len(stream)} >>\nstream\n{stream.decode('latin-1')}\nendstream")
        content_id = len(objects)
        objects.append(
            "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            f"/Resources << /Font << /F1 3 0 R >> >> /Contents {content_id} 0 R >>"
        )
        kids.append(f"{len(objects)} 0 R")
    objects[1] = f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {len(kids)} >>"
    out = io.BytesIO(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(out.tell())
        out.write(f"{number} 0 obj\n{body}\nendobj\n".encode("latin-1"))
    xref = out.tell()
    out.write(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode())
    for offset in offsets:
        out.write(f"{offset:010d} 00000 n \n".encode())
    out.write(f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF".encode())
    return out.getvalue()


def _scanned_pdf() -> bytes:
    """A one-page PDF that is only an image (what a scanner produces)."""
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (300, 300), "white").save(buf, "PDF")
    return buf.getvalue()


# ---------- structure ----------


async def _chunk_containing(tenant_id, doc_id, word) -> KnowledgeChunk:
    return next(c for c in await _chunks(tenant_id, doc_id) if word in c.text)


async def test_chunks_stay_inside_their_section_and_hits_name_it(client, owner, add_knowledge):
    doc = await add_knowledge(
        "Price list",
        "# Prices\n\n## Vaccination\n\nRabies vaccination costs 40 AZN.\n\n## Grooming\n\nA full groom is 60 AZN.",
    )
    chunk = await _chunk_containing(owner["X-Tenant-Id"], doc["id"], "Rabies")
    assert chunk.heading_path == "Prices › Vaccination"
    assert chunk.text.startswith("Prices\n\nVaccination") and "groom" not in chunk.text
    assert (await _search(client, owner, "rabies"))[0]["heading_path"] == "Prices › Vaccination"


async def test_long_text_is_split_at_sentence_boundaries_with_overlap(client, owner, add_knowledge):
    sentences = [f"Policy rule number {i} says customers must wait {i} days." for i in range(60)]
    doc = await add_knowledge("Policies", " ".join(sentences))
    chunks = await _chunks(owner["X-Tenant-Id"], doc["id"])
    assert len(chunks) > 1
    assert all(c.text.endswith(".") for c in chunks)  # no sentence is cut in half
    first_sentence_of_second = chunks[1].text.split(". ", 1)[0] + "."
    assert first_sentence_of_second in chunks[0].text  # the end of a chunk is repeated as overlap


async def test_pdf_hits_report_their_page(client, owner, ingest):
    page_two = "Rabies vaccination costs forty manat per dose. " + "Bring the vaccination card to every visit. " * 26
    pdf = _text_pdf(["Opening hours are Monday to Friday from nine to six.", page_two])
    doc = await _upload(client, owner, "guide.pdf", pdf, "application/pdf")
    await ingest()
    assert (await _doc(client, owner, doc["id"]))["status"] == "ready"
    chunk = await _chunk_containing(owner["X-Tenant-Id"], doc["id"], "Rabies")
    assert (chunk.page_start, chunk.page_end) == (2, 2)
    assert (await _search(client, owner, "rabies"))[0]["page_end"] == 2  # may also include page 1 as context


async def test_csv_rows_keep_their_column_names(client, owner, ingest):
    await _upload(client, owner, "prices.csv", b"Service;Price\nVaccination;40 AZN\nGrooming;60 AZN\n")
    await ingest()
    assert "Service: Grooming | Price: 60 AZN" in (await _search(client, owner, "grooming"))[0]["text"]


async def test_word_document_headings_and_tables_are_kept(client, owner, ingest):
    import docx

    document = docx.Document()
    document.add_heading("Clinic guide", level=1)
    document.add_heading("Prices", level=2)
    table = document.add_table(rows=2, cols=2)
    for cell, value in zip(
        table.rows[0].cells + table.rows[1].cells, ["Service", "Price", "Dental", "90 AZN"], strict=True
    ):
        cell.text = value
    buf = io.BytesIO()
    document.save(buf)

    await _upload(client, owner, "guide.docx", buf.getvalue())
    await ingest()
    hit = (await _search(client, owner, "dental"))[0]
    assert hit["heading_path"] == "Clinic guide › Prices"
    assert "Service: Dental | Price: 90 AZN" in hit["text"]


async def test_spreadsheet_rows_are_labelled_under_their_sheet(client, owner, ingest):
    import openpyxl

    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.title = "Services"
    for row in (["Service", "Price"], ["Microchip", "35 AZN"]):
        sheet.append(row)
    buf = io.BytesIO()
    workbook.save(buf)

    await _upload(client, owner, "services.xlsx", buf.getvalue())
    await ingest()
    hit = (await _search(client, owner, "microchip"))[0]
    assert hit["heading_path"] == "Services" and "Service: Microchip | Price: 35 AZN" in hit["text"]


async def test_presentation_hits_report_their_slide(client, owner, ingest):
    from pptx import Presentation

    deck = Presentation()
    for title, body in (("Welcome", "About our clinic."), ("Emergencies", "Call the night line after 22:00.")):
        slide = deck.slides.add_slide(deck.slide_layouts[1])
        slide.shapes.title.text = title
        slide.placeholders[1].text_frame.text = body
    buf = io.BytesIO()
    deck.save(buf)

    doc = await _upload(client, owner, "deck.pptx", buf.getvalue())
    await ingest()
    chunk = await _chunk_containing(owner["X-Tenant-Id"], doc["id"], "night line")
    assert chunk.heading_path == "Emergencies" and (chunk.page_start, chunk.page_end) == (2, 2)
    assert (await _search(client, owner, "night line"))[0]["heading_path"] == "Emergencies"


async def test_web_page_text_is_indexed_without_scripts(client, owner, ingest):
    html = (
        "<html><head><title>x</title><script>var secretToken = 1;</script></head><body>"
        "<h1>Help</h1><h2>Delivery</h2><p>We deliver pet food within Baku in two days.</p></body></html>"
    )
    await _upload(client, owner, "help.html", html.encode(), "text/html")
    await ingest()
    hit = (await _search(client, owner, "deliver food"))[0]
    assert hit["heading_path"] == "Help › Delivery"
    assert await _search(client, owner, "secretToken") == []


# ---------- keyword terms ----------


async def test_azerbaijani_word_forms_and_missing_diacritics_still_match(client, owner, add_knowledge):
    await add_knowledge("Qiymətlər", "Peyvənd qiymətlərimizdən ən ucuzu 40 manatdır.")
    assert await _search(client, owner, "qiymetler")  # typed without ə, different ending
    assert await _search(client, owner, "peyvend")


async def test_title_words_find_the_document(client, owner, add_knowledge):
    await add_knowledge("Delivery policy", "Orders arrive in two days within Baku.")
    assert (await _search(client, owner, "delivery"))[0]["document_title"] == "Delivery policy"


# ---------- visibility ----------


async def test_internal_documents_are_hidden_from_customer_search(client, owner, ingest):
    await client.post(
        "/api/knowledge/documents/text",
        headers=owner,
        json={"title": "Staff notes", "content": "Supplier discount code is 7781.", "visibility": "internal"},
    )
    await ingest()
    assert await _search(client, owner, "supplier discount")  # staff see it
    assert await _search(client, owner, "supplier discount", audience="customer") == []


async def test_customer_ai_never_reads_internal_documents(client, owner, fake_claude, ingest):
    await client.post(
        "/api/knowledge/documents/text",
        headers=owner,
        json={"title": "Staff notes", "content": "Supplier discount code is 7781.", "visibility": "internal"},
    )
    await ingest()
    conv = (await client.post("/api/conversations", headers=owner, json={})).json()
    fake = fake_claude(
        response([tool_block("t1", "search_knowledge_base", {"queries": ["supplier discount code"]})], "tool_use"),
        response([text_block("I'm not sure, let me get a colleague.")]),
    )
    await client.post(
        f"/api/conversations/{conv['id']}/inbound", headers=owner, json={"body": "Discount code?", "auto_reply": False}
    )
    await client.post(f"/api/ai/conversations/{conv['id']}/reply", headers=owner)
    tool_result = fake.calls[1]["messages"][-1]["content"][0]["content"]
    assert "7781" not in tool_result and "No matching" in tool_result


async def test_changing_visibility_applies_at_once(client, owner, add_knowledge):
    doc = await add_knowledge("Prices", "Rabies vaccination costs 40 AZN.")
    r = await client.patch(f"/api/knowledge/documents/{doc['id']}", headers=owner, json={"visibility": "internal"})
    assert r.status_code == 200 and r.json()["visibility"] == "internal"
    assert await _search(client, owner, "rabies", audience="customer") == []


async def test_new_documents_are_staff_only_until_the_ai_may_use_them(client, owner, ingest):
    r = await client.post(
        "/api/knowledge/documents/text", headers=owner, json={"title": "Prices", "content": "Rabies costs 40 AZN."}
    )
    assert r.status_code == 202 and r.json()["visibility"] == "internal"
    await ingest()
    assert await _search(client, owner, "rabies", audience="customer") == []
    assert [h["document_title"] for h in await _search(client, owner, "rabies")] == ["Prices"]

    r = await client.patch(
        f"/api/knowledge/documents/{r.json()['id']}", headers=owner, json={"visibility": "customer_safe"}
    )
    assert [h["document_title"] for h in await _search(client, owner, "rabies", audience="customer")] == ["Prices"]


async def test_other_workspace_cannot_edit_a_document(client, owner, add_knowledge):
    doc = await add_knowledge("Prices", "Rabies vaccination costs 40 AZN.")
    other = await _second_workspace(client)
    r = await client.patch(f"/api/knowledge/documents/{doc['id']}", headers=other, json={"visibility": "internal"})
    assert r.status_code == 404
    assert (await _doc(client, owner, doc["id"]))["visibility"] == "customer_safe"


async def test_renamed_document_is_found_by_its_new_title_at_once(client, owner, add_knowledge):
    doc = await add_knowledge("Untitled", "Orders arrive in two days within Baku.")
    await client.patch(f"/api/knowledge/documents/{doc['id']}", headers=owner, json={"title": "Shipping times"})
    assert (await _search(client, owner, "shipping"))[0]["document_id"] == doc["id"]


# ---------- vectors ----------


async def test_reprocessing_reuses_vectors_of_unchanged_chunks(client, owner, fake_embedder, add_knowledge, ingest):
    fake = fake_embedder()
    doc = await add_knowledge("Prices", "Rabies vaccination costs 40 AZN.")
    await client.post(f"/api/knowledge/documents/{doc['id']}/reprocess", headers=owner)
    await ingest()
    assert [kind for _, kind in fake.calls] == ["document"]  # the second run embedded nothing

    await client.patch(f"/api/knowledge/documents/{doc['id']}", headers=owner, json={"title": "Vet prices"})
    assert await ingest() == 1  # a new title changes every embedding input
    assert [kind for _, kind in fake.calls] == ["document", "document"]


# ---------- scanned pages ----------


async def test_scanned_page_is_read_by_claude_and_billed_to_the_workspace(client, owner, fake_claude, ingest):
    fake = fake_claude(response([text_block("# Price list\n\nRabies vaccination costs 40 AZN.")]))
    doc = await _upload(client, owner, "scan.pdf", _scanned_pdf(), "application/pdf")
    await ingest()

    assert (await _doc(client, owner, doc["id"]))["status"] == "ready"
    hit = (await _search(client, owner, "rabies"))[0]
    assert hit["heading_path"] == "Price list" and hit["page_start"] == 1
    sent = fake.calls[0]["messages"][0]["content"][0]
    assert sent["type"] == "document" and sent["source"]["media_type"] == "application/pdf"
    usage = (await client.get("/api/ai/usage", headers=owner)).json()
    assert usage["tokens_used"] == 120  # the fake reports 100 in + 20 out

    # Reprocessing reuses the text already read instead of paying again.
    await client.post(f"/api/knowledge/documents/{doc['id']}/reprocess", headers=owner)
    await ingest()
    assert len(fake.calls) == 1 and (await _search(client, owner, "rabies"))


async def test_scanned_pages_are_skipped_when_the_ai_budget_is_spent(client, owner, fake_claude, ingest):
    fake = fake_claude()
    await client.patch("/api/ai/settings", headers=owner, json={"monthly_token_limit": 0})
    doc = await _upload(client, owner, "scan.pdf", _scanned_pdf(), "application/pdf")
    await ingest()
    doc = await _doc(client, owner, doc["id"])
    assert doc["status"] == "failed" and "budget" in doc["error"]
    assert fake.calls == []


@pytest.mark.parametrize("name", ["old.doc", "old.xls"])
async def test_legacy_office_formats_are_refused_at_upload(client, owner, name):
    r = await client.post(
        "/api/knowledge/documents/upload",
        headers=owner,
        files={"file": (name, b"\xd0\xcf\x11\xe0", "application/octet-stream")},
        data={"tags": "[]"},
    )
    assert r.status_code == 415


async def test_title_change_without_embeddings_queues_no_job(client, owner, add_knowledge):
    doc = await add_knowledge("Untitled", "Orders arrive in two days.")
    await client.patch(f"/api/knowledge/documents/{doc['id']}", headers=owner, json={"title": "Shipping"})
    async with tenant_session(owner["X-Tenant-Id"]) as db:
        statuses = (await db.scalars(select(KnowledgeIngestionJob.status))).all()
    assert statuses == ["completed"]  # keyword vectors were rewritten in place; nothing to re-embed
