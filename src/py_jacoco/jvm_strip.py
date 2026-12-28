"""Zero-dependency pure-Python comment and string-literal stripper for JVM languages.

Supports Java, Kotlin, Scala, and Groovy:
- Preserves newline count so line-anchored parsing stays aligned.
- Strips ``//`` line comments and ``/* ... */`` block comments (with nested block-comment
  support for Kotlin and Scala).
- Strips single-quoted, double-quoted, and triple-quoted string/char literals while preserving
  interpolated code expressions (``${...}`` and ``$ident``) in Kotlin, Scala, and Groovy
  interpolated strings.
- Preserves backtick-quoted identifiers in Kotlin and Scala so ``//`` or ``/*`` inside
  backticks are never misread as comments.
"""

from __future__ import annotations

import re
from pathlib import PurePosixPath

_TOKEN_JAVA_RE = re.compile(
    r"""(?P<line>//[^\n]*)|(?P<block>/\*)|(?P<triple>"{3})|(?P<dquote>"(?:\\.|[^"\\\n])*")|(?P<squote>'(?:\\.|[^'\\\n])*')"""
)
_TOKEN_GROOVY_RE = re.compile(
    r"""(?P<line>//[^\n]*)|(?P<block>/\*)|(?P<triple>"{3})|(?P<tsquote>'{3})|(?P<dquote>"(?:\\.|[^"\\\n])*")|(?P<squote>'(?:\\.|[^'\\\n])*')"""
)
_TOKEN_KOTLIN_RE = re.compile(
    r"""(?P<backtick>`[^`\n]+`)|(?P<line>//[^\n]*)|(?P<block>/\*)|(?P<triple>"{3})|(?P<dquote>"(?:\\.|[^"\\\n])*")|(?P<squote>'(?:\\u[0-9a-fA-F]{4}|\\.|[^'\\\n])')"""
)
_TOKEN_SCALA_RE = re.compile(
    r"""(?P<backtick>`[^`\n]+`)|(?P<line>//[^\n]*)|(?P<block>/\*)|(?P<triple>"{3})|(?P<dquote>"(?:\\.|[^"\\\n])*")|(?P<squote>'(?:\\u[0-9a-fA-F]{4}|\\.|[^'\\\n])')"""
)

_IDENT_START_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")

_EXT_TO_LANG: dict[str, str] = {
    ".java": "java",
    ".kt": "kotlin",
    ".kts": "kotlin",
    ".scala": "scala",
    ".sc": "scala",
    ".groovy": "groovy",
}


def language_hint_from_path(rel_path: str) -> str:
    """Infer JVM language (``java``, ``kotlin``, ``scala``, ``groovy``) from a file path."""
    return _EXT_TO_LANG.get(PurePosixPath(rel_path).suffix.lower(), "java")


def _blank_preserving_newlines(segment: str) -> str:
    nl = segment.count("\n")
    return "\n" * nl if nl else " "


def _scan_block_comment(text: str, start: int, *, nested: bool) -> tuple[str, int]:
    length = len(text)
    if not nested:
        end = text.find("*/", start + 2)
        nxt = length if end == -1 else end + 2
        return _blank_preserving_newlines(text[start:nxt]), nxt

    depth = 1
    idx = start + 2
    newlines = 0
    while idx < length and depth > 0:
        nxt_open = text.find("/*", idx)
        nxt_close = text.find("*/", idx)
        if nxt_close == -1:
            newlines += text[idx:].count("\n")
            idx = length
            break
        if nxt_open != -1 and nxt_open < nxt_close:
            newlines += text[idx:nxt_open].count("\n")
            depth += 1
            idx = nxt_open + 2
        else:
            newlines += text[idx:nxt_close].count("\n")
            depth -= 1
            idx = nxt_close + 2
    return ("\n" * newlines if newlines else " "), idx


def _scan_triple_quote(text: str, start: int, delim: str, *, allow_escapes: bool) -> tuple[str, int]:
    length = len(text)
    idx = start + 3
    if not allow_escapes:
        end = text.find(delim, idx)
        if end == -1:
            return text[idx:], length
        # Kotlin/Scala allow trailing quotes immediately before closing `"""` (e.g. `""""hi""""`)
        close_end = end + 3
        if delim == '"""':
            while close_end < length and text[close_end] == '"':
                close_end += 1
            return text[idx : close_end - 3], close_end
        return text[idx:end], close_end

    while idx < length:
        ch = text[idx]
        if ch == "\\" and idx + 1 < length:
            idx += 2
            continue
        if text.startswith(delim, idx):
            return text[start + 3 : idx], idx + 3
        idx += 1
    return text[start + 3 :], length


def _extract_interpolated_code(inner: str, language: str) -> str:
    """Blank literal text inside an interpolated string while keeping ``${...}`` and ``$ident``."""
    if "$" not in inner:
        return _blank_preserving_newlines(inner)

    out: list[str] = []
    idx = 0
    length = len(inner)
    while idx < length:
        dollar = inner.find("$", idx)
        if dollar == -1:
            out.append(_blank_preserving_newlines(inner[idx:]))
            break

        # Skip escaped `\$` (in Groovy/Kotlin double-quoted strings)
        bs_count = 0
        back = dollar - 1
        while back >= idx and inner[back] == "\\":
            bs_count += 1
            back -= 1
        if bs_count % 2 == 1:
            out.append(_blank_preserving_newlines(inner[idx : dollar + 1]))
            idx = dollar + 1
            continue

        out.append(_blank_preserving_newlines(inner[idx:dollar]))
        if dollar + 1 >= length:
            out.append(" ")
            break

        nxt = inner[dollar + 1]
        if nxt == "$":
            out.append(" ")
            idx = dollar + 2
            continue

        if nxt == "{":
            # Scan balanced `${ ... }` expression
            depth = 1
            j = dollar + 2
            while j < length and depth > 0:
                c = inner[j]
                if c == '"':
                    j += 1
                    while j < length:
                        if inner[j] == "\\" and j + 1 < length:
                            j += 2
                            continue
                        if inner[j] == '"':
                            j += 1
                            break
                        j += 1
                    continue
                if c == "'":
                    j += 1
                    while j < length:
                        if inner[j] == "\\" and j + 1 < length:
                            j += 2
                            continue
                        if inner[j] == "'":
                            j += 1
                            break
                        j += 1
                    continue
                if c == "{":
                    depth += 1
                elif c == "}":
                    depth -= 1
                j += 1
            expr_end = j - 1 if depth == 0 else j
            expr = inner[dollar + 2 : expr_end]
            out.append(" ")
            out.append(strip_jvm_comments_and_strings(expr, language=language))
            out.append(" ")
            idx = j
            continue

        m = _IDENT_START_RE.match(inner, dollar + 1)
        if m:
            out.append(" ")
            out.append(m.group(0))
            out.append(" ")
            idx = m.end()
        else:
            out.append(" ")
            idx = dollar + 1

    return "".join(out)


def strip_jvm_comments_and_strings(
    text: str,
    *,
    language: str = "java",
    rel_path: str | None = None,
) -> str:
    """Strip comments and string/character literals from Java, Kotlin, Scala, or Groovy source.

    Preserves line count and keeps interpolated expressions (``${...}``, ``$ident``) in
    Kotlin/Scala/Groovy interpolated strings.
    """
    cleaned = text.lstrip("\ufeff")
    if not cleaned:
        return ""

    lang = language_hint_from_path(rel_path) if rel_path is not None else language.lower()
    if lang == "kotlin":
        token_re = _TOKEN_KOTLIN_RE
        nested_block = True
        interpolated = True
        triple_escapes = False
    elif lang == "scala":
        token_re = _TOKEN_SCALA_RE
        nested_block = True
        interpolated = True
        triple_escapes = False
    elif lang == "groovy":
        token_re = _TOKEN_GROOVY_RE
        nested_block = False
        interpolated = True
        triple_escapes = True
    else:
        token_re = _TOKEN_JAVA_RE
        nested_block = False
        interpolated = False
        triple_escapes = True

    out: list[str] = []
    cursor = 0
    length = len(cleaned)

    while cursor < length:
        match = token_re.search(cleaned, cursor)
        if match is None:
            out.append(cleaned[cursor:])
            break

        start = match.start()
        if start > cursor:
            out.append(cleaned[cursor:start])

        kind = match.lastgroup
        if kind == "backtick":
            out.append(match.group(0))
            cursor = match.end()
        elif kind == "line":
            out.append(" ")
            cursor = match.end()
        elif kind == "block":
            replacement, cursor = _scan_block_comment(cleaned, start, nested=nested_block)
            out.append(replacement)
        elif kind == "triple":
            inner, cursor = _scan_triple_quote(cleaned, start, '"""', allow_escapes=triple_escapes)
            if interpolated:
                out.append(_extract_interpolated_code(inner, lang))
            else:
                out.append(_blank_preserving_newlines(inner))
        elif kind == "tsquote":
            inner, cursor = _scan_triple_quote(cleaned, start, "'''", allow_escapes=True)
            out.append(_blank_preserving_newlines(inner))
        elif kind == "dquote":
            raw_dq = match.group(0)
            inner = raw_dq[1:-1]
            if interpolated:
                out.append(_extract_interpolated_code(inner, lang))
            else:
                out.append(" ")
            cursor = match.end()
        elif kind == "squote":
            out.append(" ")
            cursor = match.end()
        else:
            out.append(match.group(0))
            cursor = match.end()

    return "".join(out)
