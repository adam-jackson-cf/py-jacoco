"""Entity-safe stdlib XML parsing helpers for JaCoCo, Scoverage, and pom.xml."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET

_ENTITY_RE = re.compile(rb"<!ENTITY\b", re.IGNORECASE)
_DOCTYPE_RE = re.compile(rb"<!DOCTYPE\b[^>]*>", re.IGNORECASE | re.DOTALL)
_SAFE_JACOCO_DOCTYPE_RE = re.compile(
    rb'^<!DOCTYPE\s+report\s+PUBLIC\s+"-//JACOCO//DTD Report [0-9.]+//EN"\s+"report\.dtd"\s*>$',
    re.IGNORECASE,
)


def parse_xml_safe(content: str | bytes, *, allow_jacoco_dtd: bool = False) -> ET.Element:
    """Parse XML strictly rejecting XML entity declarations and unsafe DOCTYPE constructs.

    Standard JaCoCo reports include ``<!DOCTYPE report PUBLIC "-//JACOCO//DTD Report 1.1//EN" "report.dtd">``.
    When ``allow_jacoco_dtd=True``, that exact benign public DTD declaration is stripped prior to parsing,
    while any ``<!ENTITY``, internal DTD subset (``[...]``), or external ``SYSTEM`` DTD raises ``ValueError``.
    """
    raw = content.encode("utf-8") if isinstance(content, str) else content

    if _ENTITY_RE.search(raw):
        raise ValueError("XML contains forbidden <!ENTITY> declaration")

    def _validate_doctype(match: re.Match[bytes]) -> bytes:
        decl = match.group(0)
        if b"[" in decl:
            raise ValueError("XML contains forbidden internal DTD subset")
        if allow_jacoco_dtd and _SAFE_JACOCO_DOCTYPE_RE.match(decl.strip()):
            return b""
        raise ValueError("XML contains forbidden <!DOCTYPE> declaration")

    cleaned = _DOCTYPE_RE.sub(_validate_doctype, raw)
    # Catch truncated/unclosed <!DOCTYPE with internal subset
    if re.search(rb"<!DOCTYPE\b", cleaned, re.IGNORECASE):
        raise ValueError("XML contains malformed or forbidden <!DOCTYPE> declaration")

    try:
        return ET.fromstring(cleaned)
    except ET.ParseError as exc:
        raise ValueError(f"Malformed XML: {exc}") from exc


def local_tag(tag: str) -> str:
    """Strip XML namespace URI prefix from an ElementTree tag."""
    if "}" in tag:
        return tag.rsplit("}", 1)[1]
    return tag
