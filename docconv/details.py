"""details.py - the optional details a person types in before converting.

These are kept apart from what DocConv read in the file (source_metadata)
and what it detected (detected_fields): in JSON and XML they are the
"user_metadata" section. They are never filled in automatically.

Where they appear:
  JSON, XML   user_metadata, field by field
  Word        the file's properties (File > Info): title, subject, keywords,
              category, version, comments
  Markdown    a "front matter" block at the top, which note-taking and
              search tools read as the document's details
  Web page    <meta> lines in the page's head (not shown on the page)
  Plain text  not included: plain text holds only the document's words
"""

import json
import re

from .model import UserMetadata

# (field name in UserMetadata, label shown in the window, longest allowed)
FIELDS = [
    ("title", "Title", 200),
    ("subject", "Subject", 200),
    ("topic", "Topic", 200),
    ("class_level", "Class / grade", 100),
    ("board", "Board", 100),
    ("edition", "Edition", 100),
    ("notes", "Notes", 2000),
]
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def clean_details(values: dict[str, str]) -> UserMetadata:
    """Tidy what was typed: trim spaces, drop control characters, keep empty as None.

    Only Notes may hold several lines; other fields become one line.
    """
    cleaned = {}
    for name, _, longest in FIELDS:
        text = _CONTROL.sub("", values.get(name) or "").replace("\r\n", "\n")
        if name != "notes":
            text = " ".join(text.split())
        text = text.strip()[:longest]
        cleaned[name] = text or None
    return UserMetadata(**cleaned)


def filled_count(details: UserMetadata | None) -> int:
    if details is None:
        return 0
    return sum(1 for name, _, _ in FIELDS if getattr(details, name))


def front_matter(details: UserMetadata | None) -> str:
    """A YAML front matter block for Markdown, or "" when nothing was entered.

    Each value is written in double quotes with JSON's escapes, which YAML
    reads exactly, so quotes, colons and new lines in a value are safe.
    """
    if not filled_count(details):
        return ""
    lines = ["---"]
    for name, _, _ in FIELDS:
        value = getattr(details, name)
        if value:
            lines.append(f"{name}: {json.dumps(value, ensure_ascii=False)}")
    lines.append("---")
    return "\n".join(lines) + "\n\n"
