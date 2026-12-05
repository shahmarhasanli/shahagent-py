"""Blocks → chunks that respect document structure (a port of the BE StructuredChunker).

- A chunk never crosses a heading of the same or a higher level than its section, and overlap
  never leaks across sections.
- Each chunk starts with its heading, so its text describes itself, and records its heading path
  ("Prices › Vaccination") and the pages it spans.
- Whole blocks stay together when they fit. A block larger than a chunk is split at sentence
  boundaries, then at spaces. Table rows and list items are packed line by line.
- The last whole sentence(s) of a chunk are repeated at the start of the next one as overlap.

Sizes are in characters (the BE counts tokens; characters keep this dependency-free).
"""

from dataclasses import dataclass

from app.features.knowledge.parsing import HEADING, LIST_ITEM, TABLE_ROW, Block

MIN_CHUNK_CHARS = 300
MAX_CHUNK_CHARS = 4000
MAX_OVERLAP_CHARS = 800
PATH_SEPARATOR = " › "
_TERMINATORS = ".!?؟。"


@dataclass(frozen=True)
class Chunk:
    text: str
    heading_path: str | None
    page_start: int | None
    page_end: int | None


class _Builder:
    def __init__(self) -> None:
        self.parts: list[str] = []
        self.length = 0
        self.page_start: int | None = None
        self.page_end: int | None = None
        self.has_body = False

    def fits(self, separator: str, text: str, limit: int) -> bool:
        return not self.length or self.length + len(separator) + len(text) <= limit

    def append(self, text: str, page: int | None, separator: str, *, is_heading: bool = False) -> None:
        self.has_body |= not is_heading
        if self.length and separator:
            self.parts.append(separator)
            self.length += len(separator)
        self.parts.append(text)
        self.length += len(text)
        if page is not None:
            self.page_start = page if self.page_start is None else self.page_start
            self.page_end = page if self.page_end is None else max(self.page_end, page)

    def text(self) -> str:
        return "".join(self.parts)


def chunk_blocks(blocks: list[Block], max_chars: int, overlap_chars: int) -> list[Chunk]:
    max_chars = min(max(max_chars, MIN_CHUNK_CHARS), MAX_CHUNK_CHARS)
    overlap_chars = min(max(overlap_chars, 0), MAX_OVERLAP_CHARS, max_chars // 2)

    chunks: list[Chunk] = []
    headings: list[tuple[int, str]] = []
    current = _Builder()
    path_at_start: str | None = None
    pending_overlap = ""

    def flush() -> None:
        nonlocal current, pending_overlap
        if not current.length:
            return
        text = current.text()
        chunks.append(Chunk(text, path_at_start, current.page_start, current.page_end))
        pending_overlap = tail_sentences(text, overlap_chars) if overlap_chars else ""
        current = _Builder()

    for block in blocks:
        text = _normalize(block.text)
        if not text:
            continue

        if block.kind == HEADING:
            # A new section at this level or above closes the running chunk, so sections stay apart.
            if current.length and (not headings or block.level <= headings[-1][0] or current.length > max_chars // 2):
                flush()
                pending_overlap = ""
            while headings and headings[-1][0] >= block.level:
                headings.pop()
            headings.append((block.level, text))
            # While the chunk holds only headings (H1 then H2), the deepest one describes it best.
            if not current.length or not current.has_body:
                path_at_start = heading_path(headings)
            separator = "\n\n" if current.length else ""
            if current.length and not current.fits(separator, text, max_chars):
                flush()
                pending_overlap, separator = "", ""
                path_at_start = heading_path(headings)
            current.append(text[:max_chars], block.page, separator, is_heading=True)
            continue

        separator = "\n" if block.kind in (TABLE_ROW, LIST_ITEM) else "\n\n"
        pieces = (
            [text] if len(text) <= max_chars else split_long_text(text, max_chars - min(overlap_chars, max_chars // 4))
        )
        for piece in pieces:
            if current.length and not current.fits(separator, piece, max_chars):
                flush()
            if not current.length:
                path_at_start = heading_path(headings)
                if pending_overlap and len(pending_overlap) + 2 + len(piece) <= max_chars:
                    current.append(pending_overlap, None, "")
                    current.append(piece, block.page, "\n\n")
                else:
                    current.append(piece, block.page, "")
                pending_overlap = ""
                continue
            current.append(piece, block.page, separator)

    flush()
    return chunks


def heading_path(headings: list[tuple[int, str]]) -> str | None:
    return PATH_SEPARATOR.join(text for _, text in headings) or None


def embedding_text(title: str | None, chunk_heading_path: str | None, text: str) -> str:
    """What the embedding model sees: title and section path first, so a short chunk carries context."""
    head = "\n".join(part for part in ((title or "").strip(), chunk_heading_path or "") if part)
    return f"{head}\n\n{text}" if head else text


def split_sentences(text: str) -> list[str]:
    """Split after a terminator followed by whitespace, and at line breaks."""
    sentences: list[str] = []
    start = 0
    for i, char in enumerate(text):
        if char == "\n" or (char in _TERMINATORS and (i + 1 == len(text) or text[i + 1].isspace())):
            segment = text[start : i + 1].strip()
            if segment:
                sentences.append(segment)
            start = i + 1
    tail = text[start:].strip()
    if tail:
        sentences.append(tail)
    return sentences


def split_long_text(text: str, max_chars: int) -> list[str]:
    """Pieces of at most max_chars: at sentence boundaries, then at spaces, then anywhere."""
    max_chars = max(64, max_chars)
    result: list[str] = []
    buf = ""
    for sentence in split_sentences(text):
        if len(sentence) > max_chars:
            if buf:
                result.append(buf)
                buf = ""
            result.extend(_hard_split(sentence, max_chars))
            continue
        if buf and len(buf) + 1 + len(sentence) > max_chars:
            result.append(buf)
            buf = ""
        buf = f"{buf} {sentence}" if buf else sentence
    if buf:
        result.append(buf)
    return result


def tail_sentences(text: str, max_chars: int) -> str:
    """The last whole sentences of text within max_chars; empty if the last one alone is too long
    or if they would be the whole text."""
    if max_chars <= 0 or not text.strip():
        return ""
    sentences = split_sentences(text)
    tail: list[str] = []
    for sentence in reversed(sentences):
        if len(" ".join([sentence, *tail])) > max_chars:
            break
        tail.insert(0, sentence)
    return "" if not tail or len(tail) == len(sentences) else " ".join(tail)


def _hard_split(text: str, max_chars: int) -> list[str]:
    pieces: list[str] = []
    remaining = text
    while len(remaining) > max_chars:
        end = max_chars
        space = remaining.rfind(" ", 0, end)
        if space > end // 3:
            end = space
        piece = remaining[:end].strip()
        if piece:
            pieces.append(piece)
        remaining = remaining[end:]
    if remaining.strip():
        pieces.append(remaining.strip())
    return pieces


def _normalize(text: str | None) -> str:
    """Collapse runs of spaces, keep single line breaks, trim."""
    if not text or not text.strip():
        return ""
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    return "\n".join(" ".join(line.split()) for line in lines if line.strip())
