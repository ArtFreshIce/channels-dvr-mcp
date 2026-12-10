"""Domain objects returned to MCP clients (DESIGN.md section 5.1).

Optional values are explicit ``null`` when unknown. Unknown is never conflated with false.
"""

from __future__ import annotations

from typing import Any, Generic, Literal, TypeVar

from pydantic import BaseModel, ConfigDict, Field

SCHEMA_VERSION = "1.0"

T = TypeVar("T")


class _Out(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Show(_Out):
    id: str
    name: str
    episode_count: int | None = None
    unwatched_count: int | None = None
    updated_at: str | None = None


class Recording(_Out):
    id: str
    kind: Literal["episode", "movie"]
    title: str
    episode_title: str | None = None
    show_id: str | None = None
    program_id: str | None = None
    channel: str | None = None
    duration_seconds: float | None = None
    watched: bool | None = None
    completed: bool | None = None
    locked: bool | None = None
    corrupted: bool | None = None
    recorded_at: str | None = None
    updated_at: str | None = None
    revision_hash: str | None = None


class RecordingDetail(Recording):
    summary: str | None = None
    genres: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    cast: list[str] = Field(default_factory=list)
    season_number: int | None = None
    episode_number: int | None = None
    original_air_date: str | None = None


class Job(_Out):
    id: str
    name: str | None = None
    start_at: str | None = None
    end_at: str | None = None
    start_local: str | None = None
    end_local: str | None = None
    candidate_channels: list[str] = Field(default_factory=list)
    selected_channel: str | None = None
    skipped: bool | None = None
    failed: bool | None = None
    error_summary: str | None = None
    program_id: str | None = None
    revision_hash: str | None = None


class Airing(_Out):
    airing_ref: str
    series_id: str | None = None
    program_id: str | None = None
    title: str
    episode_title: str | None = None
    summary: str | None = None
    channel: str | None = None
    channel_name: str | None = None
    start_at: str | None = None
    end_at: str | None = None
    start_local: str | None = None
    tags: list[str] = Field(default_factory=list)
    cast: list[str] = Field(default_factory=list)


class PassCriteria(_Out):
    series_id: str | None = None
    tags: list[str] = Field(default_factory=list)
    eq: dict[str, str | list[str]] = Field(default_factory=dict)
    in_: dict[str, str | list[str]] = Field(default_factory=dict, alias="in")
    ne: dict[str, str | list[str]] = Field(default_factory=dict)
    ni: dict[str, str | list[str]] = Field(default_factory=dict)
    gt: dict[str, str | list[str]] = Field(default_factory=dict)
    lt: dict[str, str | list[str]] = Field(default_factory=dict)

    model_config = ConfigDict(extra="forbid", populate_by_name=True, serialize_by_alias=True)


class Pass(_Out):
    id: str | None = None
    name: str | None = None
    criteria: PassCriteria
    paused: bool | None = None
    padding_start_seconds: int | None = None
    padding_end_seconds: int | None = None
    keep_num: int | None = None
    keep_only: str | None = None
    limit: int | None = None
    rerecord: bool | None = None
    priority: int | None = None
    duplicates: bool | None = None
    has_unsupported_fields: bool
    revision_hash: str
    criteria_fingerprint: str | None = None


class DuplicateEvidence(_Out):
    match: Literal["exact", "possible", "unknown"]
    source: Literal["recordings", "jobs", "passes", "recorded_history"]
    reference_id: str | None = None
    title: str | None = None
    reason: str


class DuplicateReport(_Out):
    verdict: Literal["exact_match", "possible_match", "none_found", "unknown"]
    evidence: list[DuplicateEvidence]
    sources_checked: dict[str, bool]
    note: str


class Meta(_Out):
    as_of: str
    stale: bool = False
    complete: bool = True
    coverage_start: str | None = None
    coverage_end: str | None = None
    warnings: list[str] = Field(default_factory=list)


class Page(_Out, Generic[T]):
    items: list[T]
    next_cursor: str | None = None


class ErrorBody(_Out):
    code: str
    message: str
    retryable: bool
    details: dict[str, Any] = Field(default_factory=dict)
