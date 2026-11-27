"""reader_pdf.py - reads a PDF into the document model.

Every page is first sorted into one of three kinds:

  text        the page has real, visible text (made by Word, a lab system...)
  scan        the page is only a picture, such as a scanned sheet
  hidden-ocr  the page is a picture with invisible text that another
              program read from it earlier; that text is often wrong

Text pages are read in detail: paragraphs, headings, lists, tables with
merged cells, pictures, and drawings (charts, diagrams) kept as pictures.
Large pictures on text pages are also read by OCR, in case they hold text.

Scan and hidden-ocr pages are read again by OCR (see ocr.py): the old
hidden text is replaced, photographs on the page are cut out as
pictures, and handwritten or unclear areas are kept only as pictures.
Without the OCR program, scan pages are kept as pictures only.

PDFs have no paragraphs or headings, only letters placed on a page, so
structure is rebuilt from positions and font sizes. Anything uncertain
is reported. Positions (bbox) are in PDF points (1/72 inch) from the
page's top-left corner, y increasing downwards.
"""

import logging
import re
import subprocess
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from importlib.metadata import version
from pathlib import Path

import pymupdf
from PIL import Image as PILImage

from . import ocr
from .assets import add_image_bytes
from .errors import ConversionError
from .model import (Document, Heading, Image, ListBlock, ListItem, Paragraph, Run,
                    SourceMetadata, SourceRef, Table, TableCell)
from .symbol_font import is_private_use, symbol_to_unicode
from .text_format import merge_runs, plain_text

# PyMuPDF prints notes meant for programmers in the black window (a suggestion
# to install an extra package; pdf2docx using an old name). Send them to
# Python's log instead, where they are not shown.
pymupdf.set_messages(pylogging=True, pylogging_level=logging.INFO)
if hasattr(pymupdf, "no_recommend_layout"):
    pymupdf.no_recommend_layout()

MAX_PAGES = 300
ORIGIN_TEXT = "pdf-text-layer"
ORIGIN_HIDDEN = "pdf-hidden-ocr"      # invisible text added by an earlier OCR program
ORIGIN_OCR = "ocr"                    # text DocConv read from a picture itself

_TEXT_FLAGS = ((pymupdf.TEXTFLAGS_DICT | pymupdf.TEXT_MEDIABOX_CLIP)
               & ~pymupdf.TEXT_PRESERVE_IMAGES & ~pymupdf.TEXT_PRESERVE_LIGATURES)
_INVISIBLE = 3                        # text render mode 3 draws nothing

_MIN_TEXT_CHARS = 20                  # fewer visible letters: not a text page
_SCAN_COVER = 0.5                     # a picture covering half the page or more
_MIN_PICTURE_PT = 24                  # smaller pictures are bullets or decoration
_MIN_DRAWING_PT = 36                  # smaller drawings are rules, boxes or icons
_RENDER_DPI = 150                     # resolution for drawings copied as pictures
_UNREADABLE_DPI = 200                 # handwriting kept as a picture must stay legible
_OCR_PICTURE_SHARE = 0.15             # pictures this large on text pages are OCR'd
_OCR_PICTURE_WORDS = 8                # ...and count as text if this many words read well
_EDGE = 0.10                          # top and bottom 10% of a page: header, footer
_SMALL_TEXT = 0.85                    # text this much smaller can be raised or lowered
_HEADING_SIZE = 1.15                  # text this much larger than body text is a heading
_COVERAGE = 0.98                      # share of a page's letters that must be kept

_LIST_MARK = re.compile(
    r"^\s*([•◦▪▫●○■□➢►✓✔·]|[-–*](?=\s)|\(?\d{1,3}[.)](?=\s)|\(?[a-z][.)](?=\s)"
    r"|\((?:i{1,3}|iv|vi{0,3}|ix|x)\)(?=\s))\s*")
_ONLY_MARK = re.compile(r"^\s*([•◦▪▫●○■□➢►✓✔·]|\(?\d{1,3}[.)]|\(?[a-z][.)])\s*$")
_CAPTION_LIKE = re.compile(r"^(fig(ure)?\.?|table|chart|plate)\s*\d", re.IGNORECASE)
_PAGE_NUMBER = re.compile(r"^(page\s*)?\d{1,4}(\s*(of|/)\s*\d{1,4})?$", re.IGNORECASE)
_LABEL_VALUE = re.compile(r"^[A-Z][^:]{0,39}:\s*\S")
_TRAILING_SPACE = re.compile(r"[ \t]+\n")

# Characters damaged by being stored in one encoding and read in another,
# common in text added by older OCR programs. Each pattern means exactly
# one character, so the repair is safe.
_MOJIBAKE = {"â€”": "—", "â€“": "–", "â€˜": "‘", "â€™": "’", "â€œ": "“",
             "â€\u009d": "”", "â€¦": "…", "â€¢": "•", "Â°": "°", "Â±": "±",
             "Âµ": "µ", "Â·": "·", "Ã—": "×", "Â½": "½", "Â¼": "¼"}
_MOJIBAKE_PATTERN = re.compile("|".join(re.escape(k) for k in _MOJIBAKE))


def read_pdf_document(path: Path, assets_dir: Path, progress) -> Document:
    try:
        pdf = pymupdf.open(path)
    except Exception:  # PyMuPDF raises several error types for damaged files
        raise ConversionError("This PDF is damaged and could not be opened.")
    with pdf:
        if pdf.needs_pass:
            raise ConversionError(
                "This PDF is protected by a password, so DocConv cannot read it.\n\n"
                "Open it in a PDF reader with the password, print it to a new PDF "
                "with 'Microsoft Print to PDF', and convert that copy.")
        if pdf.page_count == 0:
            raise ConversionError("This PDF has no pages.")
        if pdf.page_count > MAX_PAGES:
            raise ConversionError(f"This PDF has {pdf.page_count} pages. "
                                  f"The limit is {MAX_PAGES}.")

        document = Document.create(path, "pdf",
                                   extractors={"pymupdf": version("pymupdf")})
        document.source_metadata = _source_metadata(pdf)
        read_pdf_pages(pdf, document, assets_dir, progress)
        if getattr(pdf, "is_repaired", False):
            document.add_issue("pdf-repaired", "This PDF was slightly damaged. DocConv "
                               "repaired it while reading; check that nothing is missing.")

    if not document.blocks:
        raise ConversionError("The PDF contains no text or pictures to convert.")
    return document


def read_pdf_pages(pdf, document: Document, assets_dir: Path, progress) -> None:
    """Read every page of an open PDF into the document (also used for photos)."""
    _PdfReader(pdf, document, assets_dir, progress).read()


# ---------- File properties ----------

def _source_metadata(pdf) -> SourceMetadata:
    meta = pdf.metadata or {}

    def text(key):
        value = (meta.get(key) or "").strip()
        return value or None

    return SourceMetadata(title=text("title"), author=text("author"),
                          subject=text("subject"), keywords=text("keywords"),
                          created=_pdf_date(meta.get("creationDate")),
                          modified=_pdf_date(meta.get("modDate")),
                          page_count=pdf.page_count)


_PDF_DATE = re.compile(r"D:(\d{4})(\d{2})?(\d{2})?(\d{2})?(\d{2})?(\d{2})?"
                       r"(?:([Zz+\-])(\d{2})?'?(\d{2})?)?")


def _pdf_date(value: str | None) -> str | None:
    """PDF dates look like D:20240107140700+05'30'. Return ISO 8601."""
    if not value or not value.strip():
        return None
    match = _PDF_DATE.match(value.strip())
    if not match:
        return value.strip()                  # unusual form: keep it exactly as written
    year, month, day, hour, minute, second, sign, tz_hour, tz_min = match.groups()
    try:
        moment = datetime(int(year), int(month or 1), int(day or 1), int(hour or 0),
                          int(minute or 0), int(second or 0))
    except ValueError:
        return value.strip()
    if sign in ("+", "-"):
        offset = timedelta(hours=int(tz_hour or 0), minutes=int(tz_min or 0))
        moment = moment.replace(tzinfo=timezone(offset if sign == "+" else -offset))
    elif sign in ("Z", "z"):
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.isoformat()


# ---------- Working structures ----------

@dataclass
class _Line:
    runs: list[Run]
    text: str
    rect: pymupdf.Rect
    size: float
    bold: bool


@dataclass
class _Item:
    """One thing on a page, before it becomes a block."""
    kind: str                          # "text", "table", "picture", "drawing", "scan"
    rect: pymupdf.Rect
    lines: list[_Line] = field(default_factory=list)
    table: object = None               # a PyMuPDF table, for kind "table"
    xref: int = 0                      # the PDF's picture number, for pictures
    role: str | None = None            # "page-header" or "page-footer"
    joined_by_space: bool = False      # join lines with spaces, never line breaks
    origin: str | None = None          # set when it differs from the page's origin
    confidence: float | None = None    # OCR confidence from 0 to 1

    @property
    def text(self) -> str:
        return _join_lines(self.lines, self.joined_by_space)[0] if self.lines else ""

    @property
    def size(self) -> float:
        return max((line.size for line in self.lines), default=0)


@dataclass
class _Page:
    number: int
    kind: str
    origin: str
    height: float
    items: list[_Item]
    expected_chars: int = 0


class _PdfReader:
    def __init__(self, pdf, document: Document, assets_dir: Path, progress) -> None:
        self.pdf = pdf
        self.document = document
        self.assets_dir = assets_dir
        self.progress = progress
        self.seen_pictures: set[int] = set()
        self.current_list: ListBlock | None = None
        self.counts = Counter()
        self.pages_with: dict[str, list[int]] = defaultdict(list)
        self.number_examples: list[str] = []
        self._engine: ocr.OcrEngine | None = None
        self._engine_checked = False

    def engine(self) -> ocr.OcrEngine | None:
        """The OCR program, looked for only once and only when needed."""
        if not self._engine_checked:
            self._engine_checked = True
            self._engine = ocr.get_engine()
            if self._engine:
                self.document.provenance.extractors["tesseract"] = self._engine.version
        return self._engine

    # ---------- Overall order ----------

    def read(self) -> None:
        pages = []
        total = self.pdf.page_count
        for index in range(total):
            pages.append(self._read_page(self.pdf[index], index + 1))
            self.progress(0.15 + 0.45 * (index + 1) / total,
                          f"Reading page {index + 1} of {total}…")

        self._mark_headers_footers(pages)
        body_size = _body_font_size(pages)
        heading_levels = _heading_levels(pages, body_size)

        for index, page in enumerate(pages):
            self._emit_page(page, body_size, heading_levels)
            self.progress(0.6 + 0.15 * (index + 1) / total, "Building the document…")

        self._check_tables_across_pages(pages)
        self._report()

    # ---------- Reading one page ----------

    def _read_page(self, page, number: int) -> _Page:
        kind, picture_xref, picture_rect = _classify(page)
        if kind in ("scan", "hidden-ocr"):
            engine = self.engine()
            if engine is None:
                self.pages_with["no-ocr"].append(number)
            else:
                try:
                    return self._ocr_page(page, number, kind, picture_xref, picture_rect,
                                          engine)
                except (OSError, subprocess.SubprocessError):
                    self.pages_with["ocr-failed"].append(number)
        if kind == "scan":
            self.pages_with["scan"].append(number)
            return _Page(number, kind, ORIGIN_TEXT, page.rect.height,
                         [_Item("scan", picture_rect or page.rect, xref=picture_xref)])

        origin = ORIGIN_HIDDEN if kind == "hidden-ocr" else ORIGIN_TEXT
        if kind == "hidden-ocr":
            self.pages_with["hidden-ocr"].append(number)

        blocks = page.get_text("dict", flags=_TEXT_FLAGS)["blocks"]
        tables = [] if kind == "hidden-ocr" else _find_tables(page)
        table_rects = [pymupdf.Rect(t.bbox) for t in tables]

        lines: list[tuple[int, _Line]] = []     # (text block number, line)
        all_spans = []
        for number_in_page, block in enumerate(blocks):
            if block.get("type") != 0:
                continue
            for raw_line in block["lines"]:
                all_spans.extend(raw_line["spans"])
                if _inside_any(pymupdf.Rect(raw_line["bbox"]), table_rects):
                    continue
                line = self._line(raw_line, number)
                if line:
                    lines.append((number_in_page, line))

        items = _paragraphs(lines)
        self._count_fraction_bars(page, [line for _, line in lines])
        columns = _looks_multicolumn(items, page.rect)
        if columns:
            self.pages_with["multicolumn"].append(number)
        if _looks_like_borderless_table(items):
            self.pages_with["borderless"].append(number)

        others = [_Item("table", pymupdf.Rect(t.bbox), table=t) for t in tables]
        if kind == "hidden-ocr":
            self.seen_pictures.add(picture_xref)
            others.append(_Item("scan", picture_rect or page.rect, xref=picture_xref))
            pictures = self._pictures(page, table_rects)   # pictures pasted on top
            others += pictures
            items, dropped = _drop_text_on_pictures(items, [p.rect for p in pictures])
            self.counts["junk"] += dropped
        else:
            pictures = self._pictures(page, table_rects)
            others += pictures
            text_rects = [line.rect for _, line in lines]
            others += _drawings(page, table_rects, [i.rect for i in others], text_rects)
            items += self._ocr_pictures(page, number, pictures)
        expected = _count_chars(page.get_text(flags=_TEXT_FLAGS))
        if kind == "hidden-ocr":
            for item in items:
                item.joined_by_space = True    # the hidden text holds one word per line
            expected = sum(_count_chars(item.text) for item in items)
        result = _Page(number, kind, origin, page.rect.height,
                       _reading_order(items + others, page.rect, columns),
                       expected_chars=expected)
        self._remember_table_spans(tables, all_spans)
        return result

    def _ocr_page(self, page, number: int, kind: str, xref: int, scan_rect,
                  engine: ocr.OcrEngine) -> _Page:
        """Read a scanned page with OCR, replacing any old hidden text."""
        self.pages_with["ocr"].append(number)
        if kind == "hidden-ocr":
            self.pages_with["hidden-replaced"].append(number)
        if xref:
            self.seen_pictures.add(xref)
        pictures = self._pictures(page, [])          # photographs pasted on the scan
        zoom = ocr.DPI / 72
        image = _render(page, ocr.DPI)
        picture_boxes = [tuple(v * zoom for v in p.rect) for p in pictures]

        words = engine.words(image)
        kept = [w for w in words if not _word_in_boxes(w, picture_boxes)]
        self.counts["ocr-words-in-pictures"] += len(words) - len(kept)

        found = ocr.paragraphs(kept)
        self.counts["ocr-labels-joined"] += ocr.join_labels_to_values(found,
                                                                      ocr.skew_of(kept))
        items = self._ocr_items(found, number, zoom, paper=ocr.PaperCheck(image))
        crops = [_Item("crop", pymupdf.Rect(*(v / zoom for v in box)))
                 for box in ocr.figure_regions(image, kept, picture_boxes)]
        # Words OCR "read" inside a photograph are misreadings of the photograph.
        inside = [i for i in items if _inside_any(i.rect, [c.rect for c in crops])]
        self.counts["ocr-words-in-pictures"] += sum(len(i.text.split()) for i in inside)
        items = [i for i in items if i not in inside]
        texts = [item for item in items if item.kind == "text"]
        columns = _looks_multicolumn(texts, page.rect)
        if columns:
            self.pages_with["multicolumn"].append(number)
        if _looks_like_borderless_table(texts):
            self.pages_with["borderless"].append(number)
        scan = _Item("scan", scan_rect or page.rect, xref=xref)   # the page picture leads
        return _Page(number, "ocr", ORIGIN_OCR, page.rect.height,
                     [scan] + _reading_order(items + pictures + crops, page.rect, columns))

    def _ocr_pictures(self, page, number: int, pictures: list[_Item]) -> list[_Item]:
        """Read large pictures on a text page, in case they are photos of text."""
        page_area = page.rect.get_area()
        large = [p for p in pictures if p.rect.get_area() >= _OCR_PICTURE_SHARE * page_area]
        engine = self.engine() if large else None
        if engine is None:
            return []
        zoom = ocr.DPI / 72
        found: list[_Item] = []
        for picture in large:
            try:
                words = engine.words(_render(page, ocr.DPI, clip=picture.rect))
            except (OSError, subprocess.SubprocessError):
                continue
            if sum(1 for w in words if w.conf >= 60) < _OCR_PICTURE_WORDS:
                continue                       # a photograph, not a picture of text
            found += self._ocr_items(ocr.paragraphs(words), number, zoom,
                                     offset=(picture.rect.x0, picture.rect.y0),
                                     keep_unreadable=False)
        if found:
            self.pages_with["ocr-in-pictures"].append(number)
        return found

    def _ocr_items(self, paragraphs, number: int, zoom: float,
                   offset: tuple[float, float] = (0.0, 0.0),
                   keep_unreadable: bool = True,
                   paper: "ocr.PaperCheck | None" = None) -> list[_Item]:
        """Turn OCR paragraphs into page items: text, or unreadable areas.

        Unreadable "text" found on the background around a photographed
        sheet (a table cloth, a desk) is not part of the document: dropped.
        """
        dx, dy = offset

        def rect_of(box):
            return pymupdf.Rect(dx + box[0] / zoom, dy + box[1] / zoom,
                                dx + box[2] / zoom, dy + box[3] / zoom)

        items = []
        for paragraph in paragraphs:
            text = ocr.paragraph_text(paragraph)
            if paragraph.unreadable:
                if paper is not None and not paper.on_paper(paragraph.box):
                    continue                   # the background around the sheet
                if keep_unreadable and sum(ch.isalnum() for ch in text) >= 3:
                    self.counts["ocr-unreadable"] += 1
                    self.pages_with["ocr-unreadable"].append(number)
                    items.append(_Item("unreadable", rect_of(paragraph.box)))
                continue                       # specks, smudges, or guessed text
            lines = [_Line(runs=[Run(text=line.text)], text=line.text,
                           rect=rect_of(line.box), size=line.height / zoom, bold=False)
                     for line in paragraph.lines]
            items.append(_Item("text", rect_of(paragraph.box), lines=lines,
                               origin=ORIGIN_OCR,
                               confidence=round(paragraph.confidence / 100, 2)))
            if paragraph.confidence < ocr.GOOD:
                self.counts["ocr-doubtful"] += 1
                self.pages_with["ocr-doubtful"].append(number)
            numbers = paragraph.doubtful_numbers
            self.counts["ocr-numbers"] += len(numbers)
            for value in numbers:
                if value not in self.number_examples and len(self.number_examples) < 3:
                    self.number_examples.append(value)
        return items

    def _line(self, raw_line, page_number: int) -> _Line | None:
        spans = [s for s in raw_line["spans"] if s["text"]]
        if not spans:
            return None
        main = max(spans, key=lambda s: len(s["text"].strip()) * s["size"])
        main_size, baseline = main["size"], main["origin"][1]

        runs: list[Run] = []
        previous = None
        for span in spans:
            text = self._clean(span, page_number)
            if previous is not None:
                gap = span["bbox"][0] - previous["bbox"][2]
                joined = runs[-1].text if runs else ""
                if gap > 2 * main_size:
                    text = "\t" + text.lstrip()       # a wide gap, as between columns
                elif gap > 0.25 * main_size and not joined.endswith(" ") \
                        and not text.startswith(" "):
                    text = " " + text
            run = Run(text=text, bold=_is_bold(span), italic=_is_italic(span))
            small = span["size"] <= _SMALL_TEXT * main_size
            shift = baseline - span["origin"][1]           # positive: raised
            if small and text.strip() and (span["flags"] & pymupdf.TEXT_FONT_SUPERSCRIPT
                                           or shift > 0.2 * main_size):
                run.superscript = True
                self.counts["raised"] += 1
            elif small and text.strip() and shift < -0.15 * main_size \
                    and runs and runs[-1].text[-1:].isalpha():
                run.subscript = True
                self.counts["lowered"] += 1
            runs.append(run)
            previous = span

        runs = merge_runs(runs)
        text = plain_text(runs)
        if not text:
            return None
        bold = all(_is_bold(s) for s in spans if s["text"].strip())
        return _Line(runs, text, pymupdf.Rect(raw_line["bbox"]), main_size, bold)

    def _clean(self, span, page_number: int) -> str:
        """Fix Symbol-font and wrongly encoded characters; mark codes no one can read."""
        text, repaired = _MOJIBAKE_PATTERN.subn(lambda m: _MOJIBAKE[m.group(0)],
                                                span["text"])
        self.counts["mojibake"] += repaired
        symbol = "symbol" in span["font"].lower()
        out = []
        for ch in text:
            if is_private_use(ch):
                mapped = symbol_to_unicode(ch) if symbol else None
                if mapped is None:
                    out.append("�")
                    self.counts["unreadable"] += 1
                    self.pages_with["unreadable"].append(page_number)
                    continue
                ch = mapped
            elif ch == "�":
                self.counts["unreadable"] += 1
                self.pages_with["unreadable"].append(page_number)
            elif ord(ch) < 32 and ch not in "\t\n":
                continue
            out.append(ch)
        return "".join(out)

    def _pictures(self, page, table_rects) -> list[_Item]:
        items = []
        for info in page.get_image_info(xrefs=True):
            rect = pymupdf.Rect(info["bbox"]) & page.rect
            if rect.is_empty or min(rect.width, rect.height) < _MIN_PICTURE_PT:
                continue
            xref = info.get("xref", 0)
            if xref and xref in self.seen_pictures:
                continue                      # the same logo on every page: keep once
            if xref:
                self.seen_pictures.add(xref)
            items.append(_Item("picture", rect, xref=xref))
        return items

    def _count_fraction_bars(self, page, lines: list[_Line]) -> None:
        """Short horizontal lines with text just above and below are fraction bars."""
        for path in page.get_drawings():
            rect = pymupdf.Rect(path["rect"])
            if not (3 <= rect.width <= 80 and rect.height <= 1.5):
                continue
            above = any(abs(line.rect.y1 - rect.y0) < 6 and _overlaps_x(line.rect, rect)
                        for line in lines)
            below = any(abs(line.rect.y0 - rect.y1) < 6 and _overlaps_x(line.rect, rect)
                        for line in lines)
            if above and below:
                self.counts["fraction"] += 1

    def _remember_table_spans(self, tables, spans) -> None:
        """Keep the text spans so table header rows can be judged by boldness."""
        for table in tables:
            table.docconv_spans = [s for s in spans
                                   if pymupdf.Rect(s["bbox"]).intersects(table.bbox)]

    # ---------- Headers and footers ----------

    def _mark_headers_footers(self, pages: list[_Page]) -> None:
        """Text repeated at the top or bottom of many pages is a header or footer."""
        counts: Counter = Counter()
        candidates = []
        for page in pages:
            seen = set()
            for item in page.items:
                if item.kind != "text":
                    continue
                if item.rect.y1 < _EDGE * page.height:
                    role = "page-header"
                elif item.rect.y0 > (1 - _EDGE) * page.height:
                    role = "page-footer"
                else:
                    continue
                key = (role, re.sub(r"\d+", "#", item.text.lower().strip()))
                candidates.append((item, key))
                if key not in seen:
                    seen.add(key)
                    counts[key] += 1
        needed = max(2, len(pages) // 2)
        for item, key in candidates:
            if counts[key] >= needed or _PAGE_NUMBER.match(item.text.strip()):
                item.role = key[0]

    # ---------- Building blocks ----------

    def _emit_page(self, page: _Page, body_size: float, heading_levels: dict) -> None:
        for item in page.items:
            source = SourceRef(origin=item.origin or page.origin, page=page.number,
                               bbox=[round(v, 1) for v in item.rect],
                               confidence=item.confidence)
            if item.kind == "text":
                self._emit_text(item, source, body_size, heading_levels)
            elif item.kind == "table":
                self.current_list = None
                self.document.add_block(_table_block(item.table, source))
            elif item.kind in ("picture", "drawing", "scan", "crop", "unreadable"):
                self.current_list = None
                self._emit_picture(page, item, source)

    def _emit_text(self, item: _Item, source: SourceRef, body_size: float,
                   heading_levels: dict) -> None:
        text, runs = _join_lines(item.lines, item.joined_by_space)
        if item.role:                          # headers and footers do not end a list
            self.document.add_block(Paragraph(source=source, text=text, runs=runs,
                                              style=item.role))
            return
        level = _heading_level(item, body_size, heading_levels)
        if level is not None:
            self.current_list = None
            self.document.add_block(Heading(source=source, level=level, text=text))
            return
        marker = _LIST_MARK.match(text)
        if marker:
            self._add_list_item(item, marker, text, runs, source)
            return
        self.current_list = None
        self.document.add_block(Paragraph(source=source, text=text, runs=runs))

    def _add_list_item(self, item: _Item, marker, text: str, runs, source) -> None:
        symbol = marker.group(1)
        ordered = bool(re.match(r"\(?[\dA-Za-z]", symbol)) and symbol not in "-–*"
        if self.current_list is None:
            self.current_list = ListBlock(source=source, ordered=ordered)
            self.current_list.docconv_left = item.rect.x0
            self.document.add_block(self.current_list)
        left = getattr(self.current_list, "docconv_left", item.rect.x0)
        level = max(0, min(4, round((item.rect.x0 - left) / 18)))
        body = text[marker.end():]
        self.current_list.items.append(ListItem(text=body, level=level,
                                                runs=_strip_marker(runs, marker.end()),
                                                marker=symbol))

    def _emit_picture(self, page: _Page, item: _Item, source: SourceRef) -> None:
        pdf_page = self.pdf[page.number - 1]
        name = f"page{page.number}"
        note = None
        asset_id = None
        data = (_embedded_picture(self.pdf, item.xref)
                if item.kind in ("picture", "scan") else None)
        if data is None:
            # Copy the area as it looks on the page instead.
            dpi = _UNREADABLE_DPI if item.kind == "unreadable" else _RENDER_DPI
            pixmap = pdf_page.get_pixmap(clip=item.rect, dpi=dpi)
            data = pixmap.tobytes("png")
            if item.kind == "picture":
                note = ("This picture was copied as it looks on the page, so it may "
                        "include text or lines drawn over it.")
        if item.kind == "drawing":
            note = "A drawing on the page (such as a chart or diagram), kept as a picture."
        elif item.kind == "crop":
            note = "A picture cut out of the scanned page."
        elif item.kind == "unreadable":
            note = ("This area looks handwritten or is too unclear to read. It was kept "
                    "as a picture only; its text is not in the output.")
        elif item.kind == "scan":
            if page.kind == "ocr":
                note = f"Scan of page {page.number}. Its text was read by OCR."
            elif page.kind == "hidden-ocr":
                note = f"Scan of page {page.number}."
            else:
                note = (f"Page {page.number} is a scanned picture. Its text is not in "
                        "this output; see the picture.")
        try:
            asset_id = add_image_bytes(self.document, data, self.assets_dir, name).id
        except ConversionError as exc:
            note = str(exc)
        role = {"scan": "page-scan", "drawing": "drawing",
                "unreadable": "unreadable-area"}.get(item.kind)
        self.document.add_block(Image(source=source, asset_id=asset_id, note=note,
                                      role=role))

    # ---------- Checks across pages ----------

    def _check_tables_across_pages(self, pages: list[_Page]) -> None:
        for page, following in zip(pages, pages[1:]):
            last = [i for i in page.items if not i.role]
            first = [i for i in following.items if not i.role]
            if (last and first and last[-1].kind == "table" and first[0].kind == "table"
                    and last[-1].table.col_count == first[0].table.col_count):
                self.pages_with["split-table"].append(page.number)

        for page in pages:
            if page.kind in ("scan", "ocr") or page.expected_chars < 50:
                continue
            kept = sum(_count_chars(item.text) for item in page.items if item.kind == "text")
            kept += sum(_count_chars(cell or "") for item in page.items
                        if item.kind == "table" for row in item.table.extract()
                        for cell in row)
            if kept < _COVERAGE * page.expected_chars:
                missing = 100 * (1 - kept / page.expected_chars)
                self.document.add_issue(
                    "pdf-text-coverage", f"Page {page.number}: about {missing:.0f}% of "
                    "the text could not be placed in the output. Compare this page "
                    "with the original.", page=page.number)

    def _report(self) -> None:
        add = self.document.add_issue
        pages = {key: sorted(set(value)) for key, value in self.pages_with.items()}
        c = self.counts
        self._report_ocr(pages)
        photo = self.document.provenance.source_format == "image"
        if pages.get("scan") and not photo:       # for a photo, "ocr-missing" says it all
            add("pdf-scanned-pages", f"Scanned pages with no text: {_pages(pages['scan'])}. "
                "They were kept as pictures only, so their words are not in the output "
                "and cannot be searched.")
        if pages.get("hidden-ocr"):
            add("pdf-hidden-ocr", "Scanned pages carrying hidden text that another "
                f"program read from the picture earlier: {_pages(pages['hidden-ocr'])}. "
                "That text was used as it is and often contains reading mistakes; check "
                "it against the page picture.")
        if pages.get("multicolumn"):
            add("pdf-multicolumn", "Pages set in two or more columns: "
                f"{_pages(pages['multicolumn'])}. Each column was read to its end before "
                "the next; check that paragraphs follow on correctly.")
        if pages.get("borderless"):
            where = ("This picture may" if self.document.provenance.source_format == "image"
                     else f"{_page_word(pages['borderless'])} may")
            add("pdf-borderless-table", f"{where} hold a table without borders. Its "
                "columns were kept as text separated by tabs, not as a table; check the "
                "values line up.")
        if pages.get("split-table"):
            add("pdf-table-page-break", f"{len(pages['split-table'])} table(s) seem to "
                "continue onto the next page. Each part was kept as a separate table.")
        if c["raised"]:
            add("pdf-raised-text", f"{c['raised']} small raised piece(s) of text were "
                "treated as superscripts, as in x² or 10³. Some may be footnote marks "
                "or the tops of fractions; check them against the original.")
        if c["lowered"]:
            add("pdf-lowered-text", f"{c['lowered']} small lowered piece(s) of text were "
                "treated as subscripts, as in a₁. Check them against the original.")
        if c["fraction"]:
            add("pdf-fraction-lines", f"{c['fraction']} fraction(s) drawn with a line "
                "were found. They lose their layout: the top and bottom appear as "
                "separate pieces of text. Check every fraction against the original.")
        if c["junk"]:
            add("pdf-hidden-ocr-junk", f"{c['junk']} piece(s) of hidden text lying on "
                "top of photographs in scanned pages were left out. They are usually "
                "reading mistakes made from the photograph itself.")
        if c["mojibake"]:
            add("pdf-repaired-characters", f"{c['mojibake']} character(s) stored in the "
                "wrong encoding were repaired, for example 'â€”' back to '—'.")
        if c["unreadable"]:
            add("pdf-unreadable-chars", f"{c['unreadable']} character(s) could not be "
                f"read and appear as '�' (pages {_pages(pages['unreadable'])}). The "
                "PDF's fonts hide the real letters; check those places.")


    def _where(self, pages: dict, key: str) -> str:
        """' (pages 2, 4)' for PDFs; nothing for a single photo."""
        if self.document.provenance.source_format == "image" or not pages.get(key):
            return ""
        return f" (pages {_pages(pages[key])})"

    def _report_ocr(self, pages: dict) -> None:
        add = self.document.add_issue
        c = self.counts
        photo = self.document.provenance.source_format == "image"
        if pages.get("no-ocr"):
            add("ocr-missing", "The OCR program (Tesseract) was not found on this "
                "computer, so scanned pages could not be read"
                f"{self._where(pages, 'no-ocr')}. They were kept as pictures only.")
        if pages.get("ocr-failed"):
            add("ocr-failed", "OCR stopped with an error, so some scanned pages could "
                f"not be read{self._where(pages, 'ocr-failed')}. They were kept as "
                "pictures only.")
        if pages.get("ocr"):
            what = ("This picture was" if photo else
                    f"{_page_word(pages['ocr'])} {'was' if len(pages['ocr']) == 1 else 'were'}")
            add("ocr-pages", f"{what} read by OCR. OCR can misread letters and numbers; "
                "check names, numbers and doses against the original.")
        if pages.get("hidden-replaced"):
            add("ocr-replaced-hidden-text", f"{_page_word(pages['hidden-replaced'])} "
                "carried old hidden text added by another program. DocConv read it "
                "again with its own OCR and used that instead.")
        if c["ocr-unreadable"]:
            add("ocr-unreadable-areas", f"{c['ocr-unreadable']} area(s) look handwritten "
                f"or are too unclear to read{self._where(pages, 'ocr-unreadable')}. "
                "They were kept as pictures only; their text is not in the output.")
        if c["ocr-doubtful"]:
            add("ocr-low-confidence", f"{c['ocr-doubtful']} passage(s) were read with low "
                f"confidence{self._where(pages, 'ocr-doubtful')}. Check them carefully "
                "against the original.")
        if c["ocr-numbers"]:
            examples = ", ".join(f"'{value}'" for value in self.number_examples)
            add("ocr-uncertain-numbers", f"{c['ocr-numbers']} number(s) were read with "
                f"low confidence, for example {examples}. Check every number and dose "
                "against the original.")
        if pages.get("ocr-in-pictures"):
            add("ocr-text-in-pictures", "Text inside pictures on pages "
                f"{_pages(pages['ocr-in-pictures'])} was read by OCR and placed after "
                "each picture. Check it against the picture.")
        if c["ocr-words-in-pictures"]:
            add("ocr-words-in-photos", f"{c['ocr-words-in-pictures']} word(s) that OCR "
                "found inside photographs on scanned pages were left out; they are "
                "usually misreadings of the photograph itself.")


# ---------- Page kinds ----------

def _classify(page) -> tuple[str, int, pymupdf.Rect | None]:
    """Return (kind, picture xref, picture area) for the page."""
    visible = hidden = 0
    for span in page.get_texttrace():
        count = len(span["chars"])
        if span["type"] == _INVISIBLE or span["opacity"] == 0:
            hidden += count
        else:
            visible += count

    biggest, biggest_xref, biggest_rect = 0.0, 0, None
    page_area = page.rect.get_area() or 1
    for info in page.get_image_info(xrefs=True):
        rect = pymupdf.Rect(info["bbox"]) & page.rect
        share = rect.get_area() / page_area if not rect.is_empty else 0
        if share > biggest:
            biggest, biggest_xref, biggest_rect = share, info.get("xref", 0), rect

    if visible >= _MIN_TEXT_CHARS:
        return "text", 0, None
    if hidden >= _MIN_TEXT_CHARS and biggest >= _SCAN_COVER:
        return "hidden-ocr", biggest_xref, biggest_rect
    if biggest >= _SCAN_COVER:
        return "scan", biggest_xref, biggest_rect
    return "text", 0, None


def _find_tables(page) -> list:
    """Tables drawn with lines. At least two rows and two columns."""
    try:
        found = page.find_tables()
    except Exception:
        return []
    return [t for t in found.tables if t.row_count >= 2 and t.col_count >= 2]


def _drawings(page, table_rects, picture_rects, text_rects) -> list[_Item]:
    """Charts and diagrams drawn with lines, kept as pictures.

    Boxes, frames and shading behind text are layout, not figures: a drawing
    whose area is mostly covered by text is skipped (its text is kept).
    """
    paths = [p for p in page.get_drawings()
             if not _inside_any(pymupdf.Rect(p["rect"]), table_rects, margin=3)]
    if not paths:
        return []
    page_area = page.rect.get_area()
    items = []
    for rect in page.cluster_drawings(drawings=paths):
        if min(rect.width, rect.height) < _MIN_DRAWING_PT or \
                rect.get_area() > 0.8 * page_area:
            continue                          # a rule, an icon, or a page frame
        members = [p for p in paths if rect.intersects(p["rect"])]
        parts = [part for p in members for part in p["items"]]
        curved = any(part[0] == "c" for part in parts)
        filled = any(p.get("fill") for p in members)
        if not (curved or len(parts) >= 6 or (filled and len(parts) >= 3)):
            continue                          # a plain or shaded box around text
        if any((rect & other).get_area() > 0.5 * rect.get_area() for other in picture_rects):
            continue                          # lines drawn over a picture already kept
        text_area = sum((rect & line).get_area() for line in text_rects)
        if text_area > 0.3 * rect.get_area():
            continue                          # a shaded or framed box of text
        items.append(_Item("drawing", rect))
    return items


def _render(page, dpi: int, clip=None) -> PILImage.Image:
    """The page (or part of it) as a picture, for OCR."""
    pixmap = page.get_pixmap(dpi=dpi, clip=clip, alpha=False)
    return PILImage.frombytes("RGB", (pixmap.width, pixmap.height), pixmap.samples)


def _word_in_boxes(word: ocr.Word, boxes) -> bool:
    x, y = word.left + word.width / 2, word.top + word.height / 2
    return any(x0 <= x <= x1 and y0 <= y <= y1 for x0, y0, x1, y1 in boxes)


def _embedded_picture(pdf, xref: int) -> bytes | None:
    """The picture's own bytes, when it is a plain PNG or JPEG without transparency."""
    if not xref:
        return None
    try:
        info = pdf.extract_image(xref)
    except Exception:
        return None
    if not info or info.get("smask") or info.get("ext") not in ("png", "jpeg", "jpg"):
        return None
    return info["image"]


# ---------- Paragraphs, headings and lists ----------

def _paragraphs(lines: list[tuple[int, _Line]]) -> list[_Item]:
    """Group lines into paragraphs: same text block, no big gap, same size."""
    items: list[_Item] = []
    for index, (block_number, line) in enumerate(lines):
        if items:
            prev_block, prev = lines[index - 1]
            current = items[-1]
            gap = line.rect.y0 - prev.rect.y1
            same = (block_number == prev_block
                    and gap < 0.7 * max(prev.size, 1)
                    and abs(line.size - prev.size) <= 0.15 * max(prev.size, 1)
                    and not _LIST_MARK.match(line.text)
                    and not _ONLY_MARK.match(line.text)
                    and not (prev.bold and not line.bold and len(prev.text) < 120))
            if _ONLY_MARK.match(current.text) and abs(line.rect.y0 - prev.rect.y0) < prev.size:
                same = True                   # a bullet set apart from its text
            if same:
                current.lines.append(line)
                current.rect |= line.rect
                continue
        items.append(_Item("text", pymupdf.Rect(line.rect), lines=[line]))
    return items


def _join_lines(lines: list[_Line], by_space: bool = False) -> tuple[str, list[Run]]:
    """Join lines: wrapped lines with a space, deliberately short lines with a break."""
    if not lines:
        return "", []
    right = max(line.rect.x1 for line in lines)
    runs: list[Run] = list(lines[0].runs)
    for prev, line in zip(lines, lines[1:]):
        if by_space or _ONLY_MARK.match(prev.text):
            joiner = " "
        elif prev.rect.x1 < right - 3 * prev.size or (
                _LABEL_VALUE.match(prev.text) and _LABEL_VALUE.match(line.text)):
            joiner = "\n"                     # the line ended early, or a list of fields
        elif prev.text.endswith("-") and line.text[:1].islower():
            joiner = ""                       # a word broken across lines
        else:
            joiner = " "
        if joiner:
            runs.append(Run(text=joiner))
        runs.extend(line.runs)
    runs = merge_runs(runs)
    return _TRAILING_SPACE.sub("\n", plain_text(runs)), runs


def _drop_text_on_pictures(items: list[_Item], picture_rects) -> tuple[list[_Item], int]:
    """Remove hidden text whose middle lies on a photograph pasted on the scan."""
    kept, dropped = [], 0
    for item in items:
        if picture_rects and _inside_any(item.rect, picture_rects):
            dropped += 1
        else:
            kept.append(item)
    return kept, dropped


def _strip_marker(runs: list[Run], length: int) -> list[Run]:
    """Remove the first `length` characters (the list marker) from the runs."""
    out: list[Run] = []
    for run in runs:
        if length <= 0:
            out.append(run)
            continue
        if len(run.text) <= length:
            length -= len(run.text)
            continue
        out.append(Run(text=run.text[length:], bold=run.bold, italic=run.italic,
                       link=run.link, superscript=run.superscript,
                       subscript=run.subscript))
        length = 0
    return out


def _body_font_size(pages: list[_Page]) -> float:
    sizes: Counter = Counter()
    for page in pages:
        for item in page.items:
            for line in item.lines:
                sizes[round(line.size * 2) / 2] += len(line.text)
    return sizes.most_common(1)[0][0] if sizes else 10.0


def _heading_candidate(item: _Item, body_size: float) -> str | None:
    """'size' for large text, 'bold' for short bold lines, else None."""
    text = item.text
    if item.origin == ORIGIN_OCR:
        return None                           # OCR letter sizes are too rough to judge
    if (item.kind != "text" or item.role or not text or len(text) > 200
            or len(item.lines) > 3 or _CAPTION_LIKE.match(text)
            or _PAGE_NUMBER.match(text) or text.replace(".", "").isdigit()):
        return None
    if item.size >= _HEADING_SIZE * body_size:
        return "size"
    if (all(line.bold for line in item.lines) and len(item.lines) <= 2 and len(text) <= 120
            and item.size >= 0.95 * body_size and not text.endswith((".", ","))
            and not _LABEL_VALUE.match(text) and not _LIST_MARK.match(text)):
        return "bold"
    return None


def _heading_levels(pages: list[_Page], body_size: float) -> dict:
    """Largest heading size is level 1, next level 2, and so on (at most 4)."""
    sizes = sorted({round(item.size * 2) / 2 for page in pages for item in page.items
                    if _heading_candidate(item, body_size) == "size"}, reverse=True)
    levels = {size: min(index + 1, 4) for index, size in enumerate(sizes)}
    levels["bold"] = min(len(sizes) + 1, 5)
    return levels


def _heading_level(item: _Item, body_size: float, levels: dict) -> int | None:
    kind = _heading_candidate(item, body_size)
    if kind == "size":
        return levels.get(round(item.size * 2) / 2, 4)
    if kind == "bold":
        return levels["bold"]
    return None


# ---------- Tables ----------

def _table_block(table, source: SourceRef) -> Table:
    rows = table.extract()
    n_rows, n_cols = table.row_count, table.col_count
    left = [None] * n_cols
    for row in table.rows:
        for col, cell in enumerate(row.cells):
            if cell is not None and left[col] is None:
                left[col] = cell[0]
    top = [row.bbox[1] for row in table.rows]

    cells = []
    for r, row in enumerate(table.rows):
        for c, cell in enumerate(row.cells):
            if cell is None:
                continue                      # covered by a merged cell
            col_span = sum(1 for k in range(c, n_cols)
                           if left[k] is not None and left[k] < cell[2] - 1) or 1
            row_span = sum(1 for k in range(r, n_rows) if top[k] < cell[3] - 1) or 1
            text = _clean_cell(rows[r][c] if r < len(rows) and c < len(rows[r]) else "")
            cells.append(TableCell(row=r, col=c, text=text,
                                   row_span=row_span, col_span=col_span))

    header_rows = 1 if _first_row_bold(table) else 0
    for cell in cells:
        cell.header = cell.row < header_rows
    return Table(source=source, n_rows=n_rows, n_cols=n_cols,
                 header_rows=header_rows, cells=cells)


def _clean_cell(text: str | None) -> str:
    text = (text or "").strip()
    return "".join("�" if is_private_use(ch) else ch for ch in text)


def _first_row_bold(table) -> bool:
    if table.row_count < 2:
        return False
    row = pymupdf.Rect(table.rows[0].bbox)
    spans = [s for s in getattr(table, "docconv_spans", [])
             if row.contains(pymupdf.Rect(s["bbox"]).tl + (1, 1)) and s["text"].strip()]
    total = sum(len(s["text"].strip()) for s in spans)
    bold = sum(len(s["text"].strip()) for s in spans if _is_bold(s))
    return total > 0 and bold >= 0.9 * total


# ---------- Layout checks ----------

def _looks_multicolumn(items: list[_Item], page_rect) -> bool:
    middle = page_rect.x0 + page_rect.width / 2
    narrow = [i for i in items if i.rect.width < 0.45 * page_rect.width and len(i.text) > 40]
    left = [i for i in narrow if i.rect.x1 <= middle + 5]
    right = [i for i in narrow if i.rect.x0 >= middle - 5]
    pairs = sum(1 for a in left for b in right
                if min(a.rect.y1, b.rect.y1) - max(a.rect.y0, b.rect.y0)
                > 0.5 * min(a.rect.height, b.rect.height))
    return pairs >= 2


def _looks_like_borderless_table(items: list[_Item]) -> bool:
    """Three or more lines with two wide gaps each look like table rows."""
    rows = sum(1 for item in items for line in item.lines if line.text.count("\t") >= 2)
    return rows >= 3


# ---------- Reading order ----------

def _reading_order(items: list[_Item], page_rect, columns: bool) -> list[_Item]:
    """Order by position: top to bottom, left to right on the same line.

    The order stored inside a PDF often differs from the reading order (a
    footer may be stored first), so positions decide. On pages with
    columns, each column is read to its end before the next. Anything that
    crosses the gap between the columns (a title, a wide table, a chart)
    ends one band of columns and starts the next.
    Header and footer areas come first and last.
    """
    top = [i for i in items if i.rect.y1 < _EDGE * page_rect.height]
    bottom = [i for i in items if i.rect.y0 > (1 - _EDGE) * page_rect.height
              and i not in top]
    middle = [i for i in items if i not in top and i not in bottom]

    def by_lines(group):
        group = sorted(group, key=lambda i: (i.rect.y0, i.rect.x0))
        ordered, line = [], []
        for item in group:                    # items on one line: left to right
            if line and abs(item.rect.y0 - line[0].rect.y0) > 3:
                ordered += sorted(line, key=lambda i: i.rect.x0)
                line = []
            line.append(item)
        return ordered + sorted(line, key=lambda i: i.rect.x0)

    if not columns:
        return by_lines(top) + by_lines(middle) + by_lines(bottom)

    centre = page_rect.x0 + page_rect.width / 2
    ordered, band = [], []

    def finish_band():
        left = [i for i in band if (i.rect.x0 + i.rect.x1) / 2 < centre]
        right = [i for i in band if i not in left]
        ordered.extend(by_lines(left) + by_lines(right))
        band.clear()

    for item in by_lines(middle):
        if item.rect.x0 < centre - 10 and item.rect.x1 > centre + 10:
            finish_band()                     # it crosses the gap between columns
            ordered.append(item)
        else:
            band.append(item)
    finish_band()
    return by_lines(top) + ordered + by_lines(bottom)


# ---------- Small helpers ----------

def _inside_any(rect, areas, margin: float = 0) -> bool:
    centre = pymupdf.Point((rect.x0 + rect.x1) / 2, (rect.y0 + rect.y1) / 2)
    for area in areas:
        area = pymupdf.Rect(area)
        if pymupdf.Rect(area.x0 - margin, area.y0 - margin,
                        area.x1 + margin, area.y1 + margin).contains(centre):
            return True
    return False


def _overlaps_x(a, b) -> bool:
    return min(a.x1, b.x1) - max(a.x0, b.x0) > 0


def _is_bold(span) -> bool:
    font = span["font"].lower()
    return bool(span["flags"] & pymupdf.TEXT_FONT_BOLD) or any(
        word in font for word in ("bold", "black", "heavy", "semibold"))


def _is_italic(span) -> bool:
    font = span["font"].lower()
    return bool(span["flags"] & pymupdf.TEXT_FONT_ITALIC) or "italic" in font \
        or "oblique" in font


def _count_chars(text: str) -> int:
    return sum(1 for ch in text if not ch.isspace())


def _page_word(numbers: list[int]) -> str:
    """'Page 4' or 'Pages 1-3'."""
    return f"{'Page' if len(numbers) == 1 else 'Pages'} {_pages(numbers)}"


def _pages(numbers: list[int]) -> str:
    """Page numbers in short form: '3' or '1-4, 7'."""
    parts, start = [], None
    for index, number in enumerate(numbers):
        if start is None:
            start = number
        if index + 1 == len(numbers) or numbers[index + 1] != number + 1:
            parts.append(str(start) if start == number else f"{start}-{number}")
            start = None
    return ", ".join(parts)
