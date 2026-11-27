"""export_json.py - writes the document model as JSON."""

import json
from pathlib import Path

from .model import Document


def document_to_json(document: Document) -> str:
    # ensure_ascii=False keeps characters such as ° readable.
    # allow_nan=False guarantees strictly valid JSON.
    return json.dumps(document.to_dict(), ensure_ascii=False, indent=2, allow_nan=False)


def write_json(document: Document, path: Path) -> str:
    text = document_to_json(document)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    return text