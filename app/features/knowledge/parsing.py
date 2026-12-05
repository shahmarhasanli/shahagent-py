"""Files → ordered structural blocks (headings, paragraphs, list items, table rows).

Every format is reduced to the same `Block` list so one chunker (chunking.py) handles them all and
keeps their structure: headings with levels, table rows labelled with their column headers, and
page numbers where the source has pages (PDF pages, PowerPoint slides).

- Markdown / plain text / JSON: `markdown_blocks` (a port of the BE PlainTextDocumentBlockExtractor)
- CSV: rows labelled "Header: value", so a row still makes sense inside any chunk
- PDF: text per page (pypdf). Pages that are images with almost no text are reported in
  `ParsedDocument.scanned_pages`; ingestion reads those with Claude (ocr.py)
- DOCX (python-docx), XLSX (openpyxl), PPTX (python-pptx), HTML (stdlib parser)

Legacy binary Office formats (.doc, .xls, .ppt) are not supported: save them as the new format.
CPU-bound: call `parse_document` in a thread. ValueError means the file can't be read.
"""

import csv
import io
import json
import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import PurePosixPath

HEADING, PARAGRAPH, LIST_ITEM, TABLE_ROW = "heading", "paragraph", "list_item", "table_row"

MAX_TABLE_ROWS = 50_000
# A PDF page with images and fewer visible characters than this is treated as scanned.
SCANNED_PAGE_TEXT_THRESHOLD = 40
_MAX_HEADING_CHARS = 100


@dataclass(frozen=True)
class Block:
    kind: str
    text: str
    page: int | None = None
    level: int = 0  # 1-6 for headings


@dataclass
class ParsedDocument:
    blocks: list[Block] = field(default_factory=list)
    # 1-based PDF pages that are images without a text layer, for ocr.py.
    scanned_pages: list[int] = field(default_factory=list)


def heading(text: str, level: int, page: int | None = None) -> Block:
    return Block(HEADING, text, page, min(max(level, 1), 6))


def table_row(cells: list[str], page: int | None = None) -> Block:
    return Block(TABLE_ROW, " | ".join(c.strip() for c in cells if c and c.strip()), page)


def labelled_rows(rows: list[list[str]], page: int | None = None) -> list[Block]:
    """First row is the header; later rows become "Header: value | Header: value"."""
    blocks: list[Block] = []
    header: list[str] | None = None
    for row in rows:
        row = [("" if c is None else str(c)).strip() for c in row]
        if not any(row):
            continue
        if header is None:
            header = row
            blocks.append(table_row(row, page))
            continue
        cells = [
            f"{header[i]}: {value}" if i < len(header) and header[i] else value for i, value in enumerate(row) if value
        ]
        blocks.append(table_row(cells, page))
        if len(blocks) > MAX_TABLE_ROWS:
            break
    return blocks


# ---------- supported types ----------

_EXTENSIONS = {
    ".pdf": "pdf",
    ".txt": "text",
    ".text": "text",
    ".md": "text",
    ".markdown": "text",
    ".json": "json",
    ".csv": "csv",
    ".docx": "docx",
    ".xlsx": "xlsx",
    ".pptx": "pptx",
    ".html": "html",
    ".htm": "html",
}
_MIME_TYPES = {
    "application/pdf": "pdf",
    "text/csv": "csv",
    "application/json": "json",
    "text/html": "html",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "docx",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "xlsx",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": "pptx",
}
SUPPORTED_LABEL = "PDF, DOCX, XLSX, PPTX, HTML, TXT, MD, CSV or JSON"


def detect_format(filename: str, mime_type: str) -> str | None:
    """The parser for a file, by extension first (browsers send vague MIME types), then MIME type."""
    fmt = _EXTENSIONS.get(PurePosixPath(filename.lower()).suffix)
    if fmt:
        return fmt
    mime = (mime_type or "").split(";")[0].strip().lower()
    if mime in _MIME_TYPES:
        return _MIME_TYPES[mime]
    return "text" if mime.startswith("text/") else None


def ensure_supported(filename: str, mime_type: str) -> str:
    fmt = detect_format(filename, mime_type)
    if fmt is None:
        raise ValueError(f"Unsupported file type: {filename} ({mime_type}). Use {SUPPORTED_LABEL}.")
    return fmt


def parse_document(filename: str, mime_type: str, data: bytes) -> ParsedDocument:
    fmt = ensure_supported(filename, mime_type)
    if fmt == "pdf":
        return _parse_pdf(data)
    if fmt in ("docx", "xlsx", "pptx"):
        parser = {"docx": _parse_docx, "xlsx": _parse_xlsx, "pptx": _parse_pptx}[fmt]
        try:
            return ParsedDocument(parser(data))
        except ValueError:
            raise
        except Exception as e:  # zipfile.BadZipFile, KeyError, lxml errors: a damaged or mislabelled file
            raise ValueError(f"The {fmt.upper()} file could not be read: {e}") from e
    text = _decode(data)
    if fmt == "csv":
        return ParsedDocument(_parse_csv(text))
    if fmt == "html":
        return ParsedDocument(html_blocks(text))
    if fmt == "json":
        try:  # pretty-print so nested objects become readable lines
            text = json.dumps(json.loads(text), ensure_ascii=False, indent=2)
        except ValueError:
            pass
    return ParsedDocument(markdown_blocks(text))


def _decode(data: bytes) -> str:
    for encoding in ("utf-8-sig", "cp1254"):  # cp1254 = Turkish Windows; covers most AZ/TR legacy files
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


# ---------- Markdown / plain text ----------

_BULLET_RE = re.compile(r"^(?:[-*•–]|\d{1,3}[.)])\s+(.+)$")


def markdown_blocks(text: str | None, page: int | None = None) -> list[Block]:
    """Blank lines separate paragraphs; `#` headings, bullets and `|` table rows are recognised, and
    short Title Case / ALL CAPS lines followed by text count as headings. Markdown table rows are
    labelled with the header row like CSV."""
    blocks: list[Block] = []
    if not text or not text.strip():
        return blocks
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    paragraph: list[str] = []
    table: list[list[str]] = []

    def flush_paragraph() -> None:
        if paragraph:
            blocks.append(Block(PARAGRAPH, " ".join(paragraph), page))
            paragraph.clear()

    def flush_table() -> None:
        if table:
            blocks.extend(labelled_rows(table, page))
            table.clear()

    for i, raw in enumerate(lines):
        line = raw.strip()
        is_table_row = len(line) > 2 and line[0] == "|" and line[-1] == "|"
        if not is_table_row:
            flush_table()
        if not line:
            flush_paragraph()
            continue
        if is_table_row:
            flush_paragraph()
            cells = line.strip("|").split("|")
            if not all(set(c.strip()) <= set("-: ") for c in cells):  # skip the |---|---| separator
                table.append(cells)
            continue
        level = len(line) - len(line.lstrip("#"))
        if 0 < level <= 6 and line[level : level + 1] == " ":
            title = line[level:].strip().rstrip("#").strip()
            if title:
                flush_paragraph()
                blocks.append(heading(title, level, page))
                continue
        bullet = _BULLET_RE.match(line)
        if bullet:
            flush_paragraph()
            blocks.append(Block(LIST_ITEM, bullet.group(1).strip(), page))
            continue
        if not paragraph and _looks_like_plain_heading(line, i, lines):
            blocks.append(heading(line.rstrip(":"), 2, page))
            continue
        paragraph.append(line)
    flush_table()
    flush_paragraph()
    return blocks


def _looks_like_plain_heading(line: str, index: int, lines: list[str]) -> bool:
    if len(line) > _MAX_HEADING_CHARS or line.endswith((".", ",", ";")):
        return False
    if not any(lines[j].strip() for j in range(index + 1, min(index + 3, len(lines)))):
        return False  # a section title is followed by content
    words = line.split()
    if not words or len(words) > 12:
        return False
    if line.endswith(":"):
        return True
    letters = [c for c in line if c.isalpha()]
    if len(letters) < 3:
        return False
    all_caps = all(c.isupper() for c in letters)
    title_case = sum(1 for w in words if w[0].isupper()) >= max(1, -(-len(words) * 7 // 10))
    return all_caps or (title_case and len(words) <= 8 and ". " not in line)


# ---------- CSV ----------


def _parse_csv(text: str) -> list[Block]:
    first_line = text.split("\n", 1)[0]
    delimiter = max((",", ";", "\t"), key=first_line.count)
    return labelled_rows(list(csv.reader(io.StringIO(text), delimiter=delimiter)))


# ---------- PDF ----------


def _parse_pdf(data: bytes) -> ParsedDocument:
    from pypdf import PdfReader
    from pypdf.errors import PyPdfError

    result = ParsedDocument()
    try:
        reader = PdfReader(io.BytesIO(data))
        for number, page in enumerate(reader.pages, start=1):
            text = page.extract_text() or ""
            if len("".join(text.split())) < SCANNED_PAGE_TEXT_THRESHOLD and _has_images(page):
                result.scanned_pages.append(number)
                continue
            result.blocks.extend(markdown_blocks(text, page=number))
    except PyPdfError as e:
        raise ValueError(f"The PDF could not be read: {e}") from e
    return result


def _has_images(page, depth: int = 0) -> bool:
    """Whether a page (or a form it draws, one level down) paints an image."""
    resources = page.get("/Resources")
    xobjects = resources.get_object().get("/XObject") if resources is not None else None
    if xobjects is None:
        return False
    for ref in xobjects.get_object().values():
        obj = ref.get_object()
        subtype = obj.get("/Subtype")
        if subtype == "/Image":
            return True
        if subtype == "/Form" and depth < 1 and _has_images(obj, depth + 1):
            return True
    return False


def pdf_page(data: bytes, number: int) -> bytes:
    """One page of a PDF as its own PDF file (for reading a scanned page with Claude)."""
    from pypdf import PdfReader, PdfWriter

    writer = PdfWriter()
    writer.add_page(PdfReader(io.BytesIO(data)).pages[number - 1])
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


# ---------- DOCX ----------


def _parse_docx(data: bytes) -> list[Block]:
    import docx
    from docx.table import Table

    blocks: list[Block] = []
    document = docx.Document(io.BytesIO(data))
    for item in document.iter_inner_content():
        if isinstance(item, Table):
            rows = [[cell.text for cell in row.cells] for row in item.rows]
            blocks.extend(labelled_rows([_dedupe_merged(r) for r in rows]))
            continue
        text = item.text.strip()
        if not text:
            continue
        style = (item.style.name if item.style is not None else "") or ""
        if style == "Title":
            blocks.append(heading(text, 1))
        elif style.startswith("Heading") and style[7:].strip().isdigit():
            blocks.append(heading(text, int(style[7:])))
        elif style.startswith("List") or item._p.pPr is not None and item._p.pPr.numPr is not None:
            blocks.append(Block(LIST_ITEM, text))
        else:
            blocks.extend(markdown_blocks(text))
    return blocks


def _dedupe_merged(cells: list[str]) -> list[str]:
    """Merged Word cells repeat their text in every grid cell they span; keep one copy."""
    out: list[str] = []
    for cell in cells:
        if not out or cell != out[-1]:
            out.append(cell)
    return out


# ---------- XLSX ----------


def _parse_xlsx(data: bytes) -> list[Block]:
    import openpyxl

    blocks: list[Block] = []
    workbook = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    try:
        for sheet in workbook.worksheets:
            rows = [list(r) for r in sheet.iter_rows(values_only=True, max_row=MAX_TABLE_ROWS)]
            sheet_blocks = labelled_rows(rows)
            if sheet_blocks:
                blocks.append(heading(sheet.title, 1))
                blocks.extend(sheet_blocks)
    finally:
        workbook.close()
    return blocks


# ---------- PPTX ----------


def _parse_pptx(data: bytes) -> list[Block]:
    from pptx import Presentation

    blocks: list[Block] = []
    for number, slide in enumerate(Presentation(io.BytesIO(data)).slides, start=1):
        title_shape = slide.shapes.title
        if title_shape is not None and title_shape.text_frame.text.strip():
            blocks.append(heading(title_shape.text_frame.text.strip(), 1, number))
        for shape in slide.shapes:
            if shape is title_shape:
                continue
            if shape.has_table:
                rows = [[cell.text for cell in row.cells] for row in shape.table.rows]
                blocks.extend(labelled_rows(rows, number))
            elif shape.has_text_frame:
                for paragraph in shape.text_frame.paragraphs:
                    text = "".join(run.text for run in paragraph.runs).strip()
                    if text:
                        blocks.append(Block(LIST_ITEM if paragraph.level > 0 else PARAGRAPH, text, number))
        if slide.has_notes_slide:
            notes = slide.notes_slide.notes_text_frame.text.strip()
            if notes:
                blocks.append(Block(PARAGRAPH, f"Notes: {notes}", number))
    return blocks


# ---------- HTML ----------

_BLOCK_TAGS = {"p", "div", "section", "article", "main", "header", "footer", "blockquote", "pre", "br", "dd", "dt"}
_SKIP_TAGS = {"script", "style", "noscript", "template", "svg", "head", "nav", "form", "button", "iframe"}


class _HtmlExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.blocks: list[Block] = []
        self._text: list[str] = []
        self._kind = PARAGRAPH
        self._level = 0
        self._skip = 0
        self._rows: list[list[str]] = []
        self._row: list[str] | None = None
        self._cell: list[str] | None = None

    def _flush(self) -> None:
        text = " ".join("".join(self._text).split())
        self._text = []
        if text:
            if self._kind == HEADING:
                self.blocks.append(heading(text, self._level))
            else:
                self.blocks.append(Block(self._kind, text))
        self._kind, self._level = PARAGRAPH, 0

    def handle_starttag(self, tag, attrs):
        if tag in _SKIP_TAGS:
            self._skip += 1
        elif self._skip:
            return
        elif tag == "table":
            self._flush()
            self._rows = []
        elif tag == "tr":
            self._row = []
        elif tag in ("td", "th"):
            self._cell = []
        elif self._cell is not None:
            return  # markup inside a table cell stays part of the cell
        elif len(tag) == 2 and tag[0] == "h" and tag[1].isdigit():
            self._flush()
            self._kind, self._level = HEADING, int(tag[1])
        elif tag == "li":
            self._flush()
            self._kind = LIST_ITEM
        elif tag in _BLOCK_TAGS:
            self._flush()

    def handle_endtag(self, tag):
        if tag in _SKIP_TAGS:
            self._skip = max(0, self._skip - 1)
        elif self._skip:
            return
        elif tag in ("td", "th") and self._cell is not None and self._row is not None:
            self._row.append(" ".join("".join(self._cell).split()))
            self._cell = None
        elif tag == "tr" and self._row is not None:
            self._rows.append(self._row)
            self._row = None
        elif tag == "table":
            self.blocks.extend(labelled_rows(self._rows))
            self._rows = []
        elif self._cell is None and (tag in _BLOCK_TAGS or tag == "li" or (len(tag) == 2 and tag[0] == "h")):
            self._flush()

    def handle_data(self, data):
        if self._skip:
            return
        (self._cell if self._cell is not None else self._text).append(data)

    def close(self):
        super().close()
        self._flush()


def html_blocks(text: str) -> list[Block]:
    parser = _HtmlExtractor()
    parser.feed(text)
    parser.close()
    return parser.blocks
