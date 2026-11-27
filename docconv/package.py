"""package.py - builds the portable package (a ZIP) around a converted document.

Inside the ZIP:
    <name>/document.json      the converted document (the main output)
    <name>/manifest.json      every file, with its role and fingerprint
    <name>/original/<file>    the untouched input file
    <name>/assets/...         extracted images
All paths are relative, so the package works wherever it is unzipped.
"""

import json
import shutil
import zipfile
from datetime import datetime, timezone
from pathlib import Path

from . import APP_NAME, APP_VERSION
from .checksums import sha256_of_file
from .files import safe_filename
from .model import Document

PACKAGE_VERSION = "1.0"

_MEDIA_TYPES = {
    ".json": "application/json", ".xml": "application/xml",
    ".md": "text/markdown", ".markdown": "text/markdown",
    ".html": "text/html", ".txt": "text/plain", ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
    ".gif": "image/gif", ".bmp": "image/bmp", ".tiff": "image/tiff",
    ".webp": "image/webp",
}


def build_package(document: Document, original_path: Path, package_dir: Path,
                  main_file: str, zip_path: Path) -> Path:
    original_dir = package_dir / "original"
    original_dir.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(original_path, original_dir /
                    safe_filename(original_path.stem, original_path.suffix.lower()))

    files = []
    for file in _all_files(package_dir):
        relative = file.relative_to(package_dir).as_posix()
        if relative.startswith("original/"):
            role = "original"
        elif relative.startswith("assets/"):
            role = "asset"
        elif relative == main_file:
            role = "output"
        else:
            role = "other"
        files.append({
            "path": relative,
            "role": role,
            "media_type": _MEDIA_TYPES.get(file.suffix.lower(), "application/octet-stream"),
            "size_bytes": file.stat().st_size,
            "sha256": sha256_of_file(file),
        })

    manifest = {
        "package_format": "docconv-package",
        "package_version": PACKAGE_VERSION,
        "document_id": document.id,
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "created_by": f"{APP_NAME} {APP_VERSION}",
        "main_file": main_file,
        "issue_count": len(document.issues),
        "files": files,
    }
    (package_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8", newline="\n")

    folder = zip_path.stem
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for file in _all_files(package_dir):
            archive.write(file, f"{folder}/{file.relative_to(package_dir).as_posix()}")
    return zip_path


def _all_files(folder: Path) -> list[Path]:
    return sorted(path for path in folder.rglob("*") if path.is_file())