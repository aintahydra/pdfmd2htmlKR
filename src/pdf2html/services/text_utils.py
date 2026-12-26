"""Shared text analysis and cleanup utilities for PDF and Markdown parsers."""

from __future__ import annotations

import re

_HANGUL_RE = re.compile(r"[\uac00-\ud7a3\u3130-\u318f]")
_LETTER_RE = re.compile(r"[A-Za-z\u00c0-\u024f\u0400-\u04ff\u3040-\u30ff\u4e00-\u9fff\uac00-\ud7a3]")
_URL_ONLY_RE = re.compile(r"^\s*https?://\S+\s*$")
_LIST_PREFIX_RE = re.compile(
    r"^\s*(?:[•●◦▪▫▸▹\-–—*]|\(?[0-9]{1,3}[.)]|\(?[a-zA-Z][.)])\s+"
)


def is_mostly_korean(text: str, threshold: float = 0.60) -> bool:
    """Return True if text contains enough letters and is predominantly Hangul."""
    letters = _LETTER_RE.findall(text)
    if len(letters) < 3:
        return False
    hangul = _HANGUL_RE.findall(text)
    return (len(hangul) / len(letters)) > threshold


def is_non_translatable_symbols(text: str) -> bool:
    """Return True if text has no alphabetic/CJK/Hangul letters or is a bare URL."""
    stripped = text.strip()
    if not stripped:
        return True
    if _URL_ONLY_RE.match(stripped):
        return True
    return len(_LETTER_RE.findall(stripped)) == 0


def should_skip_translation(text: str, kind: str) -> bool:
    """Determine whether a content block should bypass translation."""
    if kind in ("code", "image"):
        return True
    if is_non_translatable_symbols(text):
        return True
    if is_mostly_korean(text):
        return True
    return False


def is_list_item_text(text: str) -> bool:
    """Return True if text begins with a common bullet or numbered list prefix."""
    return bool(_LIST_PREFIX_RE.match(text))


def repair_line_breaks(lines: list[str]) -> str:
    """Merge wrapped PDF lines into fluent prose while repairing end-of-line hyphens."""
    cleaned = [line.strip() for line in lines if line and line.strip()]
    if not cleaned:
        return ""

    parts: list[str] = [cleaned[0]]
    for nxt in cleaned[1:]:
        prev = parts[-1]
        # Join soft hyphenated English word wraps (e.g., "algo-" + "rithm" -> "algorithm")
        if (
            len(prev) >= 2
            and prev.endswith("-")
            and prev[-2].isalpha()
            and nxt
            and nxt[0].islower()
        ):
            parts[-1] = prev[:-1] + nxt
        else:
            parts.append(" " + nxt)

    text = "".join(parts)
    return re.sub(r"[ \t]{2,}", " ", text).strip()
