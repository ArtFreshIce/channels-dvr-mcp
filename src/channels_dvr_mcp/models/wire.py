"""Tolerant upstream wire models (DESIGN.md section 3.3).

These are *minimal adapter inputs*, not assertions that every field is always present.
Unknown fields are dropped (never retained or returned). A value of the wrong type for an
optional field becomes ``None``; a missing or malformed ``id`` makes the whole item invalid
(the caller skips it and reports an incomplete result). Fields that must never reach a
client (``path``, image URLs, ``commercials``) are deliberately not modeled.
"""

from __future__ import annotations

from typing import Annotated, Any

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field

from ..text import clean_list, clean_text


def _opt_str(value: Any) -> str | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, str):
        return value
    if isinstance(value, int):
        return str(value)
    return None


def _opt_bool(value: Any) -> bool | None:
    return value if isinstance(value, bool) else None


def _opt_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return None


def _opt_num(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value)


def _raw_num(value: Any) -> int | float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return value


def _str_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [v for v in value if isinstance(v, str)][:500]


def _req_id(value: Any) -> str:
    """IDs are opaque strings; integers are accepted and stringified, anything else invalid."""
    if isinstance(value, bool) or not isinstance(value, str | int):
        raise ValueError("id must be a string")
    text = str(value)
    if not text:
        raise ValueError("id must not be empty")
    return text


OptStr = Annotated[str | None, BeforeValidator(_opt_str)]
OptBool = Annotated[bool | None, BeforeValidator(_opt_bool)]
OptInt = Annotated[int | None, BeforeValidator(_opt_int)]
OptNum = Annotated[float | None, BeforeValidator(_opt_num)]
RawNum = Annotated[int | float | None, BeforeValidator(_raw_num)]
StrList = Annotated[list[str], BeforeValidator(_str_list)]
ReqId = Annotated[str, BeforeValidator(_req_id)]


class _Wire(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True, populate_by_name=True)


class ShowWire(_Wire):
    id: ReqId
    name: OptStr = None
    summary: OptStr = None
    episode_count: OptInt = None
    number_unwatched: OptInt = None
    created_at: RawNum = None
    updated_at: RawNum = None
    last_watched_at: RawNum = None
    last_recorded_at: RawNum = None


class RecordingWire(_Wire):
    """Shared fields of episodes and movies. ``path`` and artwork are intentionally absent."""

    id: ReqId
    show_id: OptStr = None
    program_id: OptStr = None
    title: OptStr = None
    episode_title: OptStr = None
    channel: OptStr = None
    summary: OptStr = None
    full_summary: OptStr = None
    original_air_date: OptStr = None
    season_number: OptInt = None
    episode_number: OptInt = None
    duration: OptNum = None
    watched: OptBool = None
    completed: OptBool = None
    locked: OptBool = None
    corrupted: OptBool = None
    genres: StrList = Field(default_factory=list)
    tags: StrList = Field(default_factory=list)
    cast: StrList = Field(default_factory=list)
    created_at: RawNum = None
    updated_at: RawNum = None
    last_watched_at: RawNum = None


class JobItemWire(_Wire):
    """Partial content of a scheduled job; it need not have a recording ID."""

    show_id: OptStr = None
    program_id: OptStr = None
    title: OptStr = None
    episode_title: OptStr = None
    season_number: OptInt = None
    episode_number: OptInt = None
    original_air_date: OptStr = None


class JobWire(_Wire):
    id: ReqId
    name: OptStr = None
    start_time: RawNum = None
    end_time: RawNum = None
    duration: OptNum = None
    updated_at: RawNum = None
    channels: StrList = Field(default_factory=list)
    channel: OptStr = None
    error: OptStr = None
    skipped: OptBool = None
    failed: OptBool = None
    item: JobItemWire | None = None


class GuideChannelWire(_Wire):
    Number: OptStr = None
    ChannelID: OptStr = None
    DeviceID: OptStr = None
    Name: OptStr = None


class GuideAiringWire(_Wire):
    Time: RawNum = None
    Duration: OptNum = None
    Title: OptStr = None
    EpisodeTitle: OptStr = None
    Summary: OptStr = None
    SeriesID: OptStr = None
    ProgramID: OptStr = None
    SeasonNumber: OptInt = None
    EpisodeNumber: OptInt = None
    Tags: StrList = Field(default_factory=list)
    Cast: StrList = Field(default_factory=list)
    has_cast_field: bool = False


class GuideGroupWire(_Wire):
    Channel: GuideChannelWire | None = None
    Airings: list[dict[str, Any]] = Field(default_factory=list)


def parse_guide_airing(raw: dict[str, Any]) -> GuideAiringWire:
    airing = GuideAiringWire.model_validate(raw)
    return airing.model_copy(update={"has_cast_field": "Cast" in raw})


def safe_title(value: str | None, max_len: int = 512) -> str | None:
    return clean_text(value, max_len)


def safe_list(value: list[str], max_items: int = 50, max_len: int = 200) -> list[str]:
    return clean_list(value, max_items, max_len)
