"""pdf_to_docx.py - turns a typed PDF into an editable Word file, then checks it.

pdf2docx copies the layout: fonts, columns, real Word tables with merged
cells and shading, and pictures. It cannot read scans, so scanned PDFs
and photos are written from DocConv's own reading instead (export_docx).

After pdf2docx has run, DocConv compares the Word file with its own
reading of the same PDF and warns only where they disagree:

  text      at least 98% of the PDF's letters must be in the Word file
  tables    every row of every table DocConv found must be in a Word
            table, with its values in the same order
  pictures  no picture may be missing

One repair is made to pdf2docx's output: it gives every table row an exact
height, tuned to the PDF's own font measurements. Where Word draws the text
even slightly larger (another font, another computer), the rest of the text
is cut off and hidden. Every row is allowed to grow instead: rows whose text
fits keep their height, and the others grow, so the Word file may run a
little longer than the PDF but never hides text.
"""

import io
import logging
import warnings
from collections import Counter
from contextlib import contextmanager, redirect_stdout
from pathlib import Path

import docx
import pymupdf
from docx.oxml.ns import qn

from .errors import ConversionError
from .model import Document, Image, Table

TEXT_COVERAGE = 0.98

# Warnings from reading the PDF that still matter when the layout is copied.
_STILL_RELEVANT = {"pdf-borderless-table", "pdf-fraction-lines", "pdf-table-page-break",
                   "pdf-unreadable-chars", "pdf-repaired", "text-rupee-lookalike"}


def copy_layout(pdf_path: Path, document: Document, output: Path, progress) -> list[str]:
    """Run pdf2docx, then check its result. Returns the warnings to show."""
    progress(0.8, "Copying the layout into Word…")
    with _quiet():
        try:
            from pdf2docx import Converter
            converter = Converter(str(pdf_path))
            try:
                converter.convert(str(output))
            finally:
                converter.close()
        except Exception as exc:        # pdf2docx raises many kinds of error
            raise ConversionError("The PDF's layout could not be copied into Word "
                                  f"({type(exc).__name__}). Try the JSON package "
                                  "output instead.") from exc

    _let_rows_grow(output)
    progress(0.92, "Checking the Word file against the PDF…")
    messages = [issue.message for issue in document.issues if issue.code in _STILL_RELEVANT]
    codes = {issue.code for issue in document.issues}
    if "pdf-multicolumn" in codes:
        messages.append("Some pages have two or more columns. Check the layout and the "
                        "reading order in the Word file.")
    if "ocr-text-in-pictures" in codes:
        messages.append("Some pictures contain text. In the Word file they stay pictures, "
                        "so that text is not editable.")
    word = docx.Document(str(output))
    messages += _check_text(pdf_path, word)
    messages += _check_tables(document, word)
    messages += _check_pictures(document, word)
    return messages


def _let_rows_grow(path: Path) -> int:
    """Change every 'exact' row height to 'at least'. Returns how many changed."""
    word = docx.Document(str(path))
    changed = 0
    for height in word.element.body.iter(qn("w:trHeight")):
        if height.get(qn("w:hRule")) == "exact":
            height.set(qn("w:hRule"), "atLeast")
            changed += 1
    if changed:
        word.save(str(path))
    return changed


# ---------- Checks ----------

def _check_text(pdf_path: Path, word) -> list[str]:
    with pymupdf.open(pdf_path) as pdf:
        pdf_letters = Counter(ch for page in pdf for ch in page.get_text() if not ch.isspace())
    word_letters = Counter(ch for text in _all_word_text(word) for ch in text
                           if not ch.isspace())
    total = sum(pdf_letters.values())
    if total < 50:
        return []
    kept = sum((pdf_letters & word_letters).values())
    if kept >= TEXT_COVERAGE * total:
        return []
    missing = 100 * (1 - kept / total)
    return [f"About {missing:.0f}% of the PDF's text is missing from the Word file. "
            "Compare the Word file with the original."]


def _check_tables(document: Document, word) -> list[str]:
    word_tables = [_word_rows(table) for table in _all_word_tables(word)]
    messages = []
    for block in document.blocks:
        if not isinstance(block, Table) or not block.cells:
            continue
        rows = _model_rows(block)
        if not rows:
            continue
        best = max((_matching_rows(rows, candidate) for candidate in word_tables), default=0)
        where = f"The table on page {block.source.page}" if block.source.page else "A table"
        if best < 0.5 * len(rows):
            messages.append(f"{where} was not rebuilt as a Word table; its values may be "
                            "plain text or in the wrong cells. Check it carefully.")
        elif best < len(rows):
            messages.append(f"{where}: {len(rows) - best} of {len(rows)} row(s) do not "
                            "match the original in the Word file. Check those rows.")
    return messages


def _check_pictures(document: Document, word) -> list[str]:
    expected = sum(1 for b in document.blocks
                   if isinstance(b, Image) and b.asset_id and b.role is None)
    found = len(word.element.body.xpath(".//a:blip"))
    if found >= expected:
        return []
    return [f"The PDF has {expected} picture(s) but the Word file has {found}. "
            "Some pictures may be missing; check the Word file."]


# ---------- Table helpers ----------

def _norm(text: str) -> str:
    return " ".join((text or "").split())


def _model_rows(table: Table) -> list[dict[int, str]]:
    """Each original row as {column: text}, leaving out empty cells."""
    rows = []
    for r in range(table.n_rows):
        values = {c.col: _norm(c.text) for c in table.cells if c.row == r and _norm(c.text)}
        if values:
            rows.append(values)
    return rows


def _word_rows(table) -> list[list[str]]:
    """Each Word row's non-empty values; a merged cell counts once per row."""
    rows = []
    for row in table.rows:
        values, previous = [], None
        for cell in row.cells:
            if cell._tc is previous:
                continue                     # the same merged cell again
            previous = cell._tc
            text = _norm(cell.text)
            if text:
                values.append(text)
        rows.append(values)
    return rows


def _matching_rows(model_rows: list[dict[int, str]], word_rows: list[list[str]]) -> int:
    """How many original rows appear, in order, as rows of this Word table.

    Two or three original rows may share one Word row (where the PDF drew no
    line between them); their values must then sit in the same columns, in
    the same order.
    """
    matched, row, start = 0, 0, 0
    while row < len(model_rows):
        found = False
        for size in (1, 2, 3):
            group = model_rows[row:row + size]
            if len(group) < size:
                break
            columns = sorted({col for values in group for col in values})
            merged = [" ".join(values[col] for values in group if col in values)
                      for col in columns]
            for index in range(start, len(word_rows)):
                if _in_order(merged, word_rows[index]):
                    matched += size
                    row += size
                    start = index + 1
                    found = True
                    break
            if found:
                break
        if not found:
            row += 1
    return matched


def _in_order(needles: list[str], haystack: list[str]) -> bool:
    """True if every value appears in the Word row, in the same left-to-right order."""
    position = 0
    for needle in needles:
        while position < len(haystack) and haystack[position] != needle:
            position += 1
        if position == len(haystack):
            return False
        position += 1
    return True


def _all_word_tables(word):
    def walk(tables):
        for table in tables:
            yield table
            for row in table.rows:
                for cell in row.cells:
                    yield from walk(cell.tables)
    return list(walk(word.tables))


def _all_word_text(word):
    yield from (t.text or "" for t in word.element.body.iter(qn("w:t")))
    for section in word.sections:
        for part in (section.header, section.footer):
            yield from (t.text or "" for t in part._element.iter(qn("w:t")))


# ---------- Keeping pdf2docx quiet ----------

@contextmanager
def _quiet():
    """pdf2docx prints progress and old-name warnings; the user needs none of them."""
    previous = logging.root.manager.disable
    logging.disable(logging.WARNING)
    with warnings.catch_warnings(), redirect_stdout(io.StringIO()):
        warnings.simplefilter("ignore")
        try:
            yield
        finally:
            logging.disable(previous)


_SCAN_ROLES = {"page-scan"}


def has_scanned_pages(document: Document) -> bool:
    """True if any page was a scan (pdf2docx would keep it only as a picture)."""
    return any(isinstance(b, Image) and b.role in _SCAN_ROLES for b in document.blocks)

