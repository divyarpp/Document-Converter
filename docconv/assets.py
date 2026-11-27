"""assets.py - checks images and stores them in the package's assets folder.

Images are stored byte-for-byte as found, never re-compressed, so no
quality is lost. Identical images are stored once.
"""

from io import BytesIO
from pathlib import Path

from PIL import Image as PILImage

from .checksums import sha256_of_bytes
from .errors import ConversionError
from .model import Asset, Document

MAX_IMAGE_BYTES = 30 * 1024 * 1024

# Pillow's format name -> (file extension, media type)
_FORMATS = {
    "PNG": ("png", "image/png"),
    "JPEG": ("jpg", "image/jpeg"),
    "GIF": ("gif", "image/gif"),
    "BMP": ("bmp", "image/bmp"),
    "TIFF": ("tiff", "image/tiff"),
    "WEBP": ("webp", "image/webp"),
}


def add_image_bytes(document: Document, data: bytes, assets_dir: Path,
                    name_hint: str) -> Asset:
    """Validate an image, save it, and register it. Raises ConversionError."""
    if len(data) > MAX_IMAGE_BYTES:
        raise ConversionError(f"The image '{name_hint}' is larger than 30 MB "
                              "and was not included.")

    digest = sha256_of_bytes(data)
    for existing in document.assets:
        if existing.sha256 == digest:
            return existing                      # same picture already stored

    try:
        with PILImage.open(BytesIO(data)) as picture:
            image_format = picture.format
            width, height = picture.size
            picture.verify()                     # reads it fully; detects damage
    except Exception:                            # Pillow raises many error types
        raise ConversionError(f"The image '{name_hint}' is damaged or in an unknown "
                              "format, so it was not included.")

    if image_format not in _FORMATS:
        raise ConversionError(f"The image '{name_hint}' is in {image_format} format, "
                              "which DocConv cannot keep yet.")

    extension, media_type = _FORMATS[image_format]
    asset_id = document.next_asset_id()
    assets_dir.mkdir(parents=True, exist_ok=True)
    (assets_dir / f"{asset_id}.{extension}").write_bytes(data)

    asset = Asset(id=asset_id, path=f"assets/{asset_id}.{extension}",
                  media_type=media_type, width_px=width, height_px=height,
                  size_bytes=len(data), sha256=digest)
    document.assets.append(asset)
    return asset


def add_image_file(document: Document, path: Path, assets_dir: Path) -> Asset:
    return add_image_bytes(document, path.read_bytes(), assets_dir, path.name)