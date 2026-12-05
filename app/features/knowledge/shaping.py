"""Ranked chunks → the passages the AI reads (a port of the BE KnowledgePassageShaper).

1. Diversity: take the best hits, at most `max_per_document` from one document while others are
   waiting. If that leaves slots empty (a one-document knowledge base), the next best fill them.
2. Continuity: each hit is merged with `neighbors` chunks on either side, and hits of one document
   whose windows touch become one passage. The repeated overlap between chunks is removed.
3. Budget: passages are kept in rank order up to `max_chars`. The one that crosses the line is cut
   at a word boundary if enough of it fits; the rest are dropped.

Pure functions, no I/O.
"""

from dataclasses import dataclass, replace

_MIN_TRUNCATED_CHARS = 200
_MIN_OVERLAP_CHARS = 20
_MAX_OVERLAP_CHARS = 2000


@dataclass(frozen=True)
class Candidate:
    chunk_id: str
    document_id: str
    document_title: str
    chunk_index: int
    text: str
    heading_path: str | None
    page_start: int | None
    page_end: int | None
    score: float


@dataclass(frozen=True)
class Passage:
    document_id: str
    document_title: str
    chunk_index: int  # first chunk of the passage
    chunk_indexes: tuple[int, ...]  # the hits it contains
    text: str
    heading_path: str | None
    page_start: int | None
    page_end: int | None
    score: float  # of its best hit


def select_with_document_cap(ranked: list[Candidate], limit: int, max_per_document: int) -> list[Candidate]:
    if limit <= 0:
        return []
    selected: list[Candidate] = []
    per_document: dict[str, int] = {}
    skipped: list[Candidate] = []
    for candidate in ranked:
        if len(selected) >= limit:
            break
        used = per_document.get(candidate.document_id, 0)
        if max_per_document > 0 and used >= max_per_document:
            skipped.append(candidate)
            continue
        selected.append(candidate)
        per_document[candidate.document_id] = used + 1
    for candidate in skipped:  # cap left slots empty: fill them with the best of the rest
        if len(selected) >= limit:
            break
        selected.append(candidate)
    rank = {c.chunk_id: i for i, c in enumerate(ranked)}
    return sorted(selected, key=lambda c: rank[c.chunk_id])


def neighbor_keys(selected: list[Candidate], neighbors: int) -> set[tuple[str, int]]:
    """(document_id, chunk_index) pairs to load so the passages can be built."""
    have = {(c.document_id, c.chunk_index) for c in selected}
    keys = {
        (c.document_id, i)
        for c in selected
        for i in range(max(0, c.chunk_index - neighbors), c.chunk_index + neighbors + 1)
    }
    return keys - have


def build_passages(
    selected: list[Candidate], available: dict[tuple[str, int], Candidate], neighbors: int
) -> list[Passage]:
    """`available` holds the neighbour chunks (any chunk the window needs; missing ones are skipped)."""
    chunks = dict(available)
    for hit in selected:
        chunks[(hit.document_id, hit.chunk_index)] = hit
    rank = {c.chunk_id: i for i, c in enumerate(selected)}
    window = max(0, neighbors)

    ranked_passages: list[tuple[int, Passage]] = []
    by_document: dict[str, list[Candidate]] = {}
    for hit in selected:
        by_document.setdefault(hit.document_id, []).append(hit)
    for hits in by_document.values():
        hits.sort(key=lambda c: c.chunk_index)
        group = [hits[0]]
        start, end = max(0, hits[0].chunk_index - window), hits[0].chunk_index + window
        for hit in hits[1:]:
            if max(0, hit.chunk_index - window) <= end + 1:  # windows touch: same passage
                group.append(hit)
                end = max(end, hit.chunk_index + window)
                continue
            ranked_passages.append(_passage(group, start, end, chunks, rank))
            group = [hit]
            start, end = max(0, hit.chunk_index - window), hit.chunk_index + window
        ranked_passages.append(_passage(group, start, end, chunks, rank))
    return [p for _, p in sorted(ranked_passages, key=lambda entry: entry[0])]


def apply_budget(passages: list[Passage], max_chars: int) -> list[Passage]:
    if max_chars <= 0:
        return list(passages)
    kept: list[Passage] = []
    used = 0
    for passage in passages:
        remaining = max_chars - used
        if remaining <= 0:
            break
        if len(passage.text) <= remaining:
            kept.append(passage)
            used += len(passage.text)
            continue
        if remaining >= _MIN_TRUNCATED_CHARS or not kept:
            cut = passage.text[:remaining]
            space = cut.rfind(" ")
            if space > remaining // 2:
                cut = cut[:space]
            kept.append(replace(passage, text=cut.rstrip() + " …"))
        break
    return kept


def _passage(
    hits: list[Candidate],
    start: int,
    end: int,
    chunks: dict[tuple[str, int], Candidate],
    rank: dict[str, int],
) -> tuple[int, Passage]:
    document_id = hits[0].document_id
    parts = [chunks[(document_id, i)] for i in range(start, end + 1) if (document_id, i) in chunks]
    text = parts[0].text
    for part in parts[1:]:
        text = join_overlapping(text, part.text)
    best = min(hits, key=lambda c: rank[c.chunk_id])
    pages = [p for part in parts for p in (part.page_start, part.page_end) if p is not None]
    return rank[best.chunk_id], Passage(
        document_id=document_id,
        document_title=best.document_title,
        chunk_index=parts[0].chunk_index,
        chunk_indexes=tuple(h.chunk_index for h in hits),
        text=text,
        heading_path=best.heading_path,
        page_start=min(pages) if pages else None,
        page_end=max(pages) if pages else None,
        score=best.score,
    )


def join_overlapping(first: str, second: str) -> str:
    """Join two consecutive chunks, dropping the sentences the second repeats from the first."""
    longest = min(len(first), len(second), _MAX_OVERLAP_CHARS)
    for size in range(longest, _MIN_OVERLAP_CHARS - 1, -1):
        if first.endswith(second[:size]):
            rest = second[size:].lstrip()
            return f"{first}\n\n{rest}" if rest else first
    return f"{first}\n\n{second}"
