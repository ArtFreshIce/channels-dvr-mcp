"""Tool input constraints shared by every MCP tool (DESIGN.md section 5.1)."""

from __future__ import annotations

import re
import uuid
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints

_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")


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


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class CreatePassInput(_Strict):
    action: Literal["create_pass"]
    name: Name
    series_id: Id
    new_only: bool = True
    padding_start_seconds: Seconds = 0
    padding_end_seconds: Seconds = 0


class PassPatch(_Strict):
    name: Name | None = None
    paused: bool | None = None
    padding_start_seconds: Seconds | None = None
    padding_end_seconds: Seconds | None = None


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
