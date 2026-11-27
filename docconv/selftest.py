"""selftest.py - checks that DocConv works on this computer.

It makes two small PDFs in a temporary folder:
  - a typed PDF, converted to Word by copying its layout (pdf2docx);
  - a PDF with a typed page and a page that is only a picture of text, as a
    scan would be, converted to Word and JSON through OCR.
It checks that the words come back each time. Nothing is kept afterwards.

Run automatically the first time a new version starts, and by hand with
    DocConv.exe --selftest        (or: python start_docconv.py --selftest)
"""

import io
import json
import sys
import tempfile
import time
import zipfile
from pathlib import Path

from . import APP_VERSION
from .convert import convert
from .export_docx import plain_text_of_docx

TYPED = "DocConv self check 2468"
SCANNED = ["SELF CHECK PAGE", "Number 13579"]


def run_checks() -> list[str]:
    """Returns the problems found; an empty list means all is well."""
    import pymupdf
    from PIL import Image, ImageDraw, ImageFont

    from . import ocr

    problems = []
    engine = ocr.get_engine()
    if engine is None:
        problems.append("The OCR program (Tesseract) was not found, so scanned pages "
                        "and photos cannot be read.")
    elif getattr(sys, "frozen", False) and \
            not engine.program.resolve().is_relative_to(Path(sys._MEIPASS).resolve()):
        problems.append("DocConv is not using its own copy of Tesseract, but "
                        f"{engine.program}. Its own copy may be damaged.")

    with tempfile.TemporaryDirectory(prefix="docconv_selftest_") as folder:
        folder = Path(folder)
        pdf_path = folder / "selftest.pdf"
        pdf = pymupdf.open()
        page = pdf.new_page()
        page.insert_text((72, 100), TYPED, fontsize=14)
        picture = Image.new("RGB", (1654, 2339), "white")
        draw = ImageDraw.Draw(picture)
        font = ImageFont.load_default(size=48)
        for line_no, line in enumerate(SCANNED):
            draw.text((150, 200 + 120 * line_no), line, fill="black", font=font)
        buffer = io.BytesIO()
        picture.save(buffer, format="PNG")
        scan = pdf.new_page()
        scan.insert_image(scan.rect, stream=buffer.getvalue())
        pdf.save(pdf_path)
        typed_path = folder / "typed.pdf"
        pdf.select([0])                             # the typed page alone
        pdf.save(typed_path)
        pdf.close()

        markdown_path = folder / "notes.md"
        markdown_path.write_text(f"# Notes\n\n**{TYPED}**\n\n| A | B |\n|---|---|\n| 1 | 2 |\n",
                                 encoding="utf-8")
        checks = [("a typed PDF to Word", typed_path, "docx", False),
                  ("a scanned PDF to Word", pdf_path, "docx", True),
                  ("a scanned PDF to JSON", pdf_path, "json", True)]
        checks += [(f"a typed PDF to {fmt.upper()}", typed_path, fmt, False)
                   for fmt in ("md", "txt", "html", "xml")]
        checks += [("a Markdown file to Word", markdown_path, "docx", False),
                   ("a Markdown file to a web page", markdown_path, "html", False)]
        for number, (label, path, fmt, scanned) in enumerate(checks):   # checks grows
            work = folder / f"check{number}"
            work.mkdir()
            try:
                result = convert(path, fmt, work, lambda *_: None)
            except Exception as exc:                 # report any failure, never crash
                problems.append(f"Converting {label} failed: {type(exc).__name__}: {exc}")
                continue
            text = _text_of(result.output_path, fmt)
            if label == "a typed PDF to Word":
                word_path = folder / "typed.docx"     # read back by the Word reader
                word_path.write_bytes(result.output_path.read_bytes())
                checks.append(("a Word file to JSON", word_path, "json", False))
            if TYPED not in text:
                problems.append(f"Converting {label}: the typed text is missing.")
            if scanned and engine is not None and "13579" not in text:
                problems.append(f"Converting {label}: OCR did not read the scanned page.")
    return problems


def _text_of(path: Path, fmt: str) -> str:
    if fmt == "docx":
        return plain_text_of_docx(path)
    if path.suffix == ".zip":
        with zipfile.ZipFile(path) as archive:
            member = next(n for n in archive.namelist()
                          if n.split("/")[-1].startswith("document."))
            data = archive.read(member).decode("utf-8")
    else:
        data = path.read_text(encoding="utf-8")
    return json.dumps(json.loads(data), ensure_ascii=False) if fmt == "json" else data


def run() -> int:
    """For the command line: print the result. Returns 0 if all is well."""
    started = time.time()
    problems = run_checks()
    print(f"DocConv {APP_VERSION} self check, {time.time() - started:.0f} seconds:")
    if not problems:
        print("All is well: typed text, OCR, Word and JSON work on this computer.")
        return 0
    for problem in problems:
        print(f"  PROBLEM: {problem}", file=sys.stderr)   # kept in the error log
    return 1
