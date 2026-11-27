"""convert.py - chooses and runs the right conversion."""

from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .details import front_matter
from .errors import ConversionError
from .export_common import clean_text
from .export_docx import plain_text_of_docx, set_word_properties, write_docx
from .export_html import document_to_html
from .export_json import write_json
from .export_markdown import document_to_markdown
from .export_text import document_to_text
from .export_xml import document_to_xml
from .files import check_input_file, safe_filename
from .formats import OUTPUT_LABELS
from .markdown_escape import plain_text_to_markdown
from .model import Document, UserMetadata
from .package import build_package
from .pdf_to_docx import copy_layout, has_scanned_pages
from .postprocess import finish_document
from .reader_docx import read_docx_document
from .reader_image import read_image_document
from .reader_markdown import read_markdown_document
from .reader_pdf import read_pdf_document
from .reader_txt import read_txt_document
from .text_reader import read_text_file

PREVIEW_CHARS = 5000

# A progress function receives (fraction from 0 to 1, message).
ProgressFn = Callable[[float, str], None]
# A reader receives (input file, assets folder, progress) and returns a Document.
ReaderFn = Callable[[Path, Path, ProgressFn], Document]
# A converter receives (input file, working folder, progress, details typed in).
ConverterFn = Callable[[Path, Path, ProgressFn, "UserMetadata | None"], "ConversionResult"]


@dataclass
class ConversionResult:
    output_path: Path                 # the result, in the temporary working folder
    output_format: str                # e.g. "md"
    warnings: list[str] = field(default_factory=list)
    preview: str = ""
    preview_truncated: bool = False


def _make_result(path: Path, fmt: str, warnings: list[str], text: str) -> ConversionResult:
    return ConversionResult(path, fmt, warnings,
                            preview=text[:PREVIEW_CHARS],
                            preview_truncated=len(text) > PREVIEW_CHARS)


def _txt_to_md(input_path: Path, work_dir: Path, progress: ProgressFn,
              details: UserMetadata | None = None) -> ConversionResult:
    progress(0.2, "Reading the text…")
    text, issues = read_text_file(input_path)
    warnings = [issue.message for issue in issues]

    progress(0.6, "Converting to Markdown…")
    markdown, md_warnings = plain_text_to_markdown(text)
    markdown = front_matter(details) + markdown
    warnings.extend(md_warnings)

    progress(0.9, "Writing the result…")
    output_path = work_dir / safe_filename(input_path.stem, ".md")
    output_path.write_text(markdown, encoding="utf-8", newline="\n")
    return _make_result(output_path, "md", warnings, markdown)


def read_document(reader: ReaderFn, input_path: Path, assets_dir: Path,
                  progress: ProgressFn, details: UserMetadata | None = None) -> Document:
    """Read a file with its reader, then run the checks shared by all formats.

    details: what the person typed in the Details form, kept as user_metadata.
    """
    document = reader(input_path, assets_dir, progress)
    progress(0.75, "Checking captions, references and fields…")
    finish_document(document)
    if details is not None:
        document.user_metadata = details
    return document


def _json_package(reader: ReaderFn):
    """Build a converter: reader -> document model -> JSON -> ZIP package."""
    def run(input_path: Path, work_dir: Path, progress: ProgressFn,
            details: UserMetadata | None = None) -> ConversionResult:
        package_dir = work_dir / "package"
        progress(0.15, "Reading the document…")
        document = read_document(reader, input_path, package_dir / "assets", progress,
                                 details)

        progress(0.8, "Writing JSON…")
        json_text = write_json(document, package_dir / "document.json")

        progress(0.9, "Building the package…")
        zip_path = build_package(document, input_path, package_dir, "document.json",
                                 work_dir / safe_filename(input_path.stem, ".zip"))
        warnings = [issue.message for issue in document.issues]
        return _make_result(zip_path, "json", warnings, json_text)
    return run


# Warnings about links and captions matter in JSON, not in a Word file.
_JSON_ONLY = {"caption-unlinked", "reference-unmatched"}


def _word_file(reader: ReaderFn, copy_pdf_layout: bool = False):
    """Build a converter to Word.

    Typed PDFs: pdf2docx copies the layout, then DocConv checks the result.
    Everything else (scans, photos): Word is written from DocConv's reading.
    """
    def run(input_path: Path, work_dir: Path, progress: ProgressFn,
            details: UserMetadata | None = None) -> ConversionResult:
        assets_dir = work_dir / "assets"
        progress(0.15, "Reading the document…")
        document = read_document(reader, input_path, assets_dir, progress, details)
        output = work_dir / safe_filename(input_path.stem, ".docx")

        if copy_pdf_layout and not has_scanned_pages(document):
            warnings = copy_layout(input_path, document, output, progress)
            set_word_properties(output, document)
        else:
            progress(0.85, "Writing the Word file…")
            write_docx(document, assets_dir, output)
            warnings = [issue.message for issue in document.issues
                        if issue.code not in _JSON_ONLY]
            if copy_pdf_layout:
                warnings.append("This PDF contains scanned pages, so the Word file was "
                                "built from the text DocConv read, not from the page "
                                "layout. Fonts and positions are simplified.")
        return _make_result(output, "docx", warnings, plain_text_of_docx(output))
    return run


# Text outputs that need a ZIP when the document has pictures: the pictures
# go in an assets folder beside the main file. (A web page holds its own
# pictures, and Word files and plain text need no folder.)
_PACKAGED_WHEN_PICTURES = {"md", "xml"}
_WRITING = {"md": "Writing Markdown…", "txt": "Writing plain text…",
            "html": "Writing the web page…", "xml": "Writing XML…"}


def _text_file(reader: ReaderFn, fmt: str):
    """Build a converter: reader -> document model -> Markdown, text, HTML or XML.

    Markdown and XML with pictures are packed into a ZIP, like the JSON
    package: <name>/document.md (or .xml), assets/, original/, manifest.json.
    """
    def run(input_path: Path, work_dir: Path, progress: ProgressFn,
            details: UserMetadata | None = None) -> ConversionResult:
        package_dir = work_dir / "package"
        assets_dir = package_dir / "assets"
        progress(0.15, "Reading the document…")
        document = read_document(reader, input_path, assets_dir, progress, details)

        progress(0.85, _WRITING[fmt])
        if fmt == "md":
            text, extra = front_matter(document.user_metadata) + \
                document_to_markdown(document), []
        elif fmt == "txt":
            text, extra = document_to_text(document)
        elif fmt == "html":
            text, extra = document_to_html(document, assets_dir)
        else:
            text, extra = document_to_xml(document)
        if fmt != "xml":                    # XML counts its own replacements
            text, replaced = clean_text(text)
            if replaced:
                extra.append(f"{replaced} control character(s) that cannot be shown were "
                             "replaced with the symbol \ufffd.")

        # XML, like JSON, keeps every issue; the others leave out link checks.
        issues = [issue.message for issue in document.issues
                  if fmt == "xml" or issue.code not in _JSON_ONLY]
        warnings = issues + extra

        if fmt in _PACKAGED_WHEN_PICTURES and document.assets:
            progress(0.92, "Building the package…")
            main_file = f"document.{fmt}"
            (package_dir / main_file).write_text(text, encoding="utf-8", newline="\n")
            output = build_package(document, input_path, package_dir, main_file,
                                   work_dir / safe_filename(f"{input_path.stem}_{fmt}",
                                                            ".zip"))
        else:
            output = work_dir / safe_filename(input_path.stem, f".{fmt}")
            output.write_text(text, encoding="utf-8", newline="\n")
        # A web page's code is long and full of pictures; preview its words instead.
        preview = document_to_text(document)[0] if fmt == "html" else text
        return _make_result(output, fmt, warnings, preview)
    return run


_READERS = {"txt": read_txt_document, "md": read_markdown_document,
            "docx": read_docx_document, "pdf": read_pdf_document,
            "image": read_image_document}

# Every conversion the app can do: (input kind, output format) -> function.
CONVERTERS: dict[tuple[str, str], ConverterFn] = {
    ("txt", "md"): _txt_to_md,
    ("txt", "docx"): _word_file(read_txt_document),
    ("md", "docx"): _word_file(read_markdown_document),
    ("pdf", "docx"): _word_file(read_pdf_document, copy_pdf_layout=True),
    ("image", "docx"): _word_file(read_image_document),
}
for _kind, _reader in _READERS.items():
    CONVERTERS[(_kind, "json")] = _json_package(_reader)
    for _fmt in ("md", "txt", "html", "xml"):
        if _kind != _fmt and (_kind, _fmt) not in CONVERTERS:
            CONVERTERS[(_kind, _fmt)] = _text_file(_reader, _fmt)


def available_outputs(kind: str) -> list[str]:
    """Output formats offered for this kind of input file, in the menu's order."""
    offered = {out for (inp, out) in CONVERTERS if inp == kind}
    return [fmt for fmt in OUTPUT_LABELS if fmt in offered]


def convert(input_path: Path, output_format: str, work_dir: Path,
            progress: ProgressFn, details: UserMetadata | None = None) -> ConversionResult:
    """Check the file again, then run the matching converter.

    details: the optional details typed in by the person converting.
    """
    progress(0.05, "Checking the file…")
    kind = check_input_file(input_path)

    converter = CONVERTERS.get((kind, output_format))
    if converter is None:
        raise ConversionError("This conversion is not available yet.")

    result = converter(input_path, work_dir, progress, details)
    progress(1.0, "Finished.")
    return result
