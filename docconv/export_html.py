"""export_html.py - writes the document model as one self-contained web page.

Safe by design:
- every piece of text is escaped, so text such as <script> is shown,
  never run; the page contains no scripts at all;
- only web and e-mail links are clickable;
- pictures are stored inside the page itself, so the one .html file opens
  anywhere, offline, with nothing to download.

"See Figure 1" becomes a link to the picture's caption when DocConv found it.
DocConv's own remarks are small grey italics starting with "DocConv:".
"""

import base64
import html
import re
from pathlib import Path

from . import APP_NAME, APP_VERSION
from .details import FIELDS
from .export_common import (TABLE_PICTURE_NOTE, asset_file, asset_media_type, body_blocks,
                            cell_lines, page_furniture, picture_note, runs_of, safe_link,
                            table_rows)
from .model import (Caption, Code, Document, Equation, Heading, Image, ListBlock,
                    Paragraph, Quote, Run, Table)

# Pictures are shown at the size they would print at 150 dots per inch (as in
# the Word output), never wider than the page. A web page has 96 pixels per inch.
_PICTURE_DPI = 150
# Picture types every browser shows. Others (TIFF) are left out with a note.
_BROWSER_TYPES = {"image/png", "image/jpeg", "image/gif", "image/webp", "image/bmp"}

_STYLE = """
body { font-family: "Segoe UI", Calibri, Arial, sans-serif; line-height: 1.5;
       max-width: 52em; margin: 2em auto; padding: 0 1em; color: #1a1a1a;
       background: #ffffff; }
h1, h2, h3, h4, h5, h6 { line-height: 1.25; margin: 1.2em 0 0.4em; }
table { border-collapse: collapse; margin: 0.8em 0; }
th, td { border: 1px solid #888; padding: 0.25em 0.5em; vertical-align: top;
         text-align: left; }
th { background: #f0f0f0; }
img { max-width: 100%; height: auto; }
figure { margin: 0.8em 0; }
pre { background: #f6f6f6; padding: 0.6em; overflow-x: auto; white-space: pre-wrap; }
blockquote { border-left: 3px solid #ccc; margin: 0.8em 0; padding-left: 1em; }
ul.list { list-style: none; padding-left: 0; }
ul.list li { padding-left: 1.6em; text-indent: -1.6em; }
.marker { display: inline-block; min-width: 1.6em; text-indent: 0; }
.caption { font-size: 0.9em; font-weight: bold; color: #333; }
.docconv-note { font-size: 0.8em; font-style: italic; color: #6b6b6b; }
.page-furniture { color: #666; font-size: 0.9em; }
hr.page-break { border: none; border-top: 1px dashed #bbb; margin: 2em 0; }
@media print { hr.page-break { page-break-after: always; border: none; } }
""".strip()


def document_to_html(document: Document, assets_dir: Path) -> tuple[str, list[str]]:
    """Returns (page, warnings about what the page could not show)."""
    writer = _HtmlWriter(document, assets_dir)
    return writer.page(), writer.warnings


class _HtmlWriter:
    def __init__(self, document: Document, assets_dir: Path) -> None:
        self.document = document
        self.assets_dir = assets_dir
        self.warnings: list[str] = []
        self.left_out = 0
        self.targets = {block.id for block in document.blocks}

    def page(self) -> str:
        document = self.document
        meta = document.source_metadata
        title = (document.user_metadata.title or meta.title
                 or Path(document.provenance.source_filename).stem)
        head = [
            "<!DOCTYPE html>",
            f'<html lang="{_attr(document.language or "en")}">',
            "<head>",
            '<meta charset="utf-8">',
            '<meta name="viewport" content="width=device-width, initial-scale=1">',
            f"<title>{_esc(title)}</title>",
            f'<meta name="generator" content="{_attr(f"{APP_NAME} {APP_VERSION}")}">',
        ]
        if meta.author:
            head.append(f'<meta name="author" content="{_attr(meta.author)}">')
        # Details typed in by the person converting: in the page's head, not shown.
        for name, _, _ in FIELDS:
            value = getattr(document.user_metadata, name)
            if value:
                head.append(f'<meta name="docconv:{name}" content="{_attr(value)}">')
        head += [f"<style>\n{_STYLE}\n</style>", "</head>", "<body>"]

        body: list[str] = []
        headers, footers = page_furniture(document)
        if headers:
            body.append('<header class="page-furniture">'
                        + "<br>".join(_esc(line) for line in headers) + "</header>")

        page = None
        for block in body_blocks(document):
            if block.source.page is not None:
                if page is not None and block.source.page != page:
                    body.append('<hr class="page-break">')
                page = block.source.page
            body.append(self.block(block))

        if footers:
            body.append('<footer class="page-furniture">'
                        + "<br>".join(_esc(line) for line in footers) + "</footer>")
        if self.left_out:
            self.warnings.append(f"{self.left_out} picture(s) are in a format web "
                                 "browsers cannot show (such as TIFF) and were left out "
                                 "of the web page. Use the JSON package to keep them.")
        lines = head + [part for part in body if part] + ["</body>", "</html>"]
        return "\n".join(lines) + "\n"

    # ---------- Blocks ----------

    def block(self, block) -> str:
        bid = _attr(block.id)
        if isinstance(block, Heading):
            level = min(max(block.level, 1), 6)
            return f'<h{level} id="{bid}">{_esc(block.text)}</h{level}>'
        if isinstance(block, Caption):
            return f'<p class="caption" id="{bid}">{self.runs(runs_of(block))}</p>'
        if isinstance(block, Paragraph):
            if block.style == "raw-html":
                return (f'<pre id="{bid}"><code>{_esc(block.text)}</code></pre>\n'
                        + _note("HTML code from the original, shown as text."))
            return f'<p id="{bid}">{self.runs(runs_of(block), block.references)}</p>'
        if isinstance(block, Quote):
            return (f'<blockquote id="{bid}"><p>{self.runs(runs_of(block))}</p>'
                    "</blockquote>")
        if isinstance(block, ListBlock):
            return self.list_block(block)
        if isinstance(block, Table):
            return self.table(block)
        if isinstance(block, Image):
            return self.image(block)
        if isinstance(block, Code):
            return f'<pre id="{bid}"><code>{_esc(block.text)}</code></pre>'
        if isinstance(block, Equation):
            parts = [f'<div id="{bid}">']
            picture = self.picture_tag(block.asset_id, "Equation")
            if picture:
                parts.append(picture)
            if block.text:
                parts.append(f"<p><em>{_esc(block.text)}</em></p>")
            parts.append(_note("an equation, kept only as plain characters; check it "
                               "against the original."))
            parts.append("</div>")
            return "\n".join(parts)
        return ""

    def list_block(self, block: ListBlock) -> str:
        """Each item keeps its own number or bullet, exactly as in the original."""
        items = []
        for item in block.items:
            marker = (item.marker or ("•" if not block.ordered else "")).strip()
            style = f' style="margin-left: {1.6 * item.level:g}em"' if item.level else ""
            marker_html = f'<span class="marker">{_esc(marker)}</span>' if marker else ""
            items.append(f"<li{style}>{marker_html}{self.runs(runs_of(item))}</li>")
        return f'<ul class="list" id="{_attr(block.id)}">\n' + "\n".join(items) + "\n</ul>"

    def table(self, block: Table) -> str:
        bid = _attr(block.id)
        if block.visual_only or not block.cells:
            picture = self.picture_tag(block.asset_id, "Table")
            return "\n".join(part for part in (
                f'<figure id="{bid}">{picture}</figure>' if picture else "",
                _note(TABLE_PICTURE_NOTE)) if part)
        rows = []
        head_rows = []
        for index, row in enumerate(table_rows(block)):
            cells = []
            for cell in row:
                is_head = cell.header or index < block.header_rows
                tag = "th" if is_head else "td"
                spans = ""
                if cell.row_span > 1:
                    spans += f' rowspan="{cell.row_span}"'
                if cell.col_span > 1:
                    spans += f' colspan="{cell.col_span}"'
                text = "<br>".join(_esc(line) for line in cell_lines(cell.text))
                cells.append(f"<{tag}{spans}>{text}</{tag}>")
            line = "<tr>" + "".join(cells) + "</tr>"
            (head_rows if index < block.header_rows else rows).append(line)
        parts = [f'<table id="{bid}">']
        if block.caption_id in self.targets:
            parts[0] = f'<table id="{bid}" aria-describedby="{_attr(block.caption_id)}">'
        if head_rows:
            parts.append("<thead>\n" + "\n".join(head_rows) + "\n</thead>")
        if rows:
            parts.append("<tbody>\n" + "\n".join(rows) + "\n</tbody>")
        parts.append("</table>")
        return "\n".join(parts)

    def image(self, block: Image) -> str:
        alt = block.alt_text or block.label or ""
        picture = self.picture_tag(block.asset_id, alt)
        described = (f' aria-describedby="{_attr(block.caption_id)}"'
                     if block.caption_id in self.targets else "")
        parts = []
        if picture:
            parts.append(f'<figure id="{_attr(block.id)}"{described}>{picture}</figure>')
        elif block.original_ref and safe_link(block.original_ref):
            # A picture on the internet: link to it, never load it.
            parts.append(f'<p id="{_attr(block.id)}">Picture on the internet: '
                         f'<a href="{_attr(block.original_ref)}">'
                         f"{_esc(alt or block.original_ref)}</a></p>")
        note = picture_note(block, kept=bool(picture))
        if note and not (block.original_ref and safe_link(block.original_ref)):
            parts.append(_note(note))
        return "\n".join(parts)

    def picture_tag(self, asset_id: str | None, alt: str) -> str:
        """An <img> holding the picture itself, or "" if it cannot be shown."""
        file = asset_file(self.assets_dir, asset_id)
        media_type = asset_media_type(self.document, asset_id)
        if file is None or media_type is None:
            return ""
        if media_type not in _BROWSER_TYPES:
            self.left_out += 1
            return ""
        data = base64.b64encode(file.read_bytes()).decode("ascii")
        size = ""
        asset = next((a for a in self.document.assets if a.id == asset_id), None)
        if asset and asset.width_px:
            size = f' width="{max(1, round(asset.width_px * 96 / _PICTURE_DPI))}"'
        return f'<img src="data:{media_type};base64,{data}"{size} alt="{_attr(alt)}">'

    # ---------- Text with formatting ----------

    def runs(self, runs: list[Run], references=None) -> str:
        targets = {ref.label: ref.target for ref in references or []
                   if ref.target in self.targets}
        out = []
        for run in runs:
            pieces = run.text.split("\n")
            html_pieces = []
            for piece in pieces:
                if run.link or not targets:
                    html_pieces.append(_esc(piece))
                else:
                    html_pieces.append(_link_labels(piece, targets))
            body = "<br>".join(html_pieces)
            if not body:
                continue
            if run.code:
                body = f"<code>{body}</code>"
            if run.superscript:
                body = f"<sup>{body}</sup>"
            elif run.subscript:
                body = f"<sub>{body}</sub>"
            if run.italic:
                body = f"<em>{body}</em>"
            if run.bold:
                body = f"<strong>{body}</strong>"
            link = safe_link(run.link)
            if link:
                body = f'<a href="{_attr(link)}">{body}</a>'
            out.append(body)
        return "".join(out)


def _link_labels(text: str, targets: dict[str, str]) -> str:
    """Escape text, turning each 'Figure 1' that DocConv matched into a link."""
    labels = sorted(targets, key=len, reverse=True)
    pattern = re.compile("|".join(re.escape(label) for label in labels))
    out, position = [], 0
    for match in pattern.finditer(text):
        out.append(_esc(text[position:match.start()]))
        out.append(f'<a href="#{_attr(targets[match.group(0)])}">'
                   f"{_esc(match.group(0))}</a>")
        position = match.end()
    out.append(_esc(text[position:]))
    return "".join(out)


def _note(text: str) -> str:
    return f'<p class="docconv-note">DocConv: {_esc(text)}</p>'


def _esc(text: str) -> str:
    return html.escape(text or "", quote=False)


def _attr(text: str) -> str:
    return html.escape(text or "", quote=True)
