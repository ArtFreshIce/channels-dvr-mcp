from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import strategies as st

from channels_dvr_mcp.errors import ChannelsError
from channels_dvr_mcp.text import clean_list, clean_text, fold, normalize_query, sanitize_log


def test_clean_text_strips_controls_bidi_and_collapses_space() -> None:
    raw = "Hello\x00 \u202eWorld\u200b\n\t  again\x7f"
    assert clean_text(raw, 100) == "Hello World again"


def test_clean_text_truncates_with_ellipsis() -> None:
    out = clean_text("a" * 50, 10)
    assert out is not None
    assert len(out) == 10
    assert out.endswith("\u2026")


@pytest.mark.parametrize("value", [None, 5, [], "", "   ", "\x00\u200b"])
def test_clean_text_returns_none_for_empty_or_non_strings(value: object) -> None:
    assert clean_text(value, 10) is None


def test_clean_text_normalizes_unicode() -> None:
    assert clean_text("e\u0301", 10) == "\u00e9"


def test_clean_list_filters_and_caps() -> None:
    assert clean_list(["a", None, "  ", "b", "c"], 2, 10) == ["a", "b"]
    assert clean_list("not a list", 2, 10) == []


def test_fold_is_case_and_accent_insensitive() -> None:
    assert fold("Caf\u00e9") == fold("CAFE\u0301") == fold("cafe\u0301")


def test_normalize_query_literal_not_regex() -> None:
    assert normalize_query("  Mystery.*  ") == "mystery.*"


@pytest.mark.parametrize("bad", ["", "   ", "x" * 201, "\x00"])
def test_normalize_query_bounds(bad: str) -> None:
    with pytest.raises(ChannelsError):
        normalize_query(bad)


def test_sanitize_log_neutralizes_injection() -> None:
    out = sanitize_log("ok\r\nFAKE LOG LINE\x1b[31m")
    assert "\n" not in out
    assert "\r" not in out
    assert "\x1b" not in out
    assert "\\x0a" in out


def test_sanitize_log_truncates() -> None:
    assert len(sanitize_log("a" * 1000, 50)) == 50


@given(st.text())
def test_clean_text_never_emits_control_characters(value: str) -> None:
    out = clean_text(value, 500)
    if out is not None:
        assert all(ord(c) >= 0x20 and not 0x7F <= ord(c) <= 0x9F for c in out)
        assert len(out) <= 500
