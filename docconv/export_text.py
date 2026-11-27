"""export_text.py - writes the document model as plain text (UTF-8).

Plain text keeps every word but no formatting:
- raised and lowered text is shown as x², a₂ where Unicode allows,
  otherwise as x^(n+1) and a_(ij);
- tables are drawn with | between columns, so they can be read in Notepad;
- pictures appear as [Picture: ...] lines, and DocConv's own remarks as
  [DocConv: ...], so neither can be mistaken for the document's words.
"""

import textwrap

from .export_common import (TABLE_PICTURE_NOTE, body_blocks, cell_lines, has_merged_cells,
                            page_furniture, picture_note, runs_of, table_rows)
from .model import (Caption, Code, Document, Equation, Heading, Image, ListBlock,
                    Paragraph, Quote, Table)
from .text_format import plain_text

MAX_COLUMN = 40          # wider cells wrap onto more lines


def document_to_text(document: Document) -> tuple[str, list[str]]:
    """Returns (text, warnings about what plain text cannot show)."""
    parts: list[str] = []
    merged_tables = 0
    headers, footers = page_furniture(document)
    if headers:
        parts.append("\n".join(headers))

    for block in body_blocks(document):
        if isinstance(block, Table) and not block.visual_only and has_merged_cells(block):
            merged_tables += 1
        text = _block(document, block)
        if text.strip():
            parts.append(text)

    if footers:
        parts.append("\n".join(footers))

    warnings = []
    if merged_tables:
        warnings.append(f"{merged_tables} table(s) have merged cells. Plain text cannot "
                        "show merging: each merged value appears once, in its first "
                        "row and column.")
    return "\n\n".join(parts) + "\n", warnings


def _block(document: Document, block) -> str:
    if isinstance(block, Heading):
        return block.text.strip()
    if isinstance(block, (Paragraph, Caption, Quote)):
        text = plain_text(runs_of(block))
        if isinstance(block, Quote):
            return "\n".join(f"> {line}" for line in text.split("\n"))
        return text
    if isinstance(block, ListBlock):
        lines = []
        for item in block.items:
            marker = (item.marker or ("•" if not block.ordered else "")).strip()
            indent = "    " * item.level
            text = plain_text(runs_of(item))
            hang = " " * (len(marker) + 1 if marker else 0)
            text = text.replace("\n", "\n" + indent + hang)
            lines.append(f"{indent}{marker} {text}" if marker else f"{indent}{text}")
        return "\n".join(lines)
    if isinstance(block, Table):
        if block.visual_only or not block.cells:
            return f"[Picture: a table]\n[DocConv: {TABLE_PICTURE_NOTE}]"
        return _table(block)
    if isinstance(block, Image):
        return _picture(document, block)
    if isinstance(block, Code):
        return block.text
    if isinstance(block, Equation):
        text = block.text or ""
        return (f"{text}\n[DocConv: an equation, kept only as plain characters; "
                "check it against the original.]").strip()
    return ""


def _picture(document: Document, block: Image) -> str:
    kept = bool(block.asset_id)
    lines = []
    if kept:
        description = block.alt_text or block.label
        lines.append(f"[Picture: {' '.join(description.split())}]" if description
                     else "[Picture]")
    note = picture_note(block, kept=kept)
    if note:
        lines.append(f"[DocConv: {note}]")
    return "\n".join(lines)


def _table(block) -> str:
    """Columns separated by ' | ', a line under the header rows."""
    grid = [["" for _ in range(block.n_cols)] for _ in range(block.n_rows)]
    for row in table_rows(block):
        for cell in row:
            grid[cell.row][cell.col] = "\n".join(cell_lines(cell.text))

    widths = []
    for col in range(block.n_cols):
        longest = max((len(line) for row in grid for line in row[col].split("\n")),
                      default=0)
        widths.append(max(1, min(longest, MAX_COLUMN)))

    lines = []
    for index, row in enumerate(grid):
        wrapped = [_wrap(value, widths[col]) for col, value in enumerate(row)]
        height = max(len(cell) for cell in wrapped)
        for line_no in range(height):
            pieces = [(cell[line_no] if line_no < len(cell) else "").ljust(widths[col])
                      for col, cell in enumerate(wrapped)]
            lines.append(" | ".join(pieces).rstrip())
        if block.header_rows and index == block.header_rows - 1:
            lines.append("-+-".join("-" * width for width in widths))
    return "\n".join(lines)


def _wrap(value: str, width: int) -> list[str]:
    lines = []
    for line in value.split("\n") or [""]:
        lines.extend(textwrap.wrap(line, width, break_long_words=False,
                                   break_on_hyphens=False) or [""])
    return lines
