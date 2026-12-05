"""Contextual retrieval: a sentence or two of context for each chunk, written by a small Claude model.

A chunk like "The price is 40 AZN." says nothing about what it prices. Before embedding, the model
reads the whole document and the chunk, and writes where the chunk sits ("Rabies vaccination
prices for dogs at the Yasamal clinic, 2026 price list."). The context is prepended to the chunk's
embedding input and added to its keyword vector; the chunk text itself, which the AI reads, is
unchanged.

The document goes first in every request and is prompt-cached, so after the first chunk each call
pays a tenth of the price for it. The first chunk is sent alone to write the cache, then the rest
run a few at a time. Tokens count against the workspace's monthly AI budget (purpose
`knowledge_context`), with cache reads counted at a tenth, as they are billed.

Turned on per workspace (`PATCH /api/knowledge/settings`). Contexts are kept with the chunks and
reused when a document is reindexed, as long as the chunk and the model are unchanged.

Live calls go through the model layer (app/features/ai/llm.py), so the context model may be any
provider's ("openai:..."); prompt caching applies where the provider supports it.

Large documents (KNOWLEDGE_CONTEXT_BATCH_MIN_CHUNKS new contexts or more) go through the Message
Batches API instead, when the context model is Claude's: half the price and no load on the live rate limits, but it takes minutes to an
hour. ingestion.py indexes the document without context meanwhile and re-indexes it with the
batch's results (`submit_batch`, `batch_ended`, `collect_batch`).
"""

import asyncio
import hashlib
import inspect
import logging
from dataclasses import dataclass

from langchain_core.messages import HumanMessage

from app.config import get_settings
from app.features.ai import llm
from app.features.ai import service as ai
from app.features.ai.models import RunPurpose
from app.features.knowledge.chunking import Chunk
from app.features.knowledge.parsing import HEADING

log = logging.getLogger(__name__)

INSTRUCTIONS = """\
Here is a chunk of the document above:
<chunk>
{chunk}
</chunk>
Write one or two short sentences that situate this chunk within the whole document, to improve \
search retrieval of the chunk: say what it is about and what it belongs to (product, service, \
place, period, audience) when the chunk itself doesn't say so. Write in the language of the chunk. \
Answer with the context only, nothing else."""

_MAX_CONTEXT_CHARS = 600


def chunk_key(heading_path: str | None, text: str) -> str:
    """Identifies a chunk's content across re-indexing runs (batch results are matched by it)."""
    return hashlib.sha256(f"{heading_path or ''}\x00{text}".encode()).hexdigest()


def _billed_input(totals: dict[str, int], cache_write_weight: float) -> int:
    """Input tokens weighted the way they are billed: cache reads at a tenth, cache writes at
    1.25x (5-minute cache) or 2x (1-hour cache)."""
    return totals["input"] + round(totals["cache_write"] * cache_write_weight) + totals["cache_read"] // 10


def _document(title: str, document: str) -> str:
    s = get_settings()
    if len(document) > s.knowledge_context_document_chars:
        document = document[: s.knowledge_context_document_chars] + "\n\n[… the rest of the document is cut]"
    return f"<document title={title!r}>\n{document}\n</document>"


def _system(title: str, document: str, *, ttl: str | None = None) -> list[dict]:
    """The system blocks of a batch request (Anthropic format)."""
    cache: dict = {"type": "ephemeral", **({"ttl": ttl} if ttl else {})}
    return [{"type": "text", "text": _document(title, document), "cache_control": cache}]


def _params(system: list[dict], chunk: str, model: str) -> dict:
    return {
        "model": model,
        "max_tokens": 400,
        "thinking": {"type": "disabled"},
        "output_config": {"effort": get_settings().knowledge_context_effort},
        "system": system,
        "messages": [{"role": "user", "content": INSTRUCTIONS.format(chunk=chunk)}],
    }


def _usage(usage) -> dict[str, int]:
    return {
        "input": getattr(usage, "input_tokens", 0) or 0,
        "output": getattr(usage, "output_tokens", 0) or 0,
        "cache_read": getattr(usage, "cache_read_input_tokens", 0) or 0,
        "cache_write": getattr(usage, "cache_creation_input_tokens", 0) or 0,
    }


def _text(message) -> str | None:
    if message.stop_reason == "refusal":
        return None
    text = " ".join(b.text for b in message.content if getattr(b, "type", None) == "text").strip()
    return text[:_MAX_CONTEXT_CHARS] or None


class ContextTemporarilyUnavailable(Exception):
    """Claude couldn't be reached or was overloaded; the ingestion job should retry later."""


@dataclass
class ContextResult:
    contexts: list[str | None]  # one per chunk, None where none was written
    complete: bool  # every chunk has a context
    warning: str | None = None


def context_model() -> str:
    return get_settings().knowledge_context_model


def batches_supported(model: str | None = None) -> bool:
    """Message Batches exist for Claude only; other providers write every context live."""
    ref = llm.ModelRef.parse(model or context_model())
    return ref.provider in llm.PROFILES and llm.PROFILES[ref.provider].supports.batches


def document_text(blocks) -> str:
    """The parsed document as Markdown-ish text, the way the model reads it."""
    parts = []
    for block in blocks:
        if block.kind == HEADING:
            parts.append(f"{'#' * max(1, min(block.level or 1, 6))} {block.text}")
        else:
            parts.append(block.text)
    return "\n\n".join(parts)


async def write_contexts(
    tenant_id: str,
    document_id: str,
    title: str,
    document: str,
    chunks: list[Chunk],
    known: list[str | None],
    *,
    final_attempt: bool,
) -> ContextResult:
    """`known` holds contexts reused from the previous index (None where one is needed)."""
    s = get_settings()
    contexts = list(known)
    missing = [i for i, c in enumerate(contexts) if c is None]
    if not missing:
        return ContextResult(contexts, True)
    if await ai.budget_exceeded(tenant_id):
        return ContextResult(
            contexts,
            False,
            f"Context was not written for {len(missing)} chunk(s): the monthly AI token budget is used up. "
            "Reprocess the document once there is budget again.",
        )

    model = context_model()
    ref = llm.ModelRef.parse(model)
    system = llm.profile(ref.provider).system_message([_document(title, document)], cache_ttl="5m")
    totals = {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0}
    declined = 0
    unavailable: Exception | None = None
    gate = asyncio.Semaphore(max(1, s.knowledge_context_concurrency))

    async def one(i: int) -> None:
        nonlocal declined, unavailable
        if unavailable is not None:
            return
        async with gate:
            try:
                text, usage = await _context_for(system, chunks[i].text, ref)
            except Exception as e:
                if llm.is_transient(e):
                    unavailable = e
                    return
                if not llm.is_model_error(e):
                    raise
                log.warning("No context for chunk %s of document %s: %s", i, document_id, e)  # a request it won't take
                declined += 1
                return
        for key, value in usage.items():
            totals[key] += value
        if text:
            contexts[i] = text
        else:
            declined += 1

    try:
        await one(missing[0])  # alone, so it writes the cache the others read
        await asyncio.gather(*(one(i) for i in missing[1:]))
    finally:
        if totals["input"] or totals["output"] or totals["cache_read"] or totals["cache_write"]:
            await ai.record_usage(
                tenant_id,
                purpose=RunPurpose.KNOWLEDGE_CONTEXT,
                provider=ref.provider,
                model=ref.model,
                # Cache reads are billed at a tenth of the input price, so they count a tenth here.
                input_tokens=_billed_input(totals, 1.25),
                output_tokens=totals["output"],
                details=[{"document_id": document_id, "chunks": len(missing), **totals}],
            )

    if unavailable is not None and not final_attempt:
        raise ContextTemporarilyUnavailable(f"Claude could not write chunk contexts: {unavailable}") from unavailable
    still_missing = sum(1 for c in contexts if c is None)
    warning = None
    if still_missing:
        reason = f"Claude was unavailable ({unavailable})" if unavailable else "the model declined"
        warning = f"Context was not written for {still_missing} chunk(s): {reason}."
    return ContextResult(contexts, still_missing == 0, warning)


async def _context_for(system, chunk: str, ref: llm.ModelRef) -> tuple[str | None, dict[str, int]]:
    s = get_settings()
    reply = await llm.complete(
        ref,
        [system, HumanMessage(INSTRUCTIONS.format(chunk=chunk))],
        max_tokens=400,
        effort=s.knowledge_context_effort,
        thinking={"type": "disabled"} if ref.provider == "anthropic" else None,
    )
    u = reply.usage
    usage = {"input": u.input, "output": u.output, "cache_read": u.cache_read, "cache_write": u.cache_write}
    if reply.finish == llm.REFUSED:
        return None, usage
    return reply.text[:_MAX_CONTEXT_CHARS] or None, usage


# ---------- Message Batches ----------


async def submit_batch(title: str, document: str, chunks: list[Chunk], indexes: list[int]) -> dict:
    """Start a batch writing contexts for `chunks[i]` for each i in `indexes`. Returns the state to
    keep on the document. The document is cached for an hour, since a batch can run that long."""
    model = llm.ModelRef.parse(context_model()).model
    system = _system(title, document, ttl="1h")
    batch = await ai.claude_client().messages.batches.create(
        requests=[{"custom_id": f"chunk-{i}", "params": _params(system, chunks[i].text, model)} for i in indexes]
    )
    return {
        "id": batch.id,
        "model": model,
        "keys": {f"chunk-{i}": chunk_key(chunks[i].heading_path, chunks[i].text) for i in indexes},
    }


async def batch_ended(state: dict) -> bool:
    batch = await ai.claude_client().messages.batches.retrieve(state["id"])
    return batch.processing_status == "ended"


async def collect_batch(tenant_id: str, document_id: str, state: dict) -> dict[str, str]:
    """Contexts from an ended batch, by chunk key. Failed, expired or declined requests are left
    out (the caller writes those live). Usage is recorded at the batch price (half)."""
    results = ai.claude_client().messages.batches.results(state["id"])
    if inspect.isawaitable(results):
        results = await results
    contexts: dict[str, str] = {}
    totals = {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0}
    failed = 0
    async for entry in results:
        if entry.result.type != "succeeded":
            failed += 1
            continue
        message = entry.result.message
        for key, value in _usage(message.usage).items():
            totals[key] += value
        text = _text(message)
        key = state["keys"].get(entry.custom_id)
        if text and key:
            contexts[key] = text
    if any(totals.values()):
        await ai.record_usage(
            tenant_id,
            purpose=RunPurpose.KNOWLEDGE_CONTEXT,
            provider="anthropic",  # batches are Claude's
            model=state["model"],
            input_tokens=_billed_input(totals, 2.0) // 2,
            output_tokens=totals["output"] // 2,
            details=[{"document_id": document_id, "batch_id": state["id"], "failed": failed, **totals}],
        )
    return contexts
