"""Sanitization of untrusted text (DVR metadata, user queries, log fields)."""

from __future__ import annotations

import re
import unicodedata

# C0/C1 controls (except tab/newline handled separately), bidi overrides/isolates, zero-width.
_BAD_CHARS = re.compile(
    "[\x00-\x08\x0b-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u2069\ufeff]"
)
_WS = re.compile(r"\s+")


def clean_text(value: object, max_len: int) -> str | None:
    """Return display-safe text: NFC normalized, control/bidi stripped, whitespace collapsed.

    Non-strings and empty results yield ``None``. Output is truncated to ``max_len``.
    """
    if not isinstance(value, str):
        return None
    text = unicodedata.normalize("NFC", value)
    text = _BAD_CHARS.sub("", text)
    text = _WS.sub(" ", text).strip()
    if not text:
        return None
    if len(text) > max_len:
        text = text[: max_len - 1].rstrip() + "\u2026"
    return text


def clean_list(value: object, max_items: int, max_len: int) -> list[str]:
    if not isinstance(value, list):
        return []
    out: list[str] = []
    for item in value:
        cleaned = clean_text(item, max_len)
        if cleaned is not None:
            out.append(cleaned)
        if len(out) >= max_items:
            break
    return out


def fold(text: str) -> str:
    """Case/accent-insensitive literal comparison key (never a regex)."""
    return unicodedata.normalize("NFKD", unicodedata.normalize("NFC", text)).casefold()


def normalize_query(query: str) -> str:
    """Validate and normalize a literal search query (1-200 chars after trimming)."""
    from .errors import ChannelsError, ErrorCode  # local import avoids a cycle at import time

    cleaned = clean_text(query, 10_000)
    if cleaned is None or len(cleaned) > 200:
        raise ChannelsError(
            ErrorCode.INVALID_ARGUMENT, "query must be 1-200 characters after trimming."
        )
    return fold(cleaned)


_LOG_UNSAFE = re.compile("[\x00-\x1f\x7f-\x9f\u2028\u2029]")


def sanitize_log(value: object, max_len: int = 200) -> str:
    """Neutralize CR/LF/terminal escapes in log values."""
    text = _LOG_UNSAFE.sub(lambda m: f"\\x{ord(m.group()):02x}", str(value))
    return text[:max_len]
