"""export_xml.py - writes the document model as XML.

The XML holds exactly what document.json holds, element for element, so a
program can read either one:

    <document schema_version="1.1" id="doc_...">
      <provenance>...</provenance>
      <blocks>
        <block id="b0001" type="heading"> <level>1</level> <text>...</text> ... </block>
      </blocks>
      ...
    </document>

Rules:
- Element names are the JSON names; each list item is named for its list
  (blocks -> block, cells -> cell, runs -> run, ...).
- 'id' and 'type' are attributes, so blocks are easy to find.
- A value the source did not state (JSON null) is left out, never invented.
- true and false are written as 'true' and 'false'; a box (bbox) as four
  numbers separated by spaces: x0 y0 x1 y1. Numbers keep every digit.
- Characters XML cannot hold are replaced with '�', and counted.
"""

import xml.etree.ElementTree as ET

from .export_common import clean_text
from .model import SCHEMA_VERSION, Document

_ITEM_NAMES = {
    "blocks": "block", "items": "item", "cells": "cell", "runs": "run",
    "references": "reference", "assets": "asset", "issues": "issue",
    "detected_fields": "field",
}
_ATTRIBUTES = ("id", "type")


def document_to_xml(document: Document) -> tuple[str, list[str]]:
    """Returns (xml, warnings)."""
    counter = [0]
    data = document.to_dict()
    root = ET.Element("document", {"schema_version": SCHEMA_VERSION})
    _fill(root, data, counter)
    ET.indent(root, space="  ")
    body = ET.tostring(root, encoding="unicode")
    text = '<?xml version="1.0" encoding="UTF-8"?>\n' + body + "\n"
    warnings = []
    if counter[0]:
        warnings.append(f"{counter[0]} control character(s) that XML cannot hold were "
                        "replaced with the symbol �. Check the original for "
                        "unusual symbols.")
    return text, warnings


def _fill(element: ET.Element, data: dict, counter: list[int]) -> None:
    for key, value in data.items():
        if value is None:
            continue
        if key in _ATTRIBUTES and not isinstance(value, (dict, list)):
            element.set(key, _text(value, counter))
            continue
        if key == "extractors" and isinstance(value, dict):
            child = ET.SubElement(element, key)
            for name, version in value.items():
                ET.SubElement(child, "extractor",
                              {"name": _text(name, counter)}).text = _text(version, counter)
            continue
        if key == "bbox" and isinstance(value, list):
            ET.SubElement(element, key).text = " ".join(str(v) for v in value)
            continue
        _add(element, key, value, counter)


def _add(parent: ET.Element, name: str, value, counter: list[int]) -> None:
    if isinstance(value, dict):
        child = ET.SubElement(parent, name)
        _fill(child, value, counter)
    elif isinstance(value, list):
        child = ET.SubElement(parent, name)
        item_name = _ITEM_NAMES.get(name, "item")
        for item in value:
            if item is not None:
                _add(child, item_name, item, counter)
    else:
        ET.SubElement(parent, name).text = _text(value, counter)


def _text(value, counter: list[int]) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    text, replaced = clean_text(str(value))
    counter[0] += replaced
    return text
