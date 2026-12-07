from __future__ import annotations

from datetime import UTC, datetime

import pytest
from hypothesis import given
from hypothesis import strategies as st

from channels_dvr_mcp.errors import ChannelsError, ErrorCode
from channels_dvr_mcp.timeutil import (
    UNIT_MAP,
    format_local,
    format_utc,
    load_zone,
    normalize_epoch,
    parse_rfc3339,
)


def test_job_times_are_seconds_but_updated_at_is_milliseconds() -> None:
    w: list[str] = []
    start = normalize_epoch("job", "start_time", 1_700_000_000, w)
    updated = normalize_epoch("job", "updated_at", 1_700_000_000_000, w)
    assert start == updated == datetime(2023, 11, 14, 22, 13, 20, tzinfo=UTC)
    assert w == []


def test_same_magnitude_is_not_guessed() -> None:
    """A seconds value in a millisecond field must NOT be silently reinterpreted."""
    w: list[str] = []
    assert normalize_epoch("episode", "created_at", 1_700_000_000, w) is None
    assert w == ["TIMESTAMP_OUT_OF_RANGE"]


def test_unknown_field_yields_warning_not_a_guess() -> None:
    w: list[str] = []
    assert normalize_epoch("job", "mystery", 1_700_000_000, w) is None
    assert w == ["UNKNOWN_TIME_UNIT"]


@pytest.mark.parametrize("bad", ["1700000000", True, [1], {"a": 1}])
def test_non_numeric_values_rejected(bad: object) -> None:
    w: list[str] = []
    assert normalize_epoch("job", "start_time", bad, w) is None
    assert w == ["TIMESTAMP_INVALID"]


@pytest.mark.parametrize("bad", [0, -5, 4_102_444_800 + 10**9, 1e30, float("inf")])
def test_implausible_values_rejected(bad: float) -> None:
    w: list[str] = []
    assert normalize_epoch("job", "start_time", bad, w) is None
    assert w
    assert w[0] == "TIMESTAMP_OUT_OF_RANGE"


def test_none_passes_through_without_warning() -> None:
    w: list[str] = []
    assert normalize_epoch("job", "start_time", None, w) is None
    assert w == []


def test_warnings_are_deduplicated_and_optional() -> None:
    w: list[str] = []
    normalize_epoch("job", "x", 1, w)
    normalize_epoch("job", "x", 1, w)
    assert w == ["UNKNOWN_TIME_UNIT"]
    assert normalize_epoch("job", "x", 1) is None  # no warnings list is fine


def test_unit_map_entries_declare_evidence() -> None:
    assert all(e.evidence in {"D", "C"} for e in UNIT_MAP.values())


def test_parse_rfc3339_accepts_offsets_and_z() -> None:
    assert parse_rfc3339("2026-12-07T01:00:00Z") == datetime(2026, 12, 7, 1, tzinfo=UTC)
    assert parse_rfc3339("2026-12-07T01:00:00-05:00") == datetime(2026, 12, 7, 6, tzinfo=UTC)
    assert parse_rfc3339(" 2026-12-07T01:00:00z ") == datetime(2026, 12, 7, 1, tzinfo=UTC)


@pytest.mark.parametrize("naive", ["2026-12-07T01:00:00", "2026-12-07"])
def test_parse_rfc3339_rejects_naive(naive: str) -> None:
    with pytest.raises(ChannelsError) as exc:
        parse_rfc3339(naive)
    assert exc.value.code is ErrorCode.INVALID_ARGUMENT


@pytest.mark.parametrize("bad", ["", "   ", "tomorrow", "x" * 100, "2026-13-45T00:00:00Z"])
def test_parse_rfc3339_rejects_garbage(bad: str) -> None:
    with pytest.raises(ChannelsError):
        parse_rfc3339(bad)


def test_format_helpers() -> None:
    dt = datetime(2026, 12, 7, 6, tzinfo=UTC)
    assert format_utc(dt) == "2026-12-07T06:00:00Z"
    assert format_utc(None) is None
    zone = load_zone("America/New_York")
    assert format_local(dt, zone) == "2026-12-07T01:00:00-05:00"
    assert format_local(dt, None) is None
    assert format_local(None, zone) is None
    assert load_zone(None) is None


@pytest.mark.parametrize(
    "bad", ["", "../etc/passwd", "/etc/localtime", ".hidden", "Not/AZone", "x" * 80]
)
def test_load_zone_rejects_bad_names(bad: str) -> None:
    with pytest.raises(ChannelsError) as exc:
        load_zone(bad)
    assert exc.value.code is ErrorCode.INVALID_ARGUMENT


@given(st.floats(allow_nan=True, allow_infinity=True) | st.integers() | st.text() | st.none())
def test_normalize_epoch_never_raises(value: object) -> None:
    result = normalize_epoch("job", "start_time", value, [])
    assert result is None or result.tzinfo is UTC
