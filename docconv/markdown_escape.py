"""markdown_escape.py - turns plain text into Markdown that shows the same text.

Markdown treats some characters as commands: '#' at the start of a line
makes a heading, '*' makes italics, '<' can start HTML. A backslash
before such a character makes Markdown show it literally.
"""

import re

from .errors import ConversionError

_INLINE = re.compile(r"([\\`*_\[\]<>|])")          # special anywhere in a line
_ENTITY = re.compile(r"&(?=#?[A-Za-z0-9]+;)")      # '&amp;' would become '&'
_BULLET = re.compile(r"^([-+])(?=\s|$)")           # '- item' would become a list
_ORDERED = re.compile(r"^(\d{1,9})([.)])(?=\s|$)") # '1. item' would become a list
_RULE = re.compile(r"^[-=\s]+$")                   # '-----' would become a line


def escape_markdown_line(line: str) -> str:
    """Escape one line so Markdown displays it exactly as written."""
    line = _INLINE.sub(r"\\\1", line)
    line = _ENTITY.sub(r"\\&", line)
    if line.startswith(("#", "~~~")) or _RULE.match(line):
        return "\\" + line
    line = _BULLET.sub(r"\\\1", line)
    line = _ORDERED.sub(r"\1\\\2", line)
    return line


def plain_text_to_markdown(text: str) -> tuple[str, list[str]]:
    """Return (markdown, warnings)."""
    warnings: list[str] = []
    paragraphs: list[list[str]] = []
    current: list[str] = []
    indented = 0
    tabbed = 0

    for raw_line in text.split("\n"):
        if not raw_line.strip():               # a blank line ends a paragraph
            if current:
                paragraphs.append(current)
                current = []
            continue

        content = raw_line.lstrip(" \t")
        if content != raw_line:
            indented += 1                      # Markdown would misread indentation
        content = content.rstrip()
        if "\t" in content:
            tabbed += 1
            content = content.replace("\t", "    ")
        current.append(escape_markdown_line(content))

    if current:
        paragraphs.append(current)
    if not paragraphs:
        raise ConversionError("The file contains no text to convert.")

    if indented:
        warnings.append(f"{indented} line(s) were indented in the original. Markdown "
                        "cannot keep that indentation, so it was removed. "
                        "Check any indented lists or notes.")
    if tabbed:
        warnings.append(f"{tabbed} line(s) use tabs to line up columns. Markdown does "
                        "not keep that alignment. Check any tables made with tabs.")

    # A backslash at the end of a line keeps the original line break.
    markdown = "\n\n".join("\\\n".join(lines) for lines in paragraphs) + "\n"
    return markdown, warnings