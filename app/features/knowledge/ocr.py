"""Reads scanned PDF pages (images without a text layer) with Claude, or another model that reads PDFs.

Each page is sent on its own as a one-page PDF (through app/features/ai/llm.py), so the text keeps
its page number. The model returns Markdown, which goes through the same block parser as everything else, so headings and tables in
a scan are kept.

- The tokens count against the workspace's monthly AI budget (an AiRun with purpose
  `knowledge_ocr`). With the budget used up, scanned pages are skipped with a warning.
- Text read for a file is cached on the document (`ocr_cache`, keyed by the file's SHA-256), so
  reprocessing or renaming a document doesn't pay for the same pages again.
- At most KNOWLEDGE_OCR_MAX_PAGES pages per document; KNOWLEDGE_OCR_ENABLED=false turns it off.
"""

import asyncio
import hashlib
import logging
from dataclasses import dataclass

from langchain_core.messages import HumanMessage

from app.config import get_settings
from app.core.tenancy import tenant_session
from app.features.ai import llm
from app.features.ai import service as ai
from app.features.ai.models import RunPurpose
from app.features.knowledge.models import KnowledgeDocument
from app.features.knowledge.parsing import pdf_page

log = logging.getLogger(__name__)

OCR_PROMPT = """\
This is one scanned page of a business document that will be added to a customer-support \
knowledge base. Transcribe all of its text as Markdown, in reading order and in the original \
language. Use # headings for titles, - for list items and Markdown tables for tables. Do not \
describe images, add commentary or translate. If the page has no readable text, reply with nothing."""


class OcrTemporarilyUnavailable(Exception):
    """Claude couldn't be reached or was overloaded; the ingestion job should retry later."""


@dataclass
class OcrResult:
    pages: dict[int, str]  # page number → Markdown text
    warning: str | None = None


async def read_scanned_pages(
    tenant_id: str,
    document_id: str,
    pdf: bytes,
    pages: list[int],
    cache: dict | None,
    *,
    final_attempt: bool,
) -> OcrResult:
    s = get_settings()
    if not pages:
        return OcrResult({})
    if not s.knowledge_ocr_enabled or s.knowledge_ocr_max_pages <= 0:
        return OcrResult({}, f"{len(pages)} scanned page(s) were not read: reading scanned pages is turned off.")

    sha = hashlib.sha256(pdf).hexdigest()
    cached = (cache or {}).get("pages", {}) if (cache or {}).get("sha256") == sha else {}
    wanted = pages[: s.knowledge_ocr_max_pages]
    texts = {p: cached[str(p)] for p in wanted if str(p) in cached}
    warnings: list[str] = []
    if len(pages) > len(wanted):
        warnings.append(f"Only the first {len(wanted)} of {len(pages)} scanned pages were read.")

    to_read = [p for p in wanted if p not in texts]
    if to_read and await ai.budget_exceeded(tenant_id):
        warnings.append(
            f"{len(to_read)} scanned page(s) were not read: the monthly AI token budget is used up. "
            "Reprocess the document once there is budget again."
        )
        to_read = []

    ref = llm.ModelRef.parse(s.knowledge_ocr_model or s.ai_model)
    reader = llm.PROFILES.get(ref.provider)
    if to_read and (reader is None or not reader.supports.pdf_input):
        warnings.append(f"{len(to_read)} scanned page(s) were not read: the OCR model ({ref}) can't read PDF pages.")
        to_read = []
    model = ref.model
    used_in = used_out = 0
    read_now: list[int] = []
    unavailable: Exception | None = None
    try:
        for page in to_read:
            try:
                text, tokens_in, tokens_out = await _read_page(pdf, page, ref)
            except Exception as e:
                if llm.is_transient(e):
                    unavailable = e
                    break
                if not llm.is_model_error(e):
                    raise
                # a request the model won't take (bad page, too large)
                log.warning("The model could not read page %s of document %s: %s", page, document_id, e)
                warnings.append(f"Page {page} could not be read: {getattr(e, 'message', None) or e}")
                continue
            used_in, used_out = used_in + tokens_in, used_out + tokens_out
            read_now.append(page)
            if text is None:
                warnings.append(f"Page {page} was declined by the model and skipped.")
            else:
                texts[page] = text
    finally:
        if read_now:
            await ai.record_usage(
                tenant_id,
                purpose=RunPurpose.KNOWLEDGE_OCR,
                provider=ref.provider,
                model=model,
                input_tokens=used_in,
                output_tokens=used_out,
                details=[{"document_id": document_id, "pages": read_now}],
            )
            await _save_cache(tenant_id, document_id, sha, texts)

    if unavailable is not None:
        if not final_attempt:
            raise OcrTemporarilyUnavailable(f"Claude could not read the scanned pages: {unavailable}") from unavailable
        warnings.append(f"Some scanned pages were not read: Claude was unavailable ({unavailable}).")
    return OcrResult(texts, " ".join(warnings) or None)


async def _read_page(pdf: bytes, page: int, ref: llm.ModelRef) -> tuple[str | None, int, int]:
    """(Markdown, input tokens, output tokens). Text is None when the model declined."""
    s = get_settings()
    single = await asyncio.to_thread(pdf_page, pdf, page)
    message = HumanMessage([llm.profile(ref.provider).pdf_block(single), {"type": "text", "text": OCR_PROMPT}])
    reply = await llm.complete(
        ref, [message], max_tokens=8000, effort=s.knowledge_ocr_effort, refusal_fallback=s.ai_refusal_fallback
    )
    tokens = (reply.usage.input, reply.usage.output)
    if reply.finish == llm.REFUSED:
        return None, *tokens
    return reply.text, *tokens


async def _save_cache(tenant_id: str, document_id: str, sha: str, texts: dict[int, str]) -> None:
    async with tenant_session(tenant_id) as db:
        doc = await db.get(KnowledgeDocument, document_id)
        if doc is not None:
            doc.ocr_cache = {"sha256": sha, "pages": {str(p): t for p, t in sorted(texts.items())}}
            await db.commit()
