"""files.py - checks input files and makes safe file names."""

import re
from pathlib import Path

from .errors import ConversionError

MAX_FILE_BYTES = 50 * 1024 * 1024          # 50 MB

# File name endings we recognise, and the kind of file each means.
EXTENSION_KINDS = {
    ".pdf": "pdf",
    ".docx": "docx",
    ".txt": "txt",
    ".md": "md",
    ".markdown": "md",
    ".png": "image",
    ".jpg": "image",
    ".jpeg": "image",
}

# The first bytes that real files of each kind start with.
_SIGNATURES = {
    "docx": (b"PK\x03\x04",),                         # DOCX is a ZIP archive
    "image": (b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff"),  # PNG, JPEG
}
_ENCRYPTED_OFFICE = b"\xd0\xcf\x11\xe0"   # password-protected Office file, or old .doc

# Characters Windows forbids in file names, plus invisible control characters.
_INVALID_NAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED_NAMES = {"CON", "PRN", "AUX", "NUL",
                   *(f"COM{i}" for i in range(1, 10)),
                   *(f"LPT{i}" for i in range(1, 10))}


def human_size(num_bytes: int) -> str:
    """Show a file size in words a person understands."""
    if num_bytes < 1024:
        return f"{num_bytes} bytes"
    if num_bytes < 1024 * 1024:
        return f"{num_bytes / 1024:.0f} KB"
    return f"{num_bytes / (1024 * 1024):.1f} MB"


def check_input_file(path: Path) -> str:
    """Return the file's kind ('pdf', 'txt', ...) or raise ConversionError."""
    if not path.exists():
        raise ConversionError(f"'{path.name}' could not be found. "
                              "It may have been moved or deleted.")
    if not path.is_file():
        raise ConversionError(f"'{path.name}' is a folder, not a file.")

    kind = EXTENSION_KINDS.get(path.suffix.lower())
    if kind is None:
        ending = path.suffix or "(no ending)"
        raise ConversionError(
            f"Files ending in '{ending}' are not supported.\n\n"
            "Supported: PDF, Word (.docx), text (.txt), Markdown (.md), "
            "PNG and JPG images.")

    size = path.stat().st_size
    if size == 0:
        raise ConversionError(f"'{path.name}' is empty.")
    if size > MAX_FILE_BYTES:
        raise ConversionError(f"'{path.name}' is {human_size(size)}. "
                              "The limit is 50 MB.")

    try:
        with path.open("rb") as handle:
            head = handle.read(8192)
    except OSError:
        raise ConversionError(f"Windows would not let DocConv read '{path.name}'. "
                              "Close it in other programs and try again.")

    _check_contents(kind, head, path)
    return kind


def _check_contents(kind: str, head: bytes, path: Path) -> None:
    """Confirm the file's contents match its name ending."""
    if kind == "docx" and head.startswith(_ENCRYPTED_OFFICE):
        raise ConversionError(
            f"'{path.name}' is password-protected, or is an old Word file renamed "
            "to .docx.\n\nOpen it in Word. If it has a password, remove it "
            "(File > Info > Protect Document > Encrypt with Password, then clear "
            "the password). Then use File > Save As > Word Document (.docx), "
            "and try again.")

    if kind == "pdf":
        ok = b"%PDF-" in head[:1024]
    elif kind in _SIGNATURES:
        ok = head.startswith(_SIGNATURES[kind])
    else:  # txt or md: text files contain no zero bytes, unless UTF-16
        is_utf16 = head.startswith((b"\xff\xfe", b"\xfe\xff"))
        ok = is_utf16 or b"\x00" not in head

    if not ok:
        raise ConversionError(
            f"The contents of '{path.name}' do not match a "
            f"{path.suffix.lower()} file. It may be damaged, "
            "or renamed from another file type.")


def safe_filename(stem: str, extension: str) -> str:
    """Build a file name that Windows will accept."""
    cleaned = _INVALID_NAME_CHARS.sub("_", stem).strip(" .")
    if not cleaned:
        cleaned = "converted"
    if cleaned.upper() in _RESERVED_NAMES:
        cleaned += "_file"
    return cleaned[:150] + extension