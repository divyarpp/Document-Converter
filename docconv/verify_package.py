r"""verify_package.py - checks a DocConv package (.zip) the way BharatDocs would read it.

Run from C:\dev\docconv:
    python verify_package.py output\phase3_notes.zip

Works for every package DocConv makes: JSON (document.json), XML
(document.xml) and Markdown (document.md).

It unzips into a temporary folder, a different place from where the
package was built, so it also proves that relative paths still work.
"""

import hashlib
import json
import re
import sys
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from collections import Counter
from pathlib import Path, PurePosixPath


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify(zip_path: Path) -> list[str]:
    problems: list[str] = []
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        with zipfile.ZipFile(zip_path) as archive:
            for name in archive.namelist():
                if name.startswith("/") or ".." in PurePosixPath(name).parts or ":" in name:
                    return [f"Unsafe path inside the ZIP: {name}"]
            damaged = archive.testzip()
            if damaged:
                return [f"Damaged file inside the ZIP: {damaged}"]
            archive.extractall(tmp)

        entries = list(Path(tmp).iterdir())
        if len(entries) != 1 or not entries[0].is_dir():
            return ["The ZIP should contain exactly one top-level folder."]
        root = entries[0]

        manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
        for entry in manifest["files"]:
            file = root / entry["path"]
            if not file.is_file():
                problems.append(f"Listed in manifest but missing: {entry['path']}")
            elif sha256_of(file) != entry["sha256"]:
                problems.append(f"Fingerprint mismatch: {entry['path']}")

        main = root / manifest["main_file"]
        if main.suffix == ".md":
            problems += check_markdown(main, root)
            print(f"Main file   : {manifest['main_file']} (Markdown)")
            print(f"Files       : {len(manifest['files'])} listed in manifest")
            return problems
        if main.suffix == ".xml":
            document = xml_to_dict(ET.parse(main).getroot())
        else:
            document = json.loads(main.read_text(encoding="utf-8"))
        problems += check_document(document, root)
        print_summary(manifest, document)
    return problems


_LISTS = {"blocks", "items", "cells", "runs", "references", "assets", "issues",
          "detected_fields"}


def xml_to_dict(element) -> dict:
    """Read DocConv's XML back into the same shape as document.json (as text)."""
    result = dict(element.attrib)
    for child in element:
        if child.tag in _LISTS:
            result[child.tag] = [xml_to_dict(item) if len(item) or item.attrib
                                 else item.text for item in child]
        elif len(child) or child.attrib:
            result[child.tag] = xml_to_dict(child)
        else:
            result[child.tag] = child.text or ""
    return result


def check_markdown(main: Path, root: Path) -> list[str]:
    """Every picture the Markdown file shows must be inside the package."""
    problems = []
    text = main.read_text(encoding="utf-8")
    for target in re.findall(r"!\[[^\]]*\]\((assets/[^)\s]+)\)", text):
        if not (root / target).is_file():
            problems.append(f"Picture link does not resolve: {target}")
    return problems


def check_document(document: dict, root: Path) -> list[str]:
    problems: list[str] = []

    asset_ids = set()
    for asset in document.get("assets", []):
        asset_ids.add(asset["id"])
        if not (root / asset["path"]).is_file():
            problems.append(f"Asset path does not resolve: {asset['path']}")

    block_ids = set()
    for number, block in enumerate(document.get("blocks", []), start=1):
        expected = f"b{number:04d}"
        if block["id"] != expected:
            problems.append(f"Block {block['id']} is out of order (expected {expected})")
        block_ids.add(block["id"])
        asset_id = block.get("asset_id")
        if asset_id and asset_id not in asset_ids:
            problems.append(f"Block {block['id']} points to a missing asset {asset_id}")

    for block in document.get("blocks", []):
        for key in ("caption_id", "caption_of"):
            target = block.get(key)
            if target and target not in block_ids:
                problems.append(f"Block {block['id']}: {key} points to missing {target}")

    for issue in document.get("issues", []):
        if issue.get("block_id") and issue["block_id"] not in block_ids:
            problems.append(f"Issue {issue['code']} points to missing {issue['block_id']}")
    return problems


def print_summary(manifest: dict, document: dict) -> None:
    types = Counter(block["type"] for block in document.get("blocks", []))
    type_text = ", ".join(f"{count} {name}" for name, count in types.items())
    print(f"Document ID : {document['id']}")
    print(f"Source file : {document['provenance']['source_filename']}")
    print(f"Blocks      : {len(document.get('blocks', []))} ({type_text})")
    print(f"Assets      : {len(document.get('assets', []))}")
    print(f"Files       : {len(manifest['files'])} listed in manifest")
    print(f"Issues      : {len(document.get('issues', []))}")
    for issue in document.get("issues", []):
        print(f"   - [{issue['code']}] {issue['message']}")


def main() -> int:
    if len(sys.argv) != 2:
        print("Usage: python verify_package.py <package.zip>")
        return 2
    try:
        problems = verify(Path(sys.argv[1]))
    except (OSError, zipfile.BadZipFile, json.JSONDecodeError, KeyError) as exc:
        print(f"FAILED: {type(exc).__name__}: {exc}")
        return 1

    print()
    if problems:
        print("PROBLEMS FOUND:")
        for problem in problems:
            print(f"   - {problem}")
        return 1
    print("PACKAGE OK: main file reads, all files present, fingerprints match, "
          "references resolve.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
