"""postprocess.py - checks and links that apply to every kind of document.

Runs after a reader has built the document, whatever the source format:

1. Captions: a paragraph that starts like "Figure 1.2:" or "Table 3 -"
   becomes a caption, linked to the picture or table right next to it.
2. References: "see Figure 1.2" in the text is linked to that figure.
   A mention with no matching caption is reported, never guessed.
3. Fields: lines such as "Patient ID : 6632" are recorded as detected
   fields, exactly as written and marked unverified.
4. Look-alike characters: a backtick before a number, often a rupee
   sign damaged by PDF conversion, is reported but not changed.
"""

import re

from .model import (Caption, DetectedField, Document, Heading, Image, ListBlock,
                    Paragraph, Reference, Table)

# "Figure 1.2", "Fig. 3", "FIG. 1.—", "Table 2A", "Plate IV" are all labels.
# OCR often misreads small capitals "FIG." as "Fic." or "Fiq.", so those count
# too when a full stop and a number follow. The text itself is never changed.
_KIND = r"(fig(?:ure)?s?\.?|fi[cq]s?\.|table|chart|diagram|graph|plate)"
_NUMBER = r"(\d+[A-Za-z]?(?:[.\-]\d+)*|(?-i:[IVXLC]+))"       # Roman: capitals only
_CAPTION_START = re.compile(rf"^{_KIND}\s*{_NUMBER}\s*(?:[.:\-–—]|$)", re.IGNORECASE)
_MENTION = re.compile(rf"\b{_KIND}\s*{_NUMBER}\b", re.IGNORECASE)

# "Label: value" or "Label : value". The label starts with a capital and has
# at most five words; the value is short. Times such as 10:30 never match
# because a label cannot start with a digit.
_FIELD = re.compile(r"^\s*([A-Z][A-Za-z0-9 .()/#&'-]{0,39}?)\s*[:：]\s*(\S.{0,119}?)\s*$")
_SEGMENT_SPLIT = re.compile(r"\t+|\s{3,}")
_GAP_BEFORE_COLON = re.compile(r"[ \t]+([:：])")   # "Patient ID<tab>: 6632" is one field
_MAX_LABEL_WORDS = 5

_RUPEE_LOOKALIKE = re.compile(r"`\s?\d")
_NEAR = 2          # a caption links to a picture or table at most this many blocks away


def finish_document(document: Document) -> None:
    """Run every shared step, in order."""
    _mark_captions(document)
    _link_captions(document)
    _link_references(document)
    _detect_fields(document)
    _check_lookalikes(document)


# ---------- Captions ----------

def _label_key(kind: str, number: str) -> tuple[str, str]:
    """'FIG. 1.' and 'Figure 1' must give the same key."""
    kind = kind.lower().rstrip(".s")
    if kind in ("fig", "figure", "figures", "fic", "fiq"):
        kind = "figure"
    return kind, number.rstrip(".-").lower()


def _shown_label(kind: str, number: str) -> str:
    key_kind, _ = _label_key(kind, number)
    return f"{key_kind.capitalize()} {number.rstrip('.-')}"


def _mark_captions(document: Document) -> None:
    """Turn paragraphs that start with a figure or table label into captions.

    A short heading such as "Table 3.1" is a caption too: documents converted
    from PDF often style captions as headings.
    """
    for index, block in enumerate(document.blocks):
        if type(block) is Paragraph:
            limit = 400
        elif type(block) is Heading:
            limit = 120
        else:
            continue
        if len(block.text) > limit:
            continue
        match = _CAPTION_START.match(block.text)
        if match:
            document.blocks[index] = Caption(
                id=block.id, source=block.source, text=block.text,
                label=_shown_label(match.group(1), match.group(2)))


def _caption_key(caption: Caption) -> tuple[str, str] | None:
    match = _CAPTION_START.match(caption.text)
    return _label_key(match.group(1), match.group(2)) if match else None


def _link_captions(document: Document) -> None:
    """Link each caption to the nearest unlinked picture or table."""
    blocks = document.blocks
    unlinked = 0
    for index, caption in enumerate(blocks):
        if not isinstance(caption, Caption) or caption.caption_of:
            continue
        key = _caption_key(caption)
        if key is None:
            continue
        wanted = Table if key[0] == "table" else Image
        target = (_nearest(blocks, index, caption, wanted, ordinary_only=True)
                  or _only_picture_on_page(blocks, caption, wanted)
                  or _nearest(blocks, index, caption, wanted, ordinary_only=False))
        if target is None:
            unlinked += 1
            continue
        caption.caption_of = target.id
        target.caption_id = caption.id
        if isinstance(target, Image):
            target.label = caption.label
    if unlinked:
        document.add_issue("caption-unlinked", f"{unlinked} caption(s) could not be "
                           "matched to a picture or table next to them. The caption text "
                           "was kept; check which picture or table it belongs to.")


def _ordinary(block) -> bool:
    """Whole-page scans and drawing place-holders are not what captions describe."""
    return getattr(block, "role", None) is None


def _nearest(blocks, index: int, caption: Caption, wanted, ordinary_only: bool):
    """The closest unlinked picture or table, looking before, then after."""
    for distance in range(1, _NEAR + 1):
        for position in (index - distance, index + distance):
            if 0 <= position < len(blocks):
                candidate = blocks[position]
                if (isinstance(candidate, wanted) and not candidate.caption_id
                        and _same_page(candidate, caption)
                        and (_ordinary(candidate) or not ordinary_only)):
                    return candidate
    return None


def _only_picture_on_page(blocks, caption: Caption, wanted):
    """On a page with a single unlinked ordinary picture or table, that one is meant."""
    if caption.source.page is None:
        return None
    found = [b for b in blocks if isinstance(b, wanted) and not b.caption_id
             and b.source.page == caption.source.page and _ordinary(b)]
    return found[0] if len(found) == 1 else None


def _same_page(a, b) -> bool:
    return a.source.page is None or b.source.page is None or a.source.page == b.source.page


# ---------- References such as "see Figure 2" ----------

def _link_references(document: Document) -> None:
    targets: dict[tuple[str, str], str] = {}
    for block in document.blocks:
        if isinstance(block, Caption):
            key = _caption_key(block)
            if key and key not in targets:
                targets[key] = block.caption_of or block.id
        elif isinstance(block, Image) and block.alt_text and not block.caption_id:
            match = _CAPTION_START.match(block.alt_text)     # e.g. Markdown alt text
            if match:
                key = _label_key(match.group(1), match.group(2))
                targets.setdefault(key, block.id)
                block.label = block.label or _shown_label(match.group(1), match.group(2))

    missing: list[str] = []
    for block in document.blocks:
        if type(block) is not Paragraph:
            continue
        for match in _MENTION.finditer(block.text):
            key = _label_key(match.group(1), match.group(2))
            target = targets.get(key)
            label = " ".join(match.group(0).split())
            block.references.append(Reference(label=label, target=target))
            if target is None and label not in missing:
                missing.append(label)
    if missing:
        shown = ", ".join(f"'{label}'" for label in missing[:5])
        more = f" and {len(missing) - 5} more" if len(missing) > 5 else ""
        document.add_issue("reference-unmatched", f"The text mentions {shown}{more}, "
                           "but no caption with that label was found, so the mention "
                           "could not be linked to a picture or table.")


# ---------- Label: value fields ----------

def _detect_fields(document: Document) -> None:
    for block in document.blocks:
        if isinstance(block, (Heading, Caption)):
            continue
        if isinstance(block, Paragraph):
            texts = [block.text]
        elif isinstance(block, ListBlock):
            texts = [item.text for item in block.items]
        else:
            continue
        for text in texts:
            for line in text.split("\n"):
                line = _GAP_BEFORE_COLON.sub(r" \1", line)
                for segment in _SEGMENT_SPLIT.split(line):
                    field = _field_of(segment)
                    if field:
                        document.detected_fields.append(DetectedField(
                            label=field[0], value=field[1], block_id=block.id,
                            source=block.source))


def _field_of(segment: str) -> tuple[str, str] | None:
    match = _FIELD.match(segment)
    if not match:
        return None
    label, value = match.group(1).strip(), match.group(2).strip()
    if len(label.split()) > _MAX_LABEL_WORDS or value.startswith("//"):
        return None                            # a sentence, or a web address
    return label, value


# ---------- Look-alike characters ----------

def _check_lookalikes(document: Document) -> None:
    count = sum(len(_RUPEE_LOOKALIKE.findall(text)) for text in _all_text(document))
    if count:
        document.add_issue("text-rupee-lookalike", f"{count} amount(s) are written with "
                           "a backtick (`) before the number. In documents converted from "
                           "PDF this is often the rupee sign (₹). DocConv did not change "
                           "it; check these amounts.")


def _all_text(document: Document):
    """Every piece of text in the document."""
    for block in document.blocks:
        if isinstance(block, ListBlock):
            yield from (item.text for item in block.items)
        elif isinstance(block, Table):
            yield from (cell.text for cell in block.cells)
        elif getattr(block, "text", None):
            yield block.text
