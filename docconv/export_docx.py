"""export_docx.py - writes the document model as an editable Word file.

Used when the layout cannot be copied directly: scanned PDFs and photos,
and text and Markdown files. The Word file follows the model's
reading order: headings, paragraphs, lists with their original numbers,
tables with merged cells, and pictures.

DocConv's own remarks (for example "this area looks handwritten") are
written in small grey italics starting with "DocConv:", so they can never
be mistaken for the document's own words.
"""

from pathlib import Path

import docx
from docx.enum.text import WD_BREAK
from docx.opc.constants import RELATIONSHIP_TYPE
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches, Pt, RGBColor
from PIL import Image as PILImage

from .export_common import (TABLE_PICTURE_NOTE, asset_file, is_furniture, page_furniture,
                            picture_note, safe_link)
from .model import (Caption, Code, Document, Equation, Heading, Image, ListBlock,
                    Paragraph, Quote, Run, Table)
from .text_format import display_text

MAX_PICTURE_WIDTH = Inches(6.0)       # the text width of an A4 or Letter page
PICTURE_DPI = 150                     # pictures are shown at this size, never larger
NOTE_COLOUR = RGBColor(0x6B, 0x6B, 0x6B)
LINK_COLOUR = RGBColor(0x05, 0x63, 0xC1)


def write_docx(document: Document, assets_dir: Path, path: Path) -> None:
    word = docx.Document()
    _copy_properties(document, word)
    _headers_and_footers(document, word)

    page = None
    for block in document.blocks:
        if is_furniture(block):
            continue                        # placed in Word's own header and footer
        if block.source.page is not None and page is not None and block.source.page != page:
            word.add_paragraph().add_run().add_break(WD_BREAK.PAGE)
        if block.source.page is not None:
            page = block.source.page
        _write_block(word, block, assets_dir)

    path.parent.mkdir(parents=True, exist_ok=True)
    word.save(str(path))


# ---------- Blocks ----------

def _write_block(word, block, assets_dir: Path) -> None:
    if isinstance(block, Heading):
        word.add_heading(block.text, level=min(max(block.level, 1), 9))
    elif isinstance(block, Caption):
        word.add_paragraph(block.text, style="Caption")
    elif isinstance(block, Paragraph):
        paragraph = word.add_paragraph()
        _add_runs(paragraph, block.runs, block.text)
        if block.style == "raw-html":
            for run in paragraph.runs:
                run.font.name = "Consolas"
            _note(word, "HTML code from the original, shown as text.")
    elif isinstance(block, ListBlock):
        _write_list(word, block)
    elif isinstance(block, Table):
        _write_table(word, block, assets_dir)
    elif isinstance(block, Image):
        _write_image(word, block, assets_dir)
    elif isinstance(block, Code):
        run = word.add_paragraph().add_run(block.text)
        run.font.name = "Consolas"
    elif isinstance(block, Quote):
        paragraph = word.add_paragraph(style="Quote")
        _add_runs(paragraph, block.runs, block.text)
    elif isinstance(block, Equation):
        paragraph = word.add_paragraph()
        paragraph.add_run(block.text or "").italic = True
        _note(word, "an equation, kept only as plain characters; check it against "
                    "the original.")


def _add_runs(paragraph, runs: list[Run], text: str) -> None:
    """Add formatted runs; line breaks inside the text become Word line breaks."""
    if not runs:
        runs = [Run(text=text)]
    for run in runs:
        link = safe_link(run.link)
        container = _hyperlink(paragraph, link) if link else None
        parts = run.text.split("\n")
        for index, part in enumerate(parts):
            if index:
                paragraph.add_run().add_break()
            if not part:
                continue
            piece = _new_run(paragraph, container, part)
            piece.bold = run.bold or None
            piece.italic = run.italic or None
            # Set only when needed: in python-docx, setting subscript to None
            # also removes a superscript set just before it.
            if run.superscript:
                piece.font.superscript = True
            elif run.subscript:
                piece.font.subscript = True
            if run.code:
                piece.font.name = "Consolas"
            if container is not None:
                piece.font.underline = True
                piece.font.color.rgb = LINK_COLOUR


def _hyperlink(paragraph, url: str):
    """An empty clickable link at the end of the paragraph (python-docx has no
    function for this, so the Word XML element is built directly)."""
    r_id = paragraph.part.relate_to(url, RELATIONSHIP_TYPE.HYPERLINK, is_external=True)
    link = OxmlElement("w:hyperlink")
    link.set(qn("r:id"), r_id)
    paragraph._p.append(link)
    return link


def _new_run(paragraph, container, text: str):
    """A run in the paragraph, or inside a hyperlink when there is one."""
    piece = paragraph.add_run(text)
    if container is not None:
        container.append(piece._r)          # move the run into the link
    return piece


def _write_list(word, block: ListBlock) -> None:
    """Keep each item's own number or bullet, exactly as in the original."""
    for item in block.items:
        paragraph = word.add_paragraph(style="List Paragraph")
        paragraph.paragraph_format.left_indent = Inches(0.35 * (item.level + 1))
        paragraph.paragraph_format.first_line_indent = Inches(-0.3)
        marker = item.marker or ("•" if not block.ordered else "")
        if marker:
            paragraph.add_run(f"{marker}\t")
        _add_runs(paragraph, item.runs, item.text)


def _write_table(word, block: Table, assets_dir: Path) -> None:
    if block.visual_only or not block.cells:
        _add_picture(word, asset_file(assets_dir, block.asset_id), "Table")
        _note(word, TABLE_PICTURE_NOTE)
        return
    table = word.add_table(rows=block.n_rows, cols=block.n_cols)
    table.style = "Table Grid"
    for cell in block.cells:
        if cell.row >= block.n_rows or cell.col >= block.n_cols:
            continue
        target = table.cell(cell.row, cell.col)
        last_row = min(cell.row + cell.row_span, block.n_rows) - 1
        last_col = min(cell.col + cell.col_span, block.n_cols) - 1
        if (last_row, last_col) != (cell.row, cell.col):
            target = target.merge(table.cell(last_row, last_col))
        lines = cell.text.split("\n")
        target.paragraphs[0].text = lines[0]
        for line in lines[1:]:
            target.add_paragraph(line)
        if cell.header:
            for paragraph in target.paragraphs:
                for run in paragraph.runs:
                    run.bold = True
    for row in table.rows[:block.header_rows]:
        row._tr.get_or_add_trPr().append(OxmlElement("w:tblHeader"))   # repeat on each page
    word.add_paragraph()


def _write_image(word, block: Image, assets_dir: Path) -> None:
    kept = _add_picture(word, asset_file(assets_dir, block.asset_id),
                        block.alt_text or block.label)
    note = picture_note(block, kept=kept)
    if note:
        _note(word, note)


def _add_picture(word, picture: Path | None, alt_text: str | None = None) -> bool:
    """Add a picture at its natural size, never wider than the page. True if added.

    alt_text is the author's description, kept as Word's "Alt Text".
    """
    if picture is None:
        return False
    try:
        shape = word.add_picture(str(picture), width=_picture_width(picture))
    except Exception:                   # a picture Word cannot hold, e.g. WebP
        return False
    if alt_text:
        shape._inline.docPr.set("descr", alt_text)
    return True


def _picture_width(path: Path):
    with PILImage.open(path) as picture:
        natural = Inches(picture.width / PICTURE_DPI)
    return min(natural, MAX_PICTURE_WIDTH)


def _note(word, text: str) -> None:
    """DocConv's own remark: small, grey, italic, clearly labelled."""
    run = word.add_paragraph().add_run(f"DocConv: {text}")
    run.italic = True
    run.font.size = Pt(8)
    run.font.color.rgb = NOTE_COLOUR


# ---------- Document-wide parts ----------

def _copy_properties(document: Document, word) -> None:
    """Fill in the Word file's properties (File > Info).

    The details typed in by the person converting come first; otherwise the
    source file's own title, subject and keywords are copied. Word allows at
    most 255 characters in each property, so longer values are shortened
    there (the JSON and XML outputs keep them whole).
    """
    meta = document.source_metadata
    mine = document.user_metadata
    props = word.core_properties
    props.title = _fit(mine.title or meta.title)
    props.author = _fit(meta.author)
    props.subject = _fit(mine.subject or meta.subject)
    props.keywords = _fit(mine.topic or meta.keywords)
    props.category = _fit(", ".join(v for v in (mine.class_level, mine.board) if v))
    props.version = _fit(mine.edition)
    comments = (f"Converted by {document.provenance.converter} from "
                f"{document.provenance.source_filename}.")
    if mine.notes:
        comments += f" Notes: {mine.notes}"
    props.comments = _fit(comments)


def _fit(text: str | None) -> str:
    text = text or ""
    return text if len(text) <= 255 else text[:254] + "…"


def set_word_properties(path: Path, document: Document) -> None:
    """Fill in the properties of a Word file made by another program (pdf2docx)."""
    word = docx.Document(str(path))
    _copy_properties(document, word)
    word.save(str(path))


def _headers_and_footers(document: Document, word) -> None:
    """Put repeated page headers and footers into Word's header and footer once.

    Page numbers are left out: Word numbers its own pages differently.
    """
    headers, footers = page_furniture(document)
    for lines, part in ((headers, word.sections[0].header),
                        (footers, word.sections[0].footer)):
        if lines:
            part.paragraphs[0].text = lines[0]
            for line in lines[1:]:
                part.add_paragraph(line)


def plain_text_of_docx(path: Path) -> str:
    """All visible text in a Word file, one line per paragraph (text boxes included).

    Tabs and line breaks inside a paragraph are kept, so "Patient ID: 6632",
    a tab, and "Visit Date" do not run together.
    """
    word = docx.Document(str(path))
    lines = []
    for paragraph in word.element.body.iter(qn("w:p")):
        text = paragraph_text(paragraph)
        if text.strip():
            lines.append(text)
    return "\n".join(lines)


_PIECES = {qn("w:t"): None, qn("w:tab"): "\t", qn("w:br"): "\n", qn("w:cr"): "\n"}


def paragraph_text(paragraph) -> str:
    """The text of one Word paragraph (w:p), with its tabs and line breaks.

    Raised and lowered text is shown as 10³ and a₁, as in plain text output.
    """
    out = []
    for run in paragraph.iter(qn("w:r")):
        align = run.find(f"{qn('w:rPr')}/{qn('w:vertAlign')}")
        position = align.get(qn("w:val")) if align is not None else None
        for element in run:
            if element.tag not in _PIECES:
                continue
            piece = _PIECES[element.tag]
            if piece is None:
                piece = display_text(Run(text=element.text or "",
                                         superscript=position == "superscript",
                                         subscript=position == "subscript"))
            out.append(piece)
    return "".join(out)
