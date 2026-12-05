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
"""

import asyncio
import logging
from dataclasses import dataclass

import anthropic

from app.config import get_settings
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


class ContextTemporarilyUnavailable(Exception):
    """Claude couldn't be reached or was overloaded; the ingestion job should retry later."""


@dataclass
class ContextResult:
    contexts: list[str | None]  # one per chunk, None where none was written
    complete: bool  # every chunk has a context
    warning: str | None = None


def context_model() -> str:
    return get_settings().knowledge_context_model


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
    if len(document) > s.knowledge_context_document_chars:
        document = document[: s.knowledge_context_document_chars] + "\n\n[… the rest of the document is cut]"
    system = [
        {
            "type": "text",
            "text": f"<document title={title!r}>\n{document}\n</document>",
            "cache_control": {"type": "ephemeral"},
        }
    ]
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
                text, usage = await _context_for(system, chunks[i].text, model)
            except (anthropic.APIConnectionError, anthropic.RateLimitError, anthropic.InternalServerError) as e:
                unavailable = e
                return
            except anthropic.APIStatusError as e:  # a request Claude won't take: skip this chunk
                log.warning("No context for chunk %s of document %s: %s", i, document_id, e)
                declined += 1
                return
        for key, value in usage.items():
            totals[key] += value
        if text:
            contexts[i] = text[:_MAX_CONTEXT_CHARS]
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
                model=model,
                # Cache reads are billed at a tenth of the input price, so they count a tenth here.
                input_tokens=totals["input"] + totals["cache_write"] + totals["cache_read"] // 10,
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


async def _context_for(system: list[dict], chunk: str, model: str) -> tuple[str | None, dict[str, int]]:
    s = get_settings()
    response = await ai.claude_client().beta.messages.create(
        model=model,
        max_tokens=400,
        thinking={"type": "disabled"},
        output_config={"effort": s.knowledge_context_effort},
        system=system,
        messages=[{"role": "user", "content": INSTRUCTIONS.format(chunk=chunk)}],
    )
    usage = response.usage
    tokens = {
        "input": getattr(usage, "input_tokens", 0) or 0,
        "output": getattr(usage, "output_tokens", 0) or 0,
        "cache_read": getattr(usage, "cache_read_input_tokens", 0) or 0,
        "cache_write": getattr(usage, "cache_creation_input_tokens", 0) or 0,
    }
    if response.stop_reason == "refusal":
        return None, tokens
    text = " ".join(b.text for b in response.content if getattr(b, "type", None) == "text").strip()
    return text or None, tokens
