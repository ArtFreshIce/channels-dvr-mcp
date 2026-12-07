"""Time parsing and field-specific epoch unit normalization (DESIGN.md sections 3.3 and 5.1)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .errors import ChannelsError, ErrorCode


class Unit(StrEnum):
    SECONDS = "s"
    MILLISECONDS = "ms"


@dataclass(frozen=True)
class UnitEntry:
    unit: Unit
    evidence: str  # D (documented example) or C (community)


# (resource, field) -> unit. Seeded from the official example payloads (DESIGN.md 3.3).
_MS = UnitEntry(Unit.MILLISECONDS, "D")
_S_D = UnitEntry(Unit.SECONDS, "D")
UNIT_MAP: dict[tuple[str, str], UnitEntry] = {
    ("job", "start_time"): _S_D,
    ("job", "end_time"): _S_D,
    ("job", "updated_at"): _MS,
    **{
        (resource, field): _MS
        for resource in ("show", "episode", "movie")
        for field in ("created_at", "updated_at", "last_watched_at", "last_recorded_at")
    },
    ("guide", "Time"): UnitEntry(Unit.SECONDS, "C"),
}

_MIN = datetime(2000, 1, 1, tzinfo=UTC)
_MAX = datetime(2100, 1, 1, tzinfo=UTC)


def normalize_epoch(
    resource: str, field: str, value: Any, warnings: list[str] | None = None
) -> datetime | None:
    """Convert a raw upstream epoch value using the declared unit for that exact field.

    Unknown units, non-numeric values and values outside the plausibility window yield
    ``None`` and a warning code; this never guesses a unit from magnitude.
    """
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int | float):
        _warn(warnings, "TIMESTAMP_INVALID")
        return None
    entry = UNIT_MAP.get((resource, field))
    if entry is None:
        _warn(warnings, "UNKNOWN_TIME_UNIT")
        return None
    seconds = float(value) / 1000.0 if entry.unit is Unit.MILLISECONDS else float(value)
    try:
        dt = datetime.fromtimestamp(seconds, tz=UTC)
    except (OverflowError, OSError, ValueError):
        _warn(warnings, "TIMESTAMP_OUT_OF_RANGE")
        return None
    if not _MIN <= dt < _MAX:
        _warn(warnings, "TIMESTAMP_OUT_OF_RANGE")
        return None
    return dt


def _warn(warnings: list[str] | None, code: str) -> None:
    if warnings is not None and code not in warnings:
        warnings.append(code)


def parse_rfc3339(value: str, *, field: str = "timestamp") -> datetime:
    """Parse an RFC 3339 timestamp with an explicit offset; naive times are rejected."""
    text = value.strip()
    if not text or len(text) > 64:
        raise _invalid(field)
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError as exc:
        raise _invalid(field) from exc
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ChannelsError(
            ErrorCode.INVALID_ARGUMENT,
            f"{field} must include an explicit UTC offset (for example 2026-12-07T01:00:00Z); "
            "naive local times are rejected.",
        )
    return dt.astimezone(UTC)


def _invalid(field: str) -> ChannelsError:
    return ChannelsError(ErrorCode.INVALID_ARGUMENT, f"{field} is not a valid RFC 3339 timestamp.")


def format_utc(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def load_zone(name: str | None) -> ZoneInfo | None:
    """Resolve an IANA zone identifier or raise ``INVALID_ARGUMENT``."""
    if name is None:
        return None
    if not name or len(name) > 64 or name.startswith(("/", ".")) or ".." in name:
        raise ChannelsError(ErrorCode.INVALID_ARGUMENT, "timezone is not a valid IANA identifier.")
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError) as exc:
        raise ChannelsError(
            ErrorCode.INVALID_ARGUMENT, "timezone is not a valid IANA identifier."
        ) from exc


def format_local(dt: datetime | None, zone: ZoneInfo | None) -> str | None:
    if dt is None or zone is None:
        return None
    return dt.astimezone(zone).isoformat(timespec="seconds")
