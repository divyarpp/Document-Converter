"""reader_image.py - reads a photo or scan (JPG, PNG) into the document model.

The picture is cropped to the sheet of paper (photo.py), turned upright if
OCR finds it sideways, and then treated exactly like a one-page scanned
PDF, so it goes through the same OCR steps: confident text, doubtful text
with warnings, figures cut out, and handwritten areas kept as pictures.

Positions (bbox) are in points, as if the picture were a page scanned at
300 dots per inch: 1 point = 300/72 pixels of the prepared picture.
"""

import io
from importlib.metadata import version
from pathlib import Path

import pymupdf
from PIL import Image, UnidentifiedImageError

from . import ocr
from .errors import ConversionError
from .model import Document
from .photo import prepare_photo
from .reader_pdf import read_pdf_pages

MAX_PIXELS = 60_000_000           # larger pictures are refused (about 60 megapixels)
JPEG_QUALITY = 92


def read_image_document(path: Path, assets_dir: Path, progress) -> Document:
    progress(0.1, "Opening the picture…")
    image = _open(path)
    document = Document.create(path, "image",
                               extractors={"pymupdf": version("pymupdf"),
                                           "pillow": version("pillow")})

    progress(0.15, "Finding the page in the photo…")
    prepared = prepare_photo(image)
    picture = prepared.image

    engine = ocr.get_engine()
    turned = engine.rotation(picture) if engine else 0
    if turned:
        picture = picture.rotate(-turned, expand=True)   # PIL turns anticlockwise

    buffer = io.BytesIO()
    picture.save(buffer, format="JPEG", quality=JPEG_QUALITY)
    width_pt = picture.width * 72 / ocr.DPI
    height_pt = picture.height * 72 / ocr.DPI

    pdf = pymupdf.open()
    with pdf:
        page = pdf.new_page(width=width_pt, height=height_pt)
        page.insert_image(page.rect, stream=buffer.getvalue())
        read_pdf_pages(pdf, document, assets_dir, progress)

    if prepared.cropped:
        document.add_issue("photo-cropped", "The photo was cropped to the sheet of paper, "
                           "leaving out the background around it. The original photo is "
                           "kept unchanged in the package.")
    if turned:
        document.add_issue("photo-turned", f"The photo was turned {turned}° so that its "
                           "text stands upright.")
    if not document.blocks:
        raise ConversionError("Nothing could be read from this picture.")
    return document


def _open(path: Path) -> Image.Image:
    try:
        with Image.open(path) as picture:
            if picture.width * picture.height > MAX_PIXELS:
                raise ConversionError("This picture is too large to read safely "
                                      f"({picture.width} × {picture.height} pixels).")
            picture.load()
            return picture.copy()
    except ConversionError:
        raise
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError):
        raise ConversionError("This picture is damaged or in an unknown format, so it "
                              "could not be opened.")
