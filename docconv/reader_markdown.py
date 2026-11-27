"""reader_markdown.py - reads a Markdown file into the document model.

Uses markdown-it-py with the strict CommonMark rules plus tables.
Raw HTML is kept as text and never interpreted. Images are copied
only from the Markdown file's own folder; nothing is downloaded.
"""

import dataclasses
from importlib.metadata import version
from pathlib import Path
from urllib.parse import unquote

from markdown_it import MarkdownIt
from markdown_it.tree import SyntaxTreeNode

from .assets import add_image_file
from .errors import ConversionError
from .model import (Code, Document, Heading, Image, ListBlock, ListItem, Paragraph,
                    Quote, Run, SourceRef, Table, TableCell)
from .text_reader import read_text_file

ORIGIN = "markdown"
_LISTS = ("bullet_list", "ordered_list")


def read_markdown_document(path: Path, assets_dir: Path, progress) -> Document:
    document = Document.create(path, "md",
                               extractors={"markdown-it-py": version("markdown-it-py")})
    text, issues = read_text_file(path)
    document.issues.extend(issues)

    parser = MarkdownIt("commonmark").enable("table")
    root = SyntaxTreeNode(parser.parse(text))

    reader = _MarkdownReader(document, path.parent, assets_dir)
    for node in root.children:
        reader.read_block(node)

    if reader.inline_html_count:
        document.add_issue("markdown-raw-html",
                           f"{reader.inline_html_count} HTML tag(s) inside the text were "
                           "kept as plain text, not interpreted.")
    if not document.blocks:
        raise ConversionError("The file contains no content to convert.")
    return document


class _MarkdownReader:
    def __init__(self, document: Document, base_dir: Path, assets_dir: Path) -> None:
        self.document = document
        self.base_dir = base_dir.resolve()
        self.assets_dir = assets_dir
        self.inline_html_count = 0

    # ---------- Block level ----------

    def read_block(self, node: SyntaxTreeNode) -> None:
        source = _source(node)
        kind = node.type
        images: list[SyntaxTreeNode] = []

        if kind == "heading":
            runs, images = self._collect(node)
            self.document.add_block(Heading(source=source, level=int(node.tag[1]),
                                            text=_plain(runs)))
        elif kind == "paragraph":
            runs, images = self._collect(node)
            if _plain(runs):          # a line holding only an image has no text
                self.document.add_block(Paragraph(source=source, text=_plain(runs),
                                                  runs=runs))
        elif kind in _LISTS:
            block = ListBlock(source=source, ordered=(kind == "ordered_list"),
                              start=_start(node))
            self._read_list(node, 0, block, images)
            self.document.add_block(block)
        elif kind == "table":
            images = self._read_table(node, source)
        elif kind in ("fence", "code_block"):
            self.document.add_block(Code(source=source, text=node.content.rstrip("\n"),
                                         language=node.info.strip() or None))
        elif kind == "blockquote":
            runs, images = self._collect(node)
            if _plain(runs):
                self.document.add_block(Quote(source=source, text=_plain(runs), runs=runs))
        elif kind == "hr":
            pass                      # a divider line holds no content
        elif kind == "html_block":
            block = self.document.add_block(Paragraph(
                source=source, text=node.content.strip(), style="raw-html"))
            self.document.add_issue(
                "markdown-raw-html",
                f"Lines {source.line_start}-{source.line_end}: raw HTML was kept "
                "as plain text, not interpreted.", block_id=block.id)
        else:
            runs, images = self._collect(node)
            text = _plain(runs) or (node.content or "").strip()
            if text:
                block = self.document.add_block(Paragraph(source=source, text=text))
                self.document.add_issue(
                    "markdown-unsupported",
                    f"An unusual Markdown element ('{kind}') was kept as plain text.",
                    block_id=block.id)

        self._add_images(images, source)

    def _read_list(self, list_node: SyntaxTreeNode, level: int, block: ListBlock,
                   images: list) -> None:
        number = _start(list_node) or 1
        for item in list_node.children:
            runs: list[Run] = []
            for child in item.children:
                if child.type in _LISTS:
                    continue          # nested lists are read after this item
                child_runs, child_images = self._collect(child)
                if child_runs and runs:
                    runs.append(Run(text="\n"))
                runs.extend(child_runs)
                images.extend(child_images)
            runs = _merge_runs(runs)

            if list_node.type == "ordered_list":
                marker = f"{number}{item.markup or '.'}"
                number += 1
            else:
                marker = item.markup or "-"
            block.items.append(ListItem(text=_plain(runs), level=level,
                                        runs=runs, marker=marker))

            for child in item.children:
                if child.type in _LISTS:
                    self._read_list(child, level + 1, block, images)

    def _read_table(self, node: SyntaxTreeNode, source: SourceRef) -> list:
        cells: list[TableCell] = []
        images: list[SyntaxTreeNode] = []
        header_rows = 0
        row_index = 0
        n_cols = 0
        for section in node.children:                 # thead, tbody
            for row in section.children:              # tr
                for col_index, cell in enumerate(row.children):   # th, td
                    runs, cell_images = self._collect(cell)
                    images.extend(cell_images)
                    cells.append(TableCell(row=row_index, col=col_index,
                                           text=_plain(runs),
                                           header=(cell.type == "th")))
                n_cols = max(n_cols, len(row.children))
                if section.type == "thead":
                    header_rows += 1
                row_index += 1

        self.document.add_block(Table(source=source, n_rows=row_index, n_cols=n_cols,
                                      header_rows=header_rows, cells=cells))
        return images

    # ---------- Text inside blocks ----------

    def _collect(self, node: SyntaxTreeNode) -> tuple[list[Run], list]:
        """All text runs and images inside a node, in order."""
        runs: list[Run] = []
        images: list[SyntaxTreeNode] = []
        if node.type == "inline":
            self._walk_inline(node, runs, images, bold=False, italic=False, link=None)
        elif node.type in ("fence", "code_block"):
            runs.append(Run(text=node.content.rstrip("\n"), code=True))
        elif node.children:
            for child in node.children:
                child_runs, child_images = self._collect(child)
                if child_runs and runs:
                    runs.append(Run(text="\n"))
                runs.extend(child_runs)
                images.extend(child_images)
        elif node.content:
            runs.append(Run(text=node.content.strip()))
        return _merge_runs(runs), images

    def _walk_inline(self, node: SyntaxTreeNode, runs: list[Run], images: list,
                     *, bold: bool, italic: bool, link: str | None) -> None:
        for child in node.children:
            kind = child.type
            if kind == "text":
                runs.append(Run(text=child.content, bold=bold, italic=italic, link=link))
            elif kind == "softbreak":     # a plain line break inside a paragraph
                runs.append(Run(text=" ", bold=bold, italic=italic, link=link))
            elif kind == "hardbreak":     # an intentional line break
                runs.append(Run(text="\n", bold=bold, italic=italic, link=link))
            elif kind == "code_inline":
                runs.append(Run(text=child.content, bold=bold, italic=italic,
                                code=True, link=link))
            elif kind == "strong":
                self._walk_inline(child, runs, images, bold=True, italic=italic, link=link)
            elif kind == "em":
                self._walk_inline(child, runs, images, bold=bold, italic=True, link=link)
            elif kind == "link":
                href = str(child.attrs.get("href", "")) or None
                self._walk_inline(child, runs, images, bold=bold, italic=italic, link=href)
            elif kind == "image":
                images.append(child)
            elif kind == "html_inline":
                self.inline_html_count += 1
                runs.append(Run(text=child.content, bold=bold, italic=italic, link=link))
            elif child.children:
                self._walk_inline(child, runs, images, bold=bold, italic=italic, link=link)
            elif child.content:
                runs.append(Run(text=child.content, bold=bold, italic=italic, link=link))

    # ---------- Images ----------

    def _add_images(self, images: list, source: SourceRef) -> None:
        for node in images:
            src = str(node.attrs.get("src", "")).strip()
            alt = _text_of(node).strip() or None
            block = self.document.add_block(Image(source=source, asset_id=None,
                                                  alt_text=alt, original_ref=src or None))
            block.asset_id = self._import_image(src, block.id)

    def _import_image(self, src: str, block_id: str) -> str | None:
        """Copy a local image into the package. Return its asset id or None."""
        shown = src if len(src) <= 80 else src[:77] + "..."
        if not src:
            self.document.add_issue("image-missing", "An image has no file name.",
                                    block_id=block_id)
            return None
        if "://" in src or src.startswith(("//", "data:")):
            self.document.add_issue(
                "image-not-local",
                f"The image '{shown}' is on the internet or embedded as data. "
                "DocConv works offline, so it was not included.", block_id=block_id)
            return None

        candidate = (self.base_dir / unquote(src)).resolve()
        if not candidate.is_relative_to(self.base_dir):
            self.document.add_issue(
                "image-outside-folder",
                f"The image '{shown}' is outside the Markdown file's folder, so it was "
                "not included. Move it into that folder and convert again.",
                block_id=block_id)
            return None
        if not candidate.is_file():
            self.document.add_issue(
                "image-missing",
                f"The image '{shown}' could not be found next to the Markdown file.",
                block_id=block_id)
            return None

        try:
            return add_image_file(self.document, candidate, self.assets_dir).id
        except ConversionError as exc:
            self.document.add_issue("image-unreadable", str(exc), block_id=block_id)
            return None


# ---------- Small helpers ----------

def _source(node: SyntaxTreeNode) -> SourceRef:
    if node.map:  # markdown-it gives [first line, line after last], counting from 0
        return SourceRef(origin=ORIGIN, line_start=node.map[0] + 1, line_end=node.map[1])
    return SourceRef(origin=ORIGIN)


def _start(node: SyntaxTreeNode) -> int | None:
    if node.type != "ordered_list":
        return None
    value = node.attrs.get("start")
    return int(value) if value is not None else 1


def _plain(runs: list[Run]) -> str:
    return "".join(run.text for run in runs).strip()


def _text_of(node: SyntaxTreeNode) -> str:
    if not node.children:
        return node.content or ""
    return "".join(_text_of(child) for child in node.children)


def _merge_runs(runs: list[Run]) -> list[Run]:
    """Join neighbouring runs that share the same formatting."""
    merged: list[Run] = []
    for run in runs:
        if not run.text:
            continue
        if merged and (merged[-1].bold, merged[-1].italic, merged[-1].code,
                       merged[-1].link) == (run.bold, run.italic, run.code, run.link):
            merged[-1] = dataclasses.replace(merged[-1], text=merged[-1].text + run.text)
        else:
            merged.append(run)
    return merged