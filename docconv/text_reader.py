"""text_reader.py - reads a text file without losing or inventing characters."""

import unicodedata
from pathlib import Path

from .errors import ConversionError


def read_text_file(path: Path) -> tuple[str, list[str]]:
    """Return (text, warnings). Warnings are empty when nothing is doubtful."""
    warnings: list[str] = []

    text, encoding_warning = _decode(path.read_bytes())
    if encoding_warning:
        warnings.append(encoding_warning)

    # Windows, old Mac and Unix end lines differently. Use one style.
    text = text.replace("\r\n", "\n").replace("\r", "\n")

    text, removed = _remove_control_characters(text)
    if removed:
        warnings.append(f"{removed} invisible control character(s) were removed. "
                        "They hold no visible text, but please check the result.")

    unreadable = text.count("\ufffd")
    if unreadable:
        warnings.append(f"{unreadable} character(s) could not be read and appear as "
                        "'\ufffd'. Compare those places with the original.")

    return text, warnings


def _decode(data: bytes) -> tuple[str, str | None]:
    """Turn bytes into text. Return (text, warning or None)."""
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            return data.decode("utf-16"), None
        except UnicodeDecodeError:
            raise ConversionError("This text file is damaged and cannot be read.")

    try:
        return data.decode("utf-8-sig"), None      # UTF-8, with or without a marker
    except UnicodeDecodeError:
        pass

    # Older Windows programs save text in the "Windows-1252" format.
    text = data.decode("cp1252", errors="replace")
    return text, ("This file was not saved in the standard UTF-8 format, so it was "
                  "read using the older Windows format. Check quotation marks, "
                  "dashes and symbols such as ° and µ.")


def _remove_control_characters(text: str) -> tuple[str, int]:
    """Drop invisible control characters, but keep line breaks and tabs."""
    kept: list[str] = []
    removed = 0
    for ch in text:
        if ch in "\n\t":
            kept.append(ch)
        elif ch == "\f":                 # page break: treat as a paragraph break
            kept.append("\n\n")
        elif unicodedata.category(ch) == "Cc":
            removed += 1
        else:
            kept.append(ch)
    return "".join(kept), removed