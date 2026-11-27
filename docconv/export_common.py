"""export_common.py - small rules shared by every exporter.

Every output (Word, Markdown, text, web page, XML) must agree on:
- which blocks are page headers and footers, and which of their lines to keep;
- what DocConv says about a picture it kept, cut out or could not keep;
- which links are safe to make clickable;
- which characters a file cannot hold.
"""

import re
from pathlib import Path

from .model import Block, Document, Image, Run, Table, TableCell

FURNITURE = ("page-header", "page-footer")
_PAGE_NUMBER = re.compile(r"^(page\s*)?\d{1,4}(\s*(of|/)\s*\d{1,4})?$", re.IGNORECASE)
_SAFE_SCHEMES = ("http://", "https://", "mailto:")

# Characters XML 1.0 cannot hold (and that mean nothing in a web page either):
# control characters other than tab, line feed and carriage return.
_ILLEGAL = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f￾￿]")
_PAGE_BREAK_CHARS = "\x0b\x0c"     # vertical tab and form feed act as line breaks


def is_furniture(block: Block) -> bool:
    """True for page headers and footers, which repeat on every page."""
    return getattr(block, "style", None) in FURNITURE


def body_blocks(document: Document) -> list[Block]:
    return [block for block in document.blocks if not is_furniture(block)]


def page_furniture(document: Document) -> tuple[list[str], list[str]]:
    """The different header lines and footer lines, each once.

    Page numbers are left out: every output numbers pages its own way, or not at all.
    """
    result = []
    for style in FURNITURE:
        seen: list[str] = []
        for block in document.blocks:
            if getattr(block, "style", None) != style:
                continue
            for line in (getattr(block, "text", "") or "").split("\n"):
                line = line.strip()
                if line and not _PAGE_NUMBER.match(line) and line not in seen:
                    seen.append(line)
        result.append(seen)
    return result[0], result[1]


def picture_note(block: Image, kept: bool) -> str | None:
    """DocConv's remark about a picture, or None when there is nothing to say.

    kept: whether the picture itself is in the output.
    """
    if block.role == "page-scan":
        return block.note or "the original page."
    if block.note:
        return block.note
    if not kept:
        if block.original_ref:
            shown = block.original_ref if len(block.original_ref) <= 80 \
                else block.original_ref[:77] + "..."
            return f"the picture '{shown}' was not included."
        return "a picture here could not be included."
    return None


TABLE_PICTURE_NOTE = "a table kept only as a picture; its cells are not editable."


def runs_of(block) -> list[Run]:
    """A block's formatted runs, or one plain run holding its text."""
    runs = getattr(block, "runs", None)
    if runs:
        return runs
    text = getattr(block, "text", None) or ""
    return [Run(text=text)] if text else []


def safe_link(url: str | None) -> str | None:
    """Only web and e-mail links may be clickable; anything else stays plain text."""
    if not url:
        return None
    url = url.strip()
    if url.lower().startswith(_SAFE_SCHEMES) and not any(ch.isspace() for ch in url):
        return url
    return None


def clean_text(text: str) -> tuple[str, int]:
    """Remove characters a file cannot hold. Returns (text, how many were replaced).

    Vertical tabs and form feeds become line breaks; other control characters
    become the replacement character '�' and are counted.
    """
    if not text:
        return text, 0
    for ch in _PAGE_BREAK_CHARS:
        text = text.replace(ch, "\n")
    count = len(_ILLEGAL.findall(text))
    if count:
        text = _ILLEGAL.sub("�", text)
    return text, count


def table_rows(table: Table) -> list[list[TableCell]]:
    """The cells that start in each row, left to right."""
    rows: list[list[TableCell]] = [[] for _ in range(table.n_rows)]
    for cell in table.cells:
        if 0 <= cell.row < table.n_rows and 0 <= cell.col < table.n_cols:
            rows[cell.row].append(cell)
    for row in rows:
        row.sort(key=lambda cell: cell.col)
    return rows


def cell_lines(text: str) -> list[str]:
    """A table cell's lines, with lines that were only wrapped to fit joined again.

    In a PDF, a long cell is broken into lines to fit the column. A line that
    starts with a small letter continues the line before, so the two are
    joined with a space; other line breaks are kept. No character changes.
    """
    lines: list[str] = []
    for line in (text or "").split("\n"):
        line = line.strip()
        if not line:
            continue
        if lines and line[0].islower():
            lines[-1] = f"{lines[-1]} {line}"
        else:
            lines.append(line)
    return lines


def has_merged_cells(table: Table) -> bool:
    return any(cell.row_span > 1 or cell.col_span > 1 for cell in table.cells)


def asset_file(assets_dir: Path, asset_id: str | None) -> Path | None:
    """The file holding a picture, or None if it is not there."""
    if not asset_id:
        return None
    matches = sorted(assets_dir.glob(f"{asset_id}.*"))
    return matches[0] if matches else None


def asset_path(document: Document, asset_id: str | None) -> str | None:
    """The picture's path relative to the main file, e.g. 'assets/img_0001.png'."""
    for asset in document.assets:
        if asset.id == asset_id:
            return asset.path
    return None


def asset_media_type(document: Document, asset_id: str | None) -> str | None:
    for asset in document.assets:
        if asset.id == asset_id:
            return asset.media_type
    return None
