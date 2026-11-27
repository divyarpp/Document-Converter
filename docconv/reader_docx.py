"""reader_docx.py - reads a Word (.docx) file into the document model.

The reader walks the XML inside the .docx itself, so content that simple
helpers skip is still found: content controls, tracked insertions,
hyperlinks, text boxes, equations, footnotes and images. Anything DocConv
cannot convert faithfully is reported as an issue; nothing is dropped
silently.

Word documents have no fixed pages, so DOCX source references record only
the origin, not page numbers.
"""

import dataclasses
import re
import zipfile
from importlib.metadata import version
from pathlib import Path

import docx
from docx.enum.style import WD_STYLE_TYPE
from docx.opc.constants import RELATIONSHIP_TYPE as RT
from lxml import etree

from .assets import add_image_bytes
from .errors import ConversionError
from .model import (Caption, Document, Equation, Heading, Image, ListBlock, ListItem,
                    Paragraph, Run, SourceMetadata, SourceRef, Table, TableCell)
from .symbol_font import (SYMBOL_FONT_NAMES, is_private_use, symbol_code_to_unicode,
                          symbol_to_unicode)
from .text_format import merge_runs as _merge_runs
from .text_format import plain_text as _plain

_NS = {
    "w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main",
    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
    "m": "http://schemas.openxmlformats.org/officeDocument/2006/math",
    "mc": "http://schemas.openxmlformats.org/markup-compatibility/2006",
    "v": "urn:schemas-microsoft-com:vml",
    "wp": "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing",
    "wps": "http://schemas.microsoft.com/office/word/2010/wordprocessingShape",
    "wpg": "http://schemas.microsoft.com/office/word/2010/wordprocessingGroup",
}
W, A, R, M, MC, V, WP, WPS, WPG = (
    "{%s}" % _NS[k] for k in ("w", "a", "r", "m", "mc", "v", "wp", "wps", "wpg"))

ORIGIN = "docx"
MAX_UNPACKED_BYTES = 500 * 1024 * 1024
_SAFE_PARSER = etree.XMLParser(resolve_entities=False, no_network=True)

# Content under these elements belongs elsewhere (a text box, a deleted
# revision, a duplicate fallback copy, an equation, or another paragraph).
_TEXT_BLOCKERS = frozenset({W + "txbxContent", MC + "Fallback", W + "del",
                            W + "moveFrom", W + "p", M + "oMath"})

# Old-style (VML) drawing shapes, and the parts that make a VML shape a
# picture or a text box rather than a drawing.
_VML_SHAPES = frozenset({V + "line", V + "polyline", V + "shape", V + "rect",
                         V + "roundrect", V + "oval", V + "arc", V + "curve"})
_VML_NOT_DRAWING = frozenset({V + "imagedata", V + "textbox"})

_HEADING_NAME = re.compile(r"^heading\s*(\d)$", re.IGNORECASE)
_LIST_STYLE = re.compile(r"^list (bullet|number)(?:\s*(\d))?$", re.IGNORECASE)
_CAPTION_LABEL = re.compile(
    r"^((?:figure|fig\.|table|chart|diagram|image)\s*[\dA-Z][\w.\-]*)", re.IGNORECASE)
_RELIABLE_FORMATS = {"decimal", "decimalZero", "lowerLetter", "upperLetter",
                     "lowerRoman", "upperRoman", "bullet", "none"}

# Text this much smaller than its neighbour, and raised or lowered by at
# least this many half-points, is treated as a superscript or subscript.
_SMALL_TEXT_RATIO = 0.8
_MIN_SHIFT = 2
_MAX_SHIFTED_CHARS = 6

# Drawn shapes thinner than this are lines; short lines are usually the
# bars of fractions (a over b), long ones are decorative rules.
_EMU_PER_INCH = 914400
_THIN_LINE = _EMU_PER_INCH // 50          # 0.02 inch
_SHORT_LINE = _EMU_PER_INCH * 3 // 2      # 1.5 inches


def read_docx_document(path: Path, assets_dir: Path, progress) -> Document:
    _check_package(path)
    try:
        word = docx.Document(str(path))
    except Exception:  # python-docx raises several different errors for bad files
        raise ConversionError("This Word file is damaged or is not a real .docx "
                              "file, so it could not be opened.")

    document = Document.create(path, "docx",
                               extractors={"python-docx": version("python-docx")})
    document.source_metadata = _source_metadata(word)

    _DocxReader(word, document, assets_dir, progress).read()

    if not document.blocks:
        raise ConversionError("The Word file contains no text or pictures to convert.")
    return document


def _check_package(path: Path) -> None:
    """Refuse damaged files and 'zip bombs' before python-docx opens them."""
    try:
        with zipfile.ZipFile(path) as archive:
            names = set(archive.namelist())
            unpacked = sum(info.file_size for info in archive.infolist())
    except zipfile.BadZipFile:
        raise ConversionError("This Word file is damaged and could not be opened.")
    if "word/document.xml" not in names:
        raise ConversionError("This file is not a Word document, even though its "
                              "name ends in .docx.")
    if unpacked > MAX_UNPACKED_BYTES:
        raise ConversionError("This Word file unpacks to more than 500 MB, "
                              "which is unsafe to open.")


def _source_metadata(word) -> SourceMetadata:
    """The file's own properties (File > Info in Word). Never guessed."""
    try:
        props = word.core_properties

        def text(value):
            value = (value or "").strip()
            return value or None

        def when(value):
            return value.isoformat() if value else None

        return SourceMetadata(title=text(props.title), author=text(props.author),
                              subject=text(props.subject), keywords=text(props.keywords),
                              created=when(props.created), modified=when(props.modified))
    except Exception:
        return SourceMetadata()


@dataclasses.dataclass
class _RawRun:
    """One Word run before merging, with what we need to judge its position."""
    run: Run
    size: int | None          # font size in half-points, when stated
    shift: int                # raised (+) or lowered (-) in half-points
    explicit: bool            # superscript/subscript stated by Word itself


class _DocxReader:
    def __init__(self, word, document: Document, assets_dir: Path, progress) -> None:
        self.word = word
        self.document = document
        self.assets_dir = assets_dir
        self.progress = progress
        self.styles = {style.style_id: style for style in word.styles}
        self.default_style = word.styles.default(WD_STYLE_TYPE.PARAGRAPH)
        self.numbering = _Numbering(word.part)
        self.current_list: ListBlock | None = None
        self.note_numbers: dict[tuple[str, str], int] = {}
        self.counts = dict.fromkeys(
            ("equation", "text_box", "symbol", "hidden", "nested_table", "cell_image",
             "chart", "diagram", "object", "alt_chunk", "unsure_number",
             "lowered_text", "raised_text", "drawing", "fraction_line"), 0)

    # ---------- Overall order ----------

    def read(self) -> None:
        body = self.word.element.body
        self._number_notes(body)
        self._read_headers_footers("header")

        elements = list(_iter_blocks(body))
        for index, element in enumerate(elements):
            self._read_element(element, self.word.part)
            if index % 20 == 0:
                self.progress(0.15 + 0.55 * index / max(len(elements), 1),
                              "Reading the Word document…")

        self._read_notes()
        self._read_headers_footers("footer")
        self._report(body)

    def _read_element(self, element, part) -> None:
        if element.tag == W + "p":
            self._read_paragraph(element, part)
        elif element.tag == W + "tbl":
            self._read_table(element, part)
        elif element.tag == W + "altChunk":
            self.counts["alt_chunk"] += 1

    # ---------- Paragraphs ----------

    def _read_paragraph(self, p, part, style_override: str | None = None) -> None:
        style = self._style_of(p)
        runs = self._runs(p, part)
        text = _plain(runs)
        if text:
            self._add_text_block(p, style, runs, text, style_override)
        else:
            self.current_list = None          # an empty line ends a list
        self._read_images(p, part)
        self._read_equations(p)
        self._read_text_boxes(p, part)

    def _add_text_block(self, p, style, runs, text, style_override) -> None:
        source = SourceRef(origin=ORIGIN)
        if style_override is None:
            level = self._heading_level(p, style)
            if level is not None:
                self.current_list = None
                self.document.add_block(Heading(source=source, level=level, text=text))
                return
            list_props = self._list_props(p, style)
            if list_props is not None:
                self._add_list_item(list_props, runs, text, source)
                return
            if any((s.name or "").lower() == "caption" for s in _style_chain(style)):
                self.current_list = None
                match = _CAPTION_LABEL.match(text)
                label = match.group(1).rstrip(".-") if match else None
                self.document.add_block(Caption(source=source, text=text, label=label))
                return

        self.current_list = None
        name = style.name if style is not None else None
        shown_style = style_override or (name if name not in (None, "Normal") else None)
        self.document.add_block(Paragraph(source=source, text=text, runs=runs,
                                          style=shown_style))

    def _style_of(self, p):
        style_id = _val(p.find(W + "pPr"), "pStyle")
        if style_id:
            return self.styles.get(style_id, self.default_style)
        return self.default_style

    def _heading_level(self, p, style) -> int | None:
        level = _outline_level(p.find(W + "pPr"))
        if level is not None:
            return level
        for s in _style_chain(style):
            name = s.name or ""
            if name.lower() == "title":
                return 1
            match = _HEADING_NAME.match(name)
            if match:
                return int(match.group(1))
            level = _outline_level(s.element.find(W + "pPr"))
            if level is not None:
                return level
        return None

    # ---------- Lists ----------

    def _list_props(self, p, style):
        num_id, ilvl = _numpr(p.find(W + "pPr"))
        if num_id == "0":
            return None                       # numbering explicitly switched off
        if num_id is None:
            for s in _style_chain(style):
                style_num, style_lvl = _numpr(s.element.find(W + "pPr"))
                if style_num is not None:
                    num_id = style_num
                    ilvl = ilvl if ilvl is not None else style_lvl
                    break
        if num_id is not None and num_id != "0":
            return ("numbering", num_id, int(ilvl or 0))
        for s in _style_chain(style):         # "List Bullet 2" etc. without numbering
            match = _LIST_STYLE.match(s.name or "")
            if match:
                return ("style", match.group(1).lower(), int(match.group(2) or 1) - 1)
        return None

    def _add_list_item(self, props, runs, text, source) -> None:
        kind, key, level = props
        if kind == "numbering":
            marker, ordered, reliable = self.numbering.next_marker(key, level)
            if not reliable:
                self.counts["unsure_number"] += 1
        else:
            marker, ordered = None, key == "number"

        if self.current_list is None:
            self.current_list = ListBlock(source=source, ordered=bool(ordered))
            self.document.add_block(self.current_list)
        self.current_list.items.append(ListItem(text=text, level=level, runs=runs,
                                                marker=marker))

    # ---------- Text ----------

    def _runs(self, p, part) -> list[Run]:
        raw: list[_RawRun] = []
        for r in p.iter(W + "r"):
            if not _owned_by(r, p):
                continue
            props = r.find(W + "rPr")
            if _flag(props, "vanish"):
                self.counts["hidden"] += 1
                continue
            text = self._run_text(r, _is_symbol_font(props))
            if not text:
                continue
            align = _val(props, "vertAlign")
            run = Run(text=text, bold=_flag(props, "b"), italic=_flag(props, "i"),
                      link=_link_of(r, p, part),
                      superscript=align == "superscript", subscript=align == "subscript")
            raw.append(_RawRun(run=run, size=_int_val(props, "sz"),
                               shift=_int_val(props, "position") or 0,
                               explicit=align in ("superscript", "subscript")))
        self._mark_shifted_text(raw)
        return _merge_runs([item.run for item in raw])

    def _mark_shifted_text(self, raw: list["_RawRun"]) -> None:
        """Find small text moved up or down instead of formatted as sub/superscript.

        Documents converted from PDF often write a₁ as a small "1" moved
        down, instead of using Word's subscript setting.

        - Small lowered text straight after a letter is marked as a
          subscript (a₁, b₂) and counted, so the user is warned.
        - Small raised text is marked as a superscript (x², 10³) and counted.
          It may instead be the top of a fraction, but marking it raised is
          safer: "10³" kept as plain "103" would read as a wrong number.
        """
        for index, item in enumerate(raw):
            text = item.run.text.strip()
            if item.explicit or item.size is None or not text \
                    or len(text) > _MAX_SHIFTED_CHARS:
                continue
            neighbour = _larger_neighbour(raw, index)
            if neighbour is None or abs(item.shift - neighbour.shift) < _MIN_SHIFT:
                continue
            if item.shift > neighbour.shift:
                item.run.superscript = True
                self.counts["raised_text"] += 1
                continue
            previous = raw[index - 1] if index > 0 else None
            if (previous is neighbour and previous.run.text[-1:].isalpha()
                    and not item.run.text[:1].isspace()):
                item.run.subscript = True
                self.counts["lowered_text"] += 1

    def _run_text(self, r, symbol_font: bool) -> str:
        parts: list[str] = []
        for child in r.iterchildren():
            tag = child.tag
            if tag == W + "t":
                parts.append(self._clean_text(child.text or "", symbol_font))
            elif tag == W + "tab":
                parts.append("\t")
            elif tag in (W + "br", W + "cr"):
                if child.get(W + "type") != "page":     # page breaks are not text
                    parts.append("\n")
            elif tag == W + "noBreakHyphen":
                parts.append("-")
            elif tag == W + "sym":
                parts.append(self._symbol_element(child))
            elif tag in (W + "footnoteReference", W + "endnoteReference"):
                kind = "footnote" if tag == W + "footnoteReference" else "endnote"
                number = self.note_numbers.get((kind, child.get(W + "id")))
                if number is not None:
                    parts.append(f"[{number}]" if kind == "footnote" else f"[E{number}]")
        return "".join(parts)

    def _clean_text(self, text: str, symbol_font: bool) -> str:
        """Translate Symbol-font characters; flag private codes we cannot read."""
        if not symbol_font and not any(is_private_use(ch) for ch in text):
            return text
        out: list[str] = []
        for ch in text:
            mapped = symbol_to_unicode(ch) if (symbol_font or is_private_use(ch)) else ch
            if symbol_font and mapped is not None:
                out.append(mapped)
            elif is_private_use(ch):
                out.append("�")             # a code only its font understands
                self.counts["symbol"] += 1
            else:
                out.append(ch)
        return "".join(out)

    def _symbol_element(self, sym) -> str:
        """<w:sym w:font="Symbol" w:char="F0B9"/> is Word's way of inserting a symbol."""
        font = (sym.get(W + "font") or "").strip().lower()
        if font in SYMBOL_FONT_NAMES:
            mapped = symbol_code_to_unicode(sym.get(W + "char"))
            if mapped is not None:
                return mapped
        self.counts["symbol"] += 1
        return "�"

    # ---------- Images, drawings, equations, text boxes ----------

    def _read_images(self, p, part, find_drawings: bool = True) -> None:
        for element in p.iter(A + "blip", V + "imagedata"):
            if not _owned_by(element, p):
                continue
            if element.tag == A + "blip":
                rid, linked = element.get(R + "embed"), element.get(R + "link")
            else:
                rid, linked = element.get(R + "id"), None

            self.current_list = None
            block = self.document.add_block(Image(source=SourceRef(origin=ORIGIN),
                                                  asset_id=None,
                                                  alt_text=_alt_text(element)))
            if not rid:
                if linked:
                    self.document.add_issue(
                        "image-linked", "A picture is linked to a file outside the "
                        "document instead of being stored in it, so it was not included.",
                        block_id=block.id)
                else:
                    self.document.add_issue("image-missing", "A picture reference is "
                                            "empty, so it was not included.",
                                            block_id=block.id)
                continue
            try:
                image_part = part.related_parts[rid]
            except KeyError:
                self.document.add_issue("image-missing", "A picture is missing from "
                                        "inside the Word file.", block_id=block.id)
                continue

            name = str(image_part.partname).rsplit("/", 1)[-1]
            try:
                block.asset_id = add_image_bytes(self.document, image_part.blob,
                                                 self.assets_dir, name).id
            except ConversionError as exc:
                self.document.add_issue("image-unreadable", str(exc), block_id=block.id)

        for graphic in p.iter(A + "graphicData"):
            if _owned_by(graphic, p):
                uri = graphic.get("uri", "")
                if uri.endswith("/chart"):
                    self.counts["chart"] += 1
                elif uri.endswith("/diagram"):
                    self.counts["diagram"] += 1
        for obj in p.iter(W + "object"):
            if _owned_by(obj, p):
                self.counts["object"] += 1

        if find_drawings:
            self._read_drawings(p)

    def _read_drawings(self, p) -> None:
        """Mark where lines, arrows and graphs drawn with Word's shape tools were.

        DocConv cannot turn drawn shapes into pictures, so it leaves a marked
        place-holder at their position instead of dropping them silently.
        """
        shapes = 0
        for drawing in p.iter(W + "drawing"):
            if not _owned_by(drawing, p) or not _has_drawn_shape(drawing):
                continue
            line = _line_kind(drawing)
            if line == "short":
                self.counts["fraction_line"] += 1   # reported, no place-holder
            elif line is None:
                shapes += 1
            # long thin lines are decorative rules and carry no content
        shapes += sum(1 for pict in p.iter(W + "pict")
                      if _owned_by(pict, p) and _has_drawn_vml(pict))
        if not shapes:
            return
        self.current_list = None
        self.counts["drawing"] += 1
        self.document.add_block(Image(
            source=SourceRef(origin=ORIGIN), asset_id=None, role="drawing-placeholder",
            note=f"{shapes} shape(s) drawn with Word's drawing tools were here, such as "
                 "boxes, arrows or diagrams. DocConv could not convert them; "
                 "see the original."))

    def _read_equations(self, p) -> None:
        for math in p.iter(M + "oMath"):
            if not _owned_by(math, p):
                continue
            text = "".join(t.text or "" for t in math.iter(M + "t")).strip()
            if text:
                self.current_list = None
                self.document.add_block(Equation(source=SourceRef(origin=ORIGIN), text=text))
                self.counts["equation"] += 1

    def _read_text_boxes(self, p, part) -> None:
        for box in p.iter(W + "txbxContent"):
            if not _owned_by(box, p):
                continue
            self.counts["text_box"] += 1
            for element in _iter_blocks(box):
                if element.tag == W + "p":
                    self._read_paragraph(element, part, style_override="text-box")
                elif element.tag == W + "tbl":
                    self._read_table(element, part)

    # ---------- Tables ----------

    def _read_table(self, tbl, part) -> None:
        self.current_list = None
        cells: list[TableCell] = []
        open_merges: dict[int, TableCell] = {}   # column -> cell a vertical merge started in
        extras: list = []                        # cell paragraphs holding pictures or boxes
        header_rows = 0
        still_header = True
        n_cols = 0

        rows = list(_iter_tagged(tbl, W + "tr"))
        for row_index, tr in enumerate(rows):
            row_props = tr.find(W + "trPr")
            col = int(_val(row_props, "gridBefore") or 0)
            is_header = _flag(row_props, "tblHeader")

            for tc in _iter_tagged(tr, W + "tc"):
                cell_props = tc.find(W + "tcPr")
                span = int(_val(cell_props, "gridSpan") or 1)
                vmerge = cell_props.find(W + "vMerge") if cell_props is not None else None
                text = self._cell_text(tc, part, extras)

                continues = (vmerge is not None and
                             vmerge.get(W + "val", "continue") != "restart")
                if continues and col in open_merges:
                    origin = open_merges[col]
                    origin.row_span += 1
                    if text:
                        origin.text = f"{origin.text}\n{text}".strip()
                else:
                    cell = TableCell(row=row_index, col=col, text=text,
                                     col_span=span, header=is_header)
                    cells.append(cell)
                    if vmerge is not None:
                        open_merges[col] = cell
                    else:
                        open_merges.pop(col, None)
                col += span

            col += int(_val(row_props, "gridAfter") or 0)
            n_cols = max(n_cols, col)
            if is_header and still_header:
                header_rows += 1
            else:
                still_header = False

        self.document.add_block(Table(source=SourceRef(origin=ORIGIN), n_rows=len(rows),
                                      n_cols=n_cols, header_rows=header_rows, cells=cells))
        for paragraph in extras:
            before = len(self.document.blocks)
            self._read_images(paragraph, part)
            self.counts["cell_image"] += len(self.document.blocks) - before
            self._read_text_boxes(paragraph, part)

    def _cell_text(self, tc, part, extras: list) -> str:
        lines: list[str] = []
        for element in _iter_blocks(tc):
            if element.tag == W + "p":
                text = _plain(self._runs(element, part))
                maths = ["".join(t.text or "" for t in m.iter(M + "t"))
                         for m in element.iter(M + "oMath") if _owned_by(m, element)]
                if maths:
                    self.counts["equation"] += len(maths)
                    text = " ".join([text, *maths]).strip()
                if text:
                    lines.append(text)
                if any(_owned_by(e, element) for e in
                       element.iter(A + "blip", V + "imagedata", W + "txbxContent",
                                    W + "drawing", W + "pict")):
                    extras.append(element)
            elif element.tag == W + "tbl":
                self.counts["nested_table"] += 1
                inner = [_plain(self._runs(p, part)) for p in element.iter(W + "p")]
                lines.append(" | ".join(t for t in inner if t))
        return "\n".join(lines)

    # ---------- Footnotes and endnotes ----------

    def _number_notes(self, body) -> None:
        counters = {"footnote": 0, "endnote": 0}
        for ref in body.iter(W + "footnoteReference", W + "endnoteReference"):
            kind = "footnote" if ref.tag == W + "footnoteReference" else "endnote"
            key = (kind, ref.get(W + "id"))
            if key not in self.note_numbers:
                counters[kind] += 1
                self.note_numbers[key] = counters[kind]

    def _read_notes(self) -> None:
        for kind, reltype in (("footnote", RT.FOOTNOTES), ("endnote", RT.ENDNOTES)):
            numbers = {nid: n for (k, nid), n in self.note_numbers.items() if k == kind}
            if not numbers:
                continue
            try:
                part = self.word.part.part_related_by(reltype)
                root = etree.fromstring(part.blob, parser=_SAFE_PARSER)
            except Exception:
                self.document.add_issue("docx-notes-unreadable",
                                        f"The document has {kind}s, but they could not be read.")
                continue

            texts: dict[str, str] = {}
            for note in root.findall(W + kind):
                note_id = note.get(W + "id")
                if note_id in numbers:
                    lines = [_plain(self._runs(p, part)) for p in note.iter(W + "p")]
                    texts[note_id] = " ".join(line for line in lines if line)

            prefix = "" if kind == "footnote" else "E"
            self.current_list = None
            for note_id, number in sorted(numbers.items(), key=lambda item: item[1]):
                self.document.add_block(Paragraph(
                    source=SourceRef(origin=ORIGIN),
                    text=f"[{prefix}{number}] {texts.get(note_id, '')}".strip(),
                    style=kind))

    # ---------- Headers and footers ----------

    def _read_headers_footers(self, kind: str) -> None:
        seen_parts: set[str] = set()
        seen_text: set[str] = set()
        even_pages = self.word.settings.odd_and_even_pages_header_footer
        for section in self.word.sections:
            stories = [getattr(section, kind)]
            if section.different_first_page_header_footer:
                stories.append(getattr(section, f"first_page_{kind}"))
            if even_pages:
                stories.append(getattr(section, f"even_page_{kind}"))

            for story in stories:
                if story.is_linked_to_previous:
                    continue
                part_name = str(story.part.partname)
                if part_name in seen_parts:
                    continue
                seen_parts.add(part_name)
                for element in _iter_blocks(story._element):
                    if element.tag != W + "p":
                        continue
                    texts = [_plain(self._runs(element, story.part))]
                    # Headers often hold their words in text boxes.
                    for box in element.iter(W + "txbxContent"):
                        if _owned_by(box, element):
                            texts += [_plain(self._runs(inner, story.part))
                                      for inner in box.iter(W + "p")]
                    for text in texts:
                        if text and text not in seen_text:
                            seen_text.add(text)
                            self.current_list = None
                            self.document.add_block(Paragraph(
                                source=SourceRef(origin=ORIGIN), text=text,
                                style=f"page-{kind}"))
                    # Decorative lines in headers and footers are not reported.
                    self._read_images(element, story.part, find_drawings=False)

    # ---------- Warnings ----------

    def _report(self, body) -> None:
        add = self.document.add_issue
        c = self.counts
        if next(body.iter(W + "ins", W + "del", W + "moveFrom", W + "moveTo"), None) is not None:
            add("docx-tracked-changes", "This document contains tracked changes. It was "
                "converted as if all changes were accepted. Check the result.")
        if c["drawing"]:
            add("docx-drawing", f"{c['drawing']} place(s) hold shapes drawn with Word's "
                "drawing tools, such as boxes, arrows or diagrams. They could not be "
                "converted; a marked place-holder shows where each was. Some may be "
                "only page decoration. Check the original.")
        if c["fraction_line"]:
            add("docx-fraction-lines", f"{c['fraction_line']} short drawn line(s) were "
                "found, most likely the bars of fractions. Fractions drawn this way lose "
                "their layout: the top and bottom appear as separate pieces of text. "
                "Check every fraction against the original.")
        if c["lowered_text"]:
            add("docx-lowered-text", f"{c['lowered_text']} small lowered piece(s) of "
                "text straight after a letter were treated as subscripts, as in a₁. "
                "Word did not mark them as subscripts, so please check them.")
        if c["raised_text"]:
            add("docx-raised-text", f"{c['raised_text']} small raised piece(s) of text "
                "were treated as superscripts, as in x² or 10³. Word did not mark them "
                "as such, and some may be the tops of fractions; check them against "
                "the original.")
        if c["equation"]:
            add("docx-equation-text", f"{c['equation']} equation(s) were kept only as plain "
                "characters. Layout such as fractions and powers is lost; check them "
                "against the original.")
        if c["text_box"]:
            add("docx-text-box", f"{c['text_box']} text box(es) were found. Their text was "
                "placed right after the paragraph they are attached to; check the order.")
        if c["symbol"]:
            add("docx-symbol", f"{c['symbol']} special symbol(s) from a symbol font could "
                "not be converted and appear as '�'. Check them against the original.")
        if c["hidden"]:
            add("docx-hidden-text", f"{c['hidden']} piece(s) of hidden text were not included.")
        if c["nested_table"]:
            add("docx-nested-table", f"{c['nested_table']} table(s) inside table cells "
                "were flattened into plain cell text.")
        if c["cell_image"]:
            add("docx-cell-image", f"{c['cell_image']} picture(s) or drawing(s) inside "
                "table cells were placed after their table.")
        if c["chart"]:
            add("docx-chart", f"{c['chart']} chart(s) were found. Charts are not converted; "
                "check the original.")
        if c["diagram"]:
            add("docx-diagram", f"{c['diagram']} SmartArt diagram(s) were found. They are "
                "not converted; check the original.")
        if c["object"]:
            add("docx-embedded-object", f"{c['object']} embedded object(s), such as an Excel "
                "sheet, were found. Only a preview picture was kept, where one exists.")
        if c["alt_chunk"]:
            add("docx-imported-content", f"{c['alt_chunk']} piece(s) of imported content "
                "could not be converted.")
        if c["unsure_number"]:
            add("docx-list-numbering", f"{c['unsure_number']} list item(s) use unusual "
                "numbering. Their numbers may differ from the original.")
        if any(rel.reltype == RT.COMMENTS for rel in self.word.part.rels.values()):
            add("docx-comments", "Comments in the margin of the document were not included.")


# ---------- List numbering ----------

class _Numbering:
    """Recomputes the numbers Word shows for numbered lists."""

    def __init__(self, document_part) -> None:
        self.levels: dict[tuple[str, int], tuple[str, str, int]] = {}
        self.counters: dict[str, dict[int, int]] = {}
        try:
            root = document_part.numbering_part.element
        except Exception:
            return

        abstract: dict[str, dict[int, tuple[str, str, int]]] = {}
        for definition in root.findall(W + "abstractNum"):
            levels = {}
            for lvl in definition.findall(W + "lvl"):
                levels[int(lvl.get(W + "ilvl", "0"))] = _level_info(lvl)
            abstract[definition.get(W + "abstractNumId")] = levels

        for num in root.findall(W + "num"):
            levels = dict(abstract.get(_val(num, "abstractNumId"), {}))
            for override in num.findall(W + "lvlOverride"):
                ilvl = int(override.get(W + "ilvl", "0"))
                lvl = override.find(W + "lvl")
                if lvl is not None:
                    levels[ilvl] = _level_info(lvl)
                start = _val(override, "startOverride")
                if start is not None and ilvl in levels:
                    fmt, pattern, _ = levels[ilvl]
                    levels[ilvl] = (fmt, pattern, int(start))
            for ilvl, info in levels.items():
                self.levels[(num.get(W + "numId"), ilvl)] = info

    def next_marker(self, num_id: str, level: int):
        """Return (marker, ordered, reliable) for the next item of this list."""
        info = self.levels.get((num_id, level))
        if info is None:
            return None, None, False
        fmt, pattern, start = info

        counts = self.counters.setdefault(num_id, {})
        for deeper in [lvl for lvl in counts if lvl > level]:
            del counts[deeper]                  # a new parent item restarts sub-items
        counts[level] = counts.get(level, start - 1) + 1

        if fmt == "bullet":
            return "•", False, True
        if fmt == "none":
            return None, True, True

        def number_for(lvl: int) -> str:
            lvl_fmt, _, lvl_start = self.levels.get((num_id, lvl), ("decimal", "", 1))
            return _format_number(counts.get(lvl, lvl_start), lvl_fmt)

        marker = re.sub(r"%([1-9])", lambda m: number_for(int(m.group(1)) - 1), pattern)
        return marker or None, True, fmt in _RELIABLE_FORMATS


def _level_info(lvl) -> tuple[str, str, int]:
    start = _val(lvl, "start")
    return (_val(lvl, "numFmt") or "decimal", _val(lvl, "lvlText") or "",
            int(start) if start and start.isdigit() else 1)


def _format_number(n: int, fmt: str) -> str:
    if fmt == "decimalZero":
        return f"{n:02d}"
    if fmt in ("lowerLetter", "upperLetter"):
        letters = chr(ord("a") + (n - 1) % 26) * ((n - 1) // 26 + 1)
        return letters if fmt == "lowerLetter" else letters.upper()
    if fmt in ("lowerRoman", "upperRoman"):
        roman = _to_roman(n)
        return roman.lower() if fmt == "lowerRoman" else roman
    return str(n)


def _to_roman(n: int) -> str:
    values = [(1000, "M"), (900, "CM"), (500, "D"), (400, "CD"), (100, "C"), (90, "XC"),
              (50, "L"), (40, "XL"), (10, "X"), (9, "IX"), (5, "V"), (4, "IV"), (1, "I")]
    out = []
    for value, symbol in values:
        while n >= value:
            out.append(symbol)
            n -= value
    return "".join(out) or "0"


# ---------- XML helpers ----------

def _iter_blocks(container):
    """Paragraphs and tables in order, looking inside content controls."""
    for child in container.iterchildren():
        tag = child.tag
        if tag in (W + "p", W + "tbl", W + "altChunk"):
            yield child
        elif tag == W + "sdt":
            content = child.find(W + "sdtContent")
            if content is not None:
                yield from _iter_blocks(content)
        elif tag in (W + "customXml", W + "ins"):
            yield from _iter_blocks(child)


def _iter_tagged(container, tag: str):
    """Children with this tag, looking inside content controls."""
    for child in container.iterchildren():
        if child.tag == tag:
            yield child
        elif child.tag == W + "sdt":
            content = child.find(W + "sdtContent")
            if content is not None:
                yield from _iter_tagged(content, tag)
        elif child.tag == W + "customXml":
            yield from _iter_tagged(child, tag)


def _owned_by(element, paragraph) -> bool:
    """True if element belongs directly to this paragraph."""
    node = element.getparent()
    while node is not None and node is not paragraph:
        if node.tag in _TEXT_BLOCKERS:
            return False
        node = node.getparent()
    return node is paragraph


def _has_drawn_shape(drawing) -> bool:
    """True if a modern drawing holds shapes other than text boxes."""
    if drawing.find(".//" + WPG + "wgp") is not None:
        return True
    return any(shape.find(WPS + "txbx") is None for shape in drawing.iter(WPS + "wsp"))


def _line_kind(drawing) -> str | None:
    """'short' or 'long' if the drawing is one thin line, otherwise None."""
    shapes = [s for s in drawing.iter(WPS + "wsp") if s.find(WPS + "txbx") is None]
    extent = drawing[0].find(WP + "extent") if len(drawing) else None
    if len(shapes) != 1 or extent is None:
        return None
    try:
        width, height = int(extent.get("cx", "0")), int(extent.get("cy", "0"))
    except ValueError:
        return None
    if min(width, height) >= _THIN_LINE:
        return None
    return "short" if max(width, height) <= _SHORT_LINE else "long"


def _has_drawn_vml(pict) -> bool:
    """True if an old-style (VML) drawing holds shapes other than pictures or text boxes."""
    for shape in pict.iter(*_VML_SHAPES):
        if not any(child.tag in _VML_NOT_DRAWING for child in shape.iterchildren()):
            return True
    return False


def _val(element, name: str):
    if element is None:
        return None
    child = element.find(W + name)
    return child.get(W + "val") if child is not None else None


def _int_val(element, name: str) -> int | None:
    value = _val(element, name)
    try:
        return int(value) if value is not None else None
    except ValueError:
        return None


def _flag(props, name: str) -> bool:
    """Read an on/off property such as bold: <w:b/> or <w:b w:val="0"/>."""
    if props is None:
        return False
    element = props.find(W + name)
    if element is None:
        return False
    return element.get(W + "val", "true").lower() not in ("0", "false", "off")


def _is_symbol_font(props) -> bool:
    if props is None:
        return False
    fonts = props.find(W + "rFonts")
    if fonts is None:
        return False
    names = {(fonts.get(W + key) or "").strip().lower() for key in ("ascii", "hAnsi")}
    return bool(names & SYMBOL_FONT_NAMES)


def _larger_neighbour(raw: list[_RawRun], index: int) -> _RawRun | None:
    """The nearest run, before or after, whose text is clearly larger."""
    size = raw[index].size
    for step in (-1, 1):
        position = index + step
        while 0 <= position < len(raw):
            other = raw[position]
            if other.run.text.strip():
                if other.size and size <= other.size * _SMALL_TEXT_RATIO:
                    return other
                break
            position += step
    return None


def _numpr(paragraph_props):
    if paragraph_props is None:
        return None, None
    numpr = paragraph_props.find(W + "numPr")
    if numpr is None:
        return None, None
    return _val(numpr, "numId"), _val(numpr, "ilvl")


def _outline_level(paragraph_props) -> int | None:
    value = _val(paragraph_props, "outlineLvl")
    if value is not None and value.isdigit() and int(value) < 9:   # 9 = body text
        return int(value) + 1
    return None


def _style_chain(style):
    depth = 0
    while style is not None and depth < 10:
        yield style
        style = getattr(style, "base_style", None)
        depth += 1


def _link_of(r, p, part) -> str | None:
    node = r.getparent()
    while node is not None and node is not p:
        if node.tag == W + "hyperlink":
            rid = node.get(R + "id")
            if rid and rid in part.rels and part.rels[rid].is_external:
                return part.rels[rid].target_ref
            anchor = node.get(W + "anchor")
            return f"#{anchor}" if anchor else None
        node = node.getparent()
    return None


def _alt_text(element) -> str | None:
    """Alternative text the author typed for a picture (Word: Edit Alt Text)."""
    node = element.getparent()
    while node is not None:
        if node.tag in (WP + "inline", WP + "anchor"):
            props = node.find(WP + "docPr")
            text = ((props.get("descr") or props.get("title") or "").strip()
                    if props is not None else "")
            # Newer Word writes machine-made descriptions; those are not the author's.
            if not text or text.lower().endswith("automatically generated"):
                return None
            return text
        node = node.getparent()
    return None
