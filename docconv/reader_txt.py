"""reader_txt.py - reads a plain text file into the document model.

Plain text has no markup, so DocConv does not guess headings or lists.
Each group of lines separated by a blank line becomes one paragraph,
with its line breaks and indentation kept exactly.
"""

from pathlib import Path

from .errors import ConversionError
from .model import Document, Paragraph, SourceRef
from .text_reader import read_text_file


def read_txt_document(path: Path, assets_dir: Path, progress) -> Document:
    document = Document.create(path, "txt")
    text, issues = read_text_file(path)
    document.issues.extend(issues)

    lines = text.split("\n")
    buffer: list[str] = []
    first_line = 0
    for number, line in enumerate(lines, start=1):
        if line.strip():
            if not buffer:
                first_line = number
            buffer.append(line.rstrip())
        elif buffer:
            _add_paragraph(document, buffer, first_line, number - 1)
            buffer = []
    if buffer:
        _add_paragraph(document, buffer, first_line, len(lines))

    if not document.blocks:
        raise ConversionError("The file contains no text to convert.")
    return document


def _add_paragraph(document: Document, lines: list[str], first: int, last: int) -> None:
    source = SourceRef(origin="plain-text", line_start=first, line_end=last)
    document.add_block(Paragraph(source=source, text="\n".join(lines)))