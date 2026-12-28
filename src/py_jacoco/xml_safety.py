"""Entity- and DTD-safe stdlib XML parsing helpers for JaCoCo, Scoverage, and pom.xml."""

from __future__ import annotations

import codecs
import re
import xml.etree.ElementTree as ET
from typing import NoReturn
from xml.parsers import expat

_ENTITY_RE = re.compile(r"<!\s*ENTITY\b", re.IGNORECASE)
_DOCTYPE_RE = re.compile(r"<!\s*DOCTYPE\b[^>]*>", re.IGNORECASE | re.DOTALL)
_REMAINING_DOCTYPE_RE = re.compile(r"<!\s*DOCTYPE\b", re.IGNORECASE)
_SAFE_JACOCO_DOCTYPE_RE = re.compile(
    r"""^<!DOCTYPE\s+report\s+PUBLIC\s+(["'])-//JACOCO//DTD Report [0-9.]+//EN\1\s+(["'])report\.dtd\2\s*>$""",
    re.IGNORECASE,
)


def _reject_xml(label: str) -> NoReturn:
    raise ValueError(f"XML contains forbidden {label} declaration")


def decode_xml_bytes(raw: bytes) -> str:
    """Decode XML bytes supporting UTF-8, UTF-16 (LE/BE, with or without BOM), and UTF-32."""
    encoding = "utf-8-sig"
    if raw.startswith((codecs.BOM_UTF32_LE, codecs.BOM_UTF32_BE)):
        encoding = "utf-32"
    elif raw.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        encoding = "utf-16"
    elif raw.startswith(codecs.BOM_UTF8):
        encoding = "utf-8-sig"
    elif raw.startswith(b"\x00\x00\x00<") or raw.startswith(b"\x00\x00\x00 "):
        encoding = "utf-32-be"
    elif raw.startswith(b"<\x00\x00\x00") or raw.startswith(b" \x00\x00\x00"):
        encoding = "utf-32-le"
    elif raw.startswith(b"\x00<") or raw.startswith(b"\x00 "):
        encoding = "utf-16-be"
    elif raw.startswith(b"<\x00") or raw.startswith(b" \x00"):
        encoding = "utf-16-le"

    try:
        return raw.decode(encoding).lstrip("\ufeff")
    except UnicodeDecodeError as exc:
        raise ValueError(f"Malformed XML encoding ({encoding}): {exc}") from exc


def _parse_with_strict_expat(cleaned_xml: str) -> ET.Element:
    """Parse XML through expat with all DTD and entity callbacks hard-disabled."""
    builder = ET.TreeBuilder()
    parser = expat.ParserCreate()
    parser.buffer_text = True
    parser.StartDoctypeDeclHandler = lambda *_args: _reject_xml("<!DOCTYPE>")
    parser.EntityDeclHandler = lambda *_args: _reject_xml("<!ENTITY>")
    parser.UnparsedEntityDeclHandler = lambda *_args: _reject_xml("<!ENTITY>")
    parser.ExternalEntityRefHandler = lambda *_args: _reject_xml("external entity")
    parser.StartElementHandler = builder.start
    parser.EndElementHandler = builder.end
    parser.CharacterDataHandler = builder.data

    try:
        parser.Parse(cleaned_xml, True)
    except expat.ExpatError as exc:
        raise ValueError(f"Malformed XML: {exc}") from exc
    return builder.close()


def parse_xml_safe(content: str | bytes, *, allow_jacoco_dtd: bool = False) -> ET.Element:
    """Parse XML strictly rejecting XML entity declarations and unsafe DOCTYPE constructs.

    Decodes UTF-8, UTF-16 (LE/BE), and UTF-32 inputs before inspection and enforces hard-disabled
    expat DTD/entity handlers as defense-in-depth.

    Standard JaCoCo reports include ``<!DOCTYPE report PUBLIC "-//JACOCO//DTD Report 1.1//EN" "report.dtd">``
    (with single or double quotes and optional multiline whitespace). When ``allow_jacoco_dtd=True``,
    at most one matching benign JaCoCo public DTD declaration is stripped prior to parsing, while any
    ``<!ENTITY``, internal DTD subset (``[...]``), unrecognized PUBLIC ID, non-``report.dtd`` URI,
    mismatched quotes, multiple ``<!DOCTYPE`` declarations, or external ``SYSTEM`` DTD raises ``ValueError``.
    """
    text = decode_xml_bytes(content) if isinstance(content, bytes) else content.lstrip("\ufeff")

    if _ENTITY_RE.search(text):
        _reject_xml("<!ENTITY>")

    doctype_count = 0

    def _validate_doctype(match: re.Match[str]) -> str:
        nonlocal doctype_count
        doctype_count += 1
        if doctype_count > 1:
            raise ValueError("XML contains multiple forbidden <!DOCTYPE> declarations")
        decl = match.group(0)
        if "[" in decl:
            raise ValueError("XML contains forbidden internal DTD subset")
        if allow_jacoco_dtd and _SAFE_JACOCO_DOCTYPE_RE.match(decl.strip()):
            return ""
        _reject_xml("<!DOCTYPE>")

    cleaned = _DOCTYPE_RE.sub(_validate_doctype, text)
    if _REMAINING_DOCTYPE_RE.search(cleaned):
        _reject_xml("<!DOCTYPE>")

    return _parse_with_strict_expat(cleaned)


def local_tag(tag: str) -> str:
    """Strip XML namespace URI prefix from an ElementTree tag."""
    if "}" in tag:
        return tag.rsplit("}", 1)[1]
    return tag
