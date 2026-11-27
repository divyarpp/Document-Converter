"""model.py - the common document model.

Every reader turns its input into a Document. Every semantic exporter
(JSON, XML, Markdown, HTML, text) turns a Document into its output.

Rules:
- Blocks are stored in reading order, with ids b0001, b0002, ...
- Nothing is invented: a field is None when the source did not state it.
- Source text, detected values and user-entered values are kept apart.
"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from . import APP_NAME, APP_VERSION
from .checksums import sha256_of_file

SCHEMA_VERSION = "1.1"


# ---------- Where content came from ----------

@dataclass(kw_only=True)
class SourceRef:
    """Location of a block in the original file.

    origin:     how the content was obtained: "plain-text", "markdown",
                "docx", "pdf-text-layer" or "ocr".
    page:       1-based page number (PDF and images). None for flowing text.
    bbox:       [x0, y0, x1, y1] in PDF points (1/72 inch), measured from
                the page's top-left corner, y increasing downwards. For a
                photo, the picture counts as a page scanned at 300 dpi.
    line_start, line_end: 1-based, inclusive line numbers (TXT, Markdown).
    confidence: OCR confidence from 0 to 1 (1 = certain). None when not OCR.
    """
    origin: str
    page: int | None = None
    bbox: list[float] | None = None
    line_start: int | None = None
    line_end: int | None = None
    confidence: float | None = None


@dataclass(kw_only=True)
class Run:
    """A stretch of text with one formatting.

    superscript/subscript: raised or lowered small text, as in x² or a₂.
    The run's text holds the plain characters ("2"); the block's text
    field shows them as ² or ₂ where Unicode has such a character.
    """
    text: str
    bold: bool = False
    italic: bool = False
    code: bool = False
    link: str | None = None
    superscript: bool = False
    subscript: bool = False


@dataclass(kw_only=True)
class Reference:
    """A mention such as 'Figure 1.2' in the text."""
    label: str                 # exactly as written
    target: str | None = None  # id of the block it points to; None if not found


# ---------- Blocks ----------

@dataclass(kw_only=True)
class Block:
    id: str = ""               # set by Document.add_block
    type: str = "block"
    source: SourceRef


@dataclass(kw_only=True)
class Heading(Block):
    type: str = "heading"
    level: int                 # 1 = top level
    text: str


@dataclass(kw_only=True)
class Paragraph(Block):
    """runs is empty when the source has no formatting (use text)."""
    type: str = "paragraph"
    text: str
    runs: list[Run] = field(default_factory=list)
    style: str | None = None   # e.g. a Word style name, or "raw-html"
    references: list[Reference] = field(default_factory=list)


@dataclass(kw_only=True)
class ListItem:
    text: str
    level: int = 0             # 0 = top level, 1 = nested once, ...
    runs: list[Run] = field(default_factory=list)
    marker: str | None = None  # e.g. "1." or "-", when known


@dataclass(kw_only=True)
class ListBlock(Block):
    """ordered describes the top-level list; each item keeps its own marker."""
    type: str = "list"
    ordered: bool
    start: int | None = None
    items: list[ListItem] = field(default_factory=list)


@dataclass(kw_only=True)
class TableCell:
    """Only the top-left cell of a merged area is listed, with its spans."""
    row: int                   # 0-based
    col: int                   # 0-based
    text: str
    row_span: int = 1
    col_span: int = 1
    header: bool = False


@dataclass(kw_only=True)
class Table(Block):
    """visual_only=True means the table survived only as a picture:
    it is NOT editable, and cells is empty."""
    type: str = "table"
    n_rows: int
    n_cols: int
    header_rows: int = 0
    cells: list[TableCell] = field(default_factory=list)
    caption_id: str | None = None
    visual_only: bool = False
    asset_id: str | None = None


@dataclass(kw_only=True)
class Image(Block):
    """asset_id is None when the picture could not be kept; note then says why.

    role: None for an ordinary picture; "page-scan" for a whole scanned
    page; "drawing" for lines and shapes kept as a picture;
    "drawing-placeholder" where a drawing could not be kept at all;
    "unreadable-area" for handwriting or smudges OCR could not read.
    """
    type: str = "image"
    asset_id: str | None            # None when the image could not be kept
    alt_text: str | None = None     # alternative text written by the author
    caption_id: str | None = None
    label: str | None = None        # e.g. "Figure 1.2", when a caption says so
    original_ref: str | None = None # e.g. the path written in a Markdown file
    note: str | None = None         # DocConv's own remark, never source text
    role: str | None = None


@dataclass(kw_only=True)
class Caption(Block):
    type: str = "caption"
    text: str
    caption_of: str | None = None
    label: str | None = None


@dataclass(kw_only=True)
class Code(Block):
    type: str = "code"
    text: str
    language: str | None = None


@dataclass(kw_only=True)
class Quote(Block):
    type: str = "quote"
    text: str
    runs: list[Run] = field(default_factory=list)


@dataclass(kw_only=True)
class Equation(Block):
    """text: characters as found (not verified mathematics).
    latex: editable form, only when reliably recognised.
    asset_id: a picture of the equation."""
    type: str = "equation"
    text: str | None = None
    latex: str | None = None
    asset_id: str | None = None


# ---------- Metadata ----------

@dataclass(kw_only=True)
class SourceMetadata:
    """What the file's own properties state. Never guessed."""
    title: str | None = None
    author: str | None = None
    subject: str | None = None
    keywords: str | None = None
    created: str | None = None
    modified: str | None = None
    page_count: int | None = None


@dataclass(kw_only=True)
class UserMetadata:
    """Values typed in by the person converting. Never filled automatically."""
    title: str | None = None
    subject: str | None = None
    topic: str | None = None
    class_level: str | None = None
    board: str | None = None
    edition: str | None = None
    notes: str | None = None


@dataclass(kw_only=True)
class DetectedField:
    """A 'Label: value' pair found in the text. Detected, not verified."""
    label: str
    value: str
    block_id: str
    source: SourceRef


@dataclass(kw_only=True)
class Asset:
    id: str
    path: str                  # relative to document.json, always with '/'
    media_type: str            # e.g. "image/png"
    width_px: int | None
    height_px: int | None
    size_bytes: int
    sha256: str


@dataclass(kw_only=True)
class Issue:
    """Something the user should check. code is for programs; message for people."""
    code: str
    message: str
    block_id: str | None = None
    page: int | None = None


@dataclass(kw_only=True)
class Provenance:
    schema_version: str = SCHEMA_VERSION
    converter: str
    converted_at: str          # UTC, ISO 8601
    source_filename: str
    source_format: str
    source_bytes: int
    source_sha256: str
    extractors: dict[str, str] = field(default_factory=dict)  # library -> version


# ---------- The document ----------

@dataclass(kw_only=True)
class Document:
    id: str
    language: str = "en"       # declared: DocConv handles English only
    provenance: Provenance
    source_metadata: SourceMetadata = field(default_factory=SourceMetadata)
    user_metadata: UserMetadata = field(default_factory=UserMetadata)
    detected_fields: list[DetectedField] = field(default_factory=list)
    blocks: list[Block] = field(default_factory=list)
    assets: list[Asset] = field(default_factory=list)
    issues: list[Issue] = field(default_factory=list)

    @classmethod
    def create(cls, source_path: Path, source_format: str,
               extractors: dict[str, str] | None = None) -> Document:
        """Start an empty document for a source file, with full provenance."""
        digest = sha256_of_file(source_path)
        provenance = Provenance(
            converter=f"{APP_NAME} {APP_VERSION}",
            converted_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
            source_filename=source_path.name,
            source_format=source_format,
            source_bytes=source_path.stat().st_size,
            source_sha256=digest,
            extractors=extractors or {},
        )
        return cls(id=f"doc_{digest[:16]}", provenance=provenance)

    def add_block(self, block: Block) -> Block:
        block.id = f"b{len(self.blocks) + 1:04d}"
        self.blocks.append(block)
        return block

    def next_asset_id(self) -> str:
        return f"img_{len(self.assets) + 1:04d}"

    def add_issue(self, code: str, message: str,
                  block_id: str | None = None, page: int | None = None) -> None:
        self.issues.append(Issue(code=code, message=message,
                                 block_id=block_id, page=page))

    def to_dict(self) -> dict:
        return dataclasses.asdict(self)
