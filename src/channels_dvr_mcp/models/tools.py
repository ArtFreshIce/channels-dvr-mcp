"""Tool input constraints shared by every MCP tool (DESIGN.md section 5.1)."""

from __future__ import annotations

import re
import uuid
from typing import Annotated, Any, Literal, Self

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)

_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")

EQ_MATCH_FIELDS = frozenset({"SeriesID", "Tags", "Cast", "Channel"})
IN_MATCH_FIELDS = frozenset({"Title", "Summary", "Genres", "Time", "Cast", "Channel"})
GT_LT_MATCH_FIELDS = frozenset(
    {
        "OriginalDate",
        "Time",
        "SeasonNumber",
        "EpisodeNumber",
        "Channel",
        "SeriesID",
        "Title",
        "Duration",
    }
)
MAX_MATCH_VALUE_CHARS = 200
MAX_MATCH_LIST_ITEMS = 20
MAX_IMAGE_URL_CHARS = 500


def validate_id(value: str) -> str:
    """Opaque identifier: 1-128 chars, no controls, slashes, backslashes or traversal."""
    if not 1 <= len(value) <= 128:
        raise ValueError("id must be 1-128 characters")
    if _CONTROL.search(value) or "/" in value or "\\" in value:
        raise ValueError("id contains forbidden characters")
    if value in (".", "..") or ".." in value.split("."):
        raise ValueError("id must not be a traversal segment")
    if value != value.strip():
        raise ValueError("id must not have surrounding whitespace")
    return value


def validate_uuid(value: str) -> str:
    try:
        return str(uuid.UUID(value))
    except ValueError as exc:
        raise ValueError("must be a UUID") from exc


def _validate_match_scalar(value: Any) -> str:
    if not isinstance(value, str):
        raise ValueError("match value must be a string or list of strings")
    if not 1 <= len(value) <= MAX_MATCH_VALUE_CHARS:
        raise ValueError(f"match value length must be 1..{MAX_MATCH_VALUE_CHARS}")
    if _CONTROL.search(value):
        raise ValueError("match value contains control characters")
    if value != value.strip():
        raise ValueError("match value must not have surrounding whitespace")
    return value


def _validate_match_value(value: Any) -> str | list[str]:
    if isinstance(value, list):
        if not 1 <= len(value) <= MAX_MATCH_LIST_ITEMS:
            raise ValueError(f"match list length must be 1..{MAX_MATCH_LIST_ITEMS}")
        return [_validate_match_scalar(item) for item in value]
    return _validate_match_scalar(value)


def _validate_eq_map(value: dict[str, Any]) -> dict[str, str | list[str]]:
    out: dict[str, str | list[str]] = {}
    for key, raw in value.items():
        if key not in EQ_MATCH_FIELDS:
            raise ValueError(f"unsupported EQ field: {key}")
        out[key] = _validate_match_value(raw)
    return out


def _validate_in_map(value: dict[str, Any]) -> dict[str, str | list[str]]:
    out: dict[str, str | list[str]] = {}
    for key, raw in value.items():
        if key not in IN_MATCH_FIELDS:
            raise ValueError(f"unsupported IN/NI field: {key}")
        out[key] = _validate_match_value(raw)
    return out


def _validate_gt_lt_map(value: dict[str, Any]) -> dict[str, str | list[str]]:
    out: dict[str, str | list[str]] = {}
    for key, raw in value.items():
        if key not in GT_LT_MATCH_FIELDS:
            raise ValueError(f"unsupported GT/LT field: {key}")
        out[key] = _validate_match_value(raw)
    return out


def validate_image_url(value: str) -> str:
    from urllib.parse import urlsplit

    if not 1 <= len(value) <= MAX_IMAGE_URL_CHARS:
        raise ValueError(f"image_url length must be 1..{MAX_IMAGE_URL_CHARS}")
    if _CONTROL.search(value) or "\\" in value:
        raise ValueError("image_url contains forbidden characters")
    parsed = urlsplit(value)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("image_url must be an http(s) URL with a host")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("image_url must not include credentials")
    return value


Id = Annotated[str, AfterValidator(validate_id), Field(min_length=1, max_length=128)]
UuidStr = Annotated[str, AfterValidator(validate_uuid), Field(min_length=32, max_length=36)]
Query = Annotated[str, StringConstraints(min_length=1, max_length=400)]
Limit = Annotated[int, Field(ge=1, le=100)]
Cursor = Annotated[str, StringConstraints(min_length=1, max_length=2048)]
Timestamp = Annotated[str, StringConstraints(min_length=10, max_length=64)]
TimezoneName = Annotated[str, StringConstraints(min_length=1, max_length=64)]
DateStr = Annotated[str, StringConstraints(pattern=r"^\d{4}-\d{2}-\d{2}$")]
Name = Annotated[str, StringConstraints(min_length=1, max_length=120)]
Seconds = Annotated[int, Field(ge=0, le=3600)]
RecordingKind = Literal["episode", "movie"]
KeepOnly = Literal["", "last", "unwatched"]
EqMap = Annotated[dict[str, str | list[str]], AfterValidator(_validate_eq_map)]
InMap = Annotated[dict[str, str | list[str]], AfterValidator(_validate_in_map)]
GtLtMap = Annotated[dict[str, str | list[str]], AfterValidator(_validate_gt_lt_map)]
ImageUrl = Annotated[str, AfterValidator(validate_image_url)]
KeepCount = Annotated[int, Field(ge=0, le=10_000)]
Priority = Annotated[int, Field(ge=0, le=1_000)]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class PassMatch(_Strict):
    """Advanced pass criteria operators (Channels ``EQ`` / ``IN`` / ``NE`` / ``NI`` / ``GT`` / ``LT``)."""

    eq: EqMap | None = None
    in_: InMap | None = Field(default=None, alias="in")
    ne: EqMap | None = None
    ni: InMap | None = None
    gt: GtLtMap | None = None
    lt: GtLtMap | None = None

    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)

    def has_criteria(self) -> bool:
        return any(bool(block) for block in (self.eq, self.in_, self.ne, self.ni, self.gt, self.lt))


class CreatePassInput(_Strict):
    action: Literal["create_pass"]
    name: Name
    series_id: Id | None = None
    new_only: bool | None = None
    match: PassMatch | None = None
    padding_start_seconds: Seconds = 0
    padding_end_seconds: Seconds = 0
    paused: bool = False
    keep_num: KeepCount | None = None
    keep_only: KeepOnly | None = None
    limit: KeepCount | None = None
    rerecord: bool | None = None
    priority: Priority | None = None
    duplicates: bool | None = None
    image_url: ImageUrl | None = None

    @model_validator(mode="after")
    def _require_series_or_match(self) -> Self:
        match = self.match
        has_match = match is not None and match.has_criteria()
        if self.series_id is None and not has_match:
            raise ValueError("create_pass requires series_id or a non-empty match")
        if self.new_only is not None and self.series_id is None:
            raise ValueError("new_only requires series_id")
        if self.series_id is not None and match is not None and match.eq:
            match_sid = match.eq.get("SeriesID")
            if isinstance(match_sid, list):
                raise ValueError("match.eq.SeriesID must be a string")
            if match_sid is not None and match_sid != self.series_id:
                raise ValueError("series_id conflicts with match.eq.SeriesID")
        return self


class PassPatch(_Strict):
    name: Name | None = None
    paused: bool | None = None
    padding_start_seconds: Seconds | None = None
    padding_end_seconds: Seconds | None = None
    match: PassMatch | None = None
    keep_num: KeepCount | None = None
    keep_only: KeepOnly | None = None
    limit: KeepCount | None = None
    rerecord: bool | None = None
    priority: Priority | None = None
    duplicates: bool | None = None
    image_url: ImageUrl | None = None

    def has_changes(self) -> bool:
        return any(
            getattr(self, field) is not None
            for field in (
                "name",
                "paused",
                "padding_start_seconds",
                "padding_end_seconds",
                "match",
                "keep_num",
                "keep_only",
                "limit",
                "rerecord",
                "priority",
                "duplicates",
                "image_url",
            )
        )


class UpdatePassInput(_Strict):
    action: Literal["update_pass"]
    pass_id: Id
    expected_revision: Annotated[str, StringConstraints(min_length=8, max_length=128)]
    patch: PassPatch


class DeletePassInput(_Strict):
    action: Literal["delete_pass"]
    pass_id: Id
    expected_revision: Annotated[str, StringConstraints(min_length=8, max_length=128)]


class ScheduleAiringInput(_Strict):
    action: Literal["schedule_airing"]
    airing_ref: Id


class CancelJobInput(_Strict):
    action: Literal["cancel_job"]
    job_id: Id
    expected_revision: Annotated[str, StringConstraints(min_length=8, max_length=128)]


class TrashRecordingInput(_Strict):
    action: Literal["trash_recording"]
    kind: RecordingKind
    recording_id: Id
    expected_revision: Annotated[str, StringConstraints(min_length=8, max_length=128)]


ChangeInput = Annotated[
    CreatePassInput
    | UpdatePassInput
    | DeletePassInput
    | ScheduleAiringInput
    | CancelJobInput
    | TrashRecordingInput,
    Field(discriminator="action"),
]
