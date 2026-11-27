"""export_markdown.py - writes the document model as Markdown (CommonMark + tables).

Rules:
- Every character of the source text must show exactly as written, so
  characters Markdown treats as commands are escaped with a backslash.
- Bold, italics, code and links are kept. Raised and lowered text use
  <sup> and <sub>, which Markdown viewers show as x² and a₂.
- A simple table becomes a Markdown table. A table with merged cells, or
  without exactly one header row, is written as an HTML table, because
  Markdown tables cannot merge cells.
- Pictures are linked from the assets folder next to the Markdown file.
- DocConv's own remarks are written as *[DocConv: ...]* so they cannot be
  mistaken for the document's words.
"""

import html
import re
import unicodedata

from .export_common import (TABLE_PICTURE_NOTE, asset_path, body_blocks, cell_lines,
                            has_merged_cells, page_furniture, picture_note, runs_of,
                            safe_link, table_rows)
from .markdown_escape import escape_markdown_line
from .model import (Caption, Code, Document, Equation, Heading, Image, ListBlock,
                    Paragraph, Quote, Run, Table)

_INLINE = re.compile(r"([\\`*_\[\]<>|])")
_ENTITY = re.compile(r"&(?=#?[A-Za-z0-9]+;)")
_PLAIN_MARKER = re.compile(r"^(\d{1,9})([.)])$")
_BULLETS = set("-*+•●○◦▪■□–·")


def document_to_markdown(document: Document) -> str:
    parts: list[str] = []
    headers, footers = page_furniture(document)
    if headers:
        parts.append("\\\n".join(_escape_line(line) for line in headers))

    for block in body_blocks(document):
        text = _block(document, block)
        if text:
            parts.append(text)

    if footers:
        parts.append("\\\n".join(_escape_line(line) for line in footers))
    return "\n\n".join(parts) + "\n"


# ---------- Blocks ----------

def _block(document: Document, block) -> str:
    if isinstance(block, Heading):
        level = min(max(block.level, 1), 6)
        text = _escape_inline(" ".join(block.text.split()))
        if text.endswith("#"):
            text = text[:-1] + "\\#"           # a closing # would be dropped
        return f"{'#' * level} {text}" if text else ""
    if isinstance(block, Caption):
        return _paragraph(runs_of(block))
    if isinstance(block, Paragraph):
        if block.style == "raw-html":
            return _code_block(block.text, "html")
        return _paragraph(runs_of(block))
    if isinstance(block, Quote):
        body = _paragraph(runs_of(block))
        return "\n".join(f"> {line}" if line else ">" for line in body.split("\n"))
    if isinstance(block, ListBlock):
        return _list(block)
    if isinstance(block, Table):
        return _table(document, block)
    if isinstance(block, Image):
        return _image(document, block)
    if isinstance(block, Code):
        return _code_block(block.text, block.language)
    if isinstance(block, Equation):
        lines = []
        if block.asset_id and asset_path(document, block.asset_id):
            lines.append(f"![Equation]({asset_path(document, block.asset_id)})")
        if block.text:
            lines.append(_escape_line(block.text))
        lines.append(_note("an equation, kept only as plain characters; check it "
                           "against the original."))
        return "\n\n".join(lines)
    return ""


def _note(text: str) -> str:
    return f"*\\[DocConv: {_escape_inline(text)}\\]*"


def _code_block(text: str, language: str | None) -> str:
    longest = max((len(m) for m in re.findall(r"`+", text)), default=0)
    fence = "`" * max(3, longest + 1)
    info = language if language and re.fullmatch(r"[\w+#.-]+", language) else ""
    return f"{fence}{info}\n{text}\n{fence}"


def _image(document: Document, block: Image) -> str:
    path = asset_path(document, block.asset_id)
    if path:
        alt = " ".join((block.alt_text or block.label or "").split())
        lines = [f"![{_escape_inline(alt)}]({path})"]
        note = picture_note(block, kept=True)
    elif block.original_ref and safe_link(block.original_ref):
        # A picture on the internet: keep its address, as the original did.
        alt = " ".join((block.alt_text or "").split())
        lines = [f"![{_escape_inline(alt)}](<{block.original_ref}>)"]
        note = None
    else:
        lines = []
        note = picture_note(block, kept=False)
    if note:
        lines.append(_note(note))
    return "\n\n".join(lines)


# ---------- Lists ----------

def _list(block: ListBlock) -> str:
    """Standard bullets, and numbers that count up 1, 2, 3, become a Markdown
    list. Any other marker, such as 'a)', '(iv)' or a skipped number, is kept
    exactly as written, one item per line, because Markdown would renumber it."""
    if _markdown_can_number(block):
        return _markdown_list(block)
    lines = []
    for item in block.items:
        text = _paragraph(runs_of(item))
        indent = "&emsp;" * (2 * item.level)
        marker = escape_markdown_line((item.marker or "").strip())
        lines.append(f"{indent}{marker} {text}" if marker else f"{indent}{text}")
    return "\\\n".join(lines)


def _markdown_list(block: ListBlock) -> str:
    lines = []
    widths: list[int] = []          # where each level's text starts
    for item in block.items:
        level = item.level
        del widths[level:]
        indent = sum(widths) if len(widths) == level else 4 * level
        marker = _markdown_marker(item.marker)
        widths.append(len(marker) + 1)
        text = _paragraph(runs_of(item))
        body = text.replace("\n", "\n" + " " * (indent + len(marker) + 1))
        lines.append(f"{' ' * indent}{marker} {body}")
    return "\n".join(lines)


def _markdown_can_number(block: ListBlock) -> bool:
    expected: dict[int, tuple[int, str]] = {}     # level -> (next number, delimiter)
    for item in block.items:
        for deeper in [lvl for lvl in expected if lvl > item.level]:
            del expected[deeper]                    # a new sub-list starts again
        marker = (item.marker or "").strip()
        if not marker or marker in _BULLETS:
            expected.pop(item.level, None)
            continue
        match = _PLAIN_MARKER.match(marker)
        if not match:
            return False
        number, delimiter = int(match.group(1)), match.group(2)
        if item.level in expected and expected[item.level] != (number, delimiter):
            return False
        expected[item.level] = (number + 1, delimiter)
    return True


def _markdown_marker(marker: str | None) -> str:
    marker = (marker or "").strip()
    return marker if _PLAIN_MARKER.match(marker) else "-"


# ---------- Tables ----------

def _table(document: Document, block: Table) -> str:
    if block.visual_only or not block.cells:
        lines = []
        path = asset_path(document, block.asset_id)
        if path:
            lines.append(f"![Table]({path})")
        lines.append(_note(TABLE_PICTURE_NOTE))
        return "\n\n".join(lines)
    if block.header_rows == 1 and not has_merged_cells(block):
        return _pipe_table(block)
    return html_table(block)


def _pipe_table(block: Table) -> str:
    grid = [["" for _ in range(block.n_cols)] for _ in range(block.n_rows)]
    for row in table_rows(block):
        for cell in row:
            grid[cell.row][cell.col] = "<br>".join(_escape_inline(line)
                                                   for line in cell_lines(cell.text))
    out = ["| " + " | ".join(grid[0]) + " |",
           "|" + "|".join(" --- " for _ in range(block.n_cols)) + "|"]
    out += ["| " + " | ".join(row) + " |" for row in grid[1:]]
    return "\n".join(out)


def html_table(block: Table) -> str:
    """An HTML table, written with no blank lines so Markdown keeps it whole."""
    out = ["<table>"]
    for index, row in enumerate(table_rows(block)):
        tag_row = []
        for cell in row:
            tag = "th" if cell.header or index < block.header_rows else "td"
            spans = ""
            if cell.row_span > 1:
                spans += f' rowspan="{cell.row_span}"'
            if cell.col_span > 1:
                spans += f' colspan="{cell.col_span}"'
            text = "<br>".join(html.escape(line, quote=False)
                               for line in cell_lines(cell.text))
            tag_row.append(f"<{tag}{spans}>{text}</{tag}>")
        out.append("<tr>" + "".join(tag_row) + "</tr>")
    out.append("</table>")
    return "\n".join(out)


# ---------- Text with formatting ----------

def _paragraph(runs: list[Run]) -> str:
    """Formatted runs as Markdown; line breaks inside become hard breaks."""
    lines: list[list[Run]] = [[]]
    for run in runs:
        pieces = run.text.split("\n")
        for index, piece in enumerate(pieces):
            if index:
                lines.append([])
            if piece:
                lines[-1].append(_with_text(run, piece))
    rendered = [_line(line_runs) for line_runs in lines]
    while rendered and not rendered[-1]:
        rendered.pop()
    while rendered and not rendered[0]:
        rendered.pop(0)
    return "\\\n".join(rendered)


def _with_text(run: Run, text: str) -> Run:
    return Run(text=text, bold=run.bold, italic=run.italic, code=run.code,
               link=run.link, superscript=run.superscript, subscript=run.subscript)


def _line(runs: list[Run]) -> str:
    # Leading spaces would make Markdown read the line as code.
    while runs and not runs[0].text.strip():
        runs = runs[1:]
    if runs:
        first = runs[0]
        runs = [_with_text(first, first.text.lstrip())] + runs[1:]
    while runs and not runs[-1].text.strip():
        runs = runs[:-1]
    if runs:
        last = runs[-1]
        runs = runs[:-1] + [_with_text(last, last.text.rstrip())]

    out = ""
    for index, run in enumerate(runs):
        following = runs[index + 1].text[:1] if index + 1 < len(runs) else ""
        out += _run(run, out[-1:] if out else "", following, at_line_start=(index == 0))
    return out


def _run(run: Run, before: str, after: str, at_line_start: bool) -> str:
    text = run.text
    lead = text[:len(text) - len(text.lstrip())]
    trail = text[len(text.rstrip()):]
    core = text.strip()
    if not core:
        return text

    if run.code:
        body = _code_span(core)
    else:
        body = _escape_inline(core)
        if at_line_start and not lead:
            body = _escape_line_start(core, body)
    if run.superscript:
        body = f"<sup>{body}</sup>"
    elif run.subscript:
        body = f"<sub>{body}</sub>"

    marks = ("**" if run.bold else "") + ("*" if run.italic else "")
    if marks:
        edge_before = lead[-1:] if lead else before
        edge_after = trail[:1] if trail else after
        if _can_emphasise(body, edge_before, edge_after):
            body = f"{marks}{body}{marks[::-1]}"
        else:
            # Markdown would not see the stars as emphasis here; HTML tags always work.
            if run.italic:
                body = f"<em>{body}</em>"
            if run.bold:
                body = f"<strong>{body}</strong>"

    link = safe_link(run.link)
    if link:
        target = f"<{link}>" if not re.search(r"[<>]", link) else link.replace(
            "(", "%28").replace(")", "%29")
        body = f"[{body}]({target})"
    return f"{lead}{body}{trail}"


def _code_span(text: str) -> str:
    longest = max((len(m) for m in re.findall(r"`+", text)), default=0)
    ticks = "`" * (longest + 1)
    if text.startswith("`") or text.endswith("`"):
        text = f" {text} "
    return f"{ticks}{text}{ticks}"


def _can_emphasise(body: str, before: str, after: str) -> bool:
    """CommonMark's 'flanking' rule for * delimiters, checked at both ends."""
    first, last = body[0], body[-1]
    opens = not first.isspace() and (not _is_punct(first) or not before
                                     or before.isspace() or _is_punct(before))
    closes = not last.isspace() and (not _is_punct(last) or not after
                                     or after.isspace() or _is_punct(after))
    return opens and closes


def _is_punct(ch: str) -> bool:
    return unicodedata.category(ch).startswith(("P", "S"))


def _escape_inline(text: str) -> str:
    text = _INLINE.sub(r"\\\1", text)
    return _ENTITY.sub(r"\\&", text)


def _escape_line_start(raw: str, escaped: str) -> str:
    """Escape what would start a heading, list or line at the start of a line."""
    whole = escape_markdown_line(raw)
    # escape_markdown_line also escapes the inline characters; use it only
    # when it added a start-of-line escape.
    if whole != _escape_inline(raw):
        return whole
    return escaped


def _escape_line(line: str) -> str:
    return escape_markdown_line(line.strip())
