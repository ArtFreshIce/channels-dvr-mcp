"""Shared helpers for update/delete/schedule/cancel/trash write actions."""

from __future__ import annotations

from typing import Any

from ..api.private import RawPass
from ..models.tools import PassPatch
from ..models.wire import GuideAiringWire


def apply_pass_patch(existing: RawPass, raw: dict[str, Any], patch: PassPatch) -> dict[str, Any]:
    """Merge a patch onto the current rule wire object for PUT /dvr/rules/{id}."""
    body: dict[str, Any] = {
        "ID": existing.id,
        "Name": existing.name,
        "EQ": dict(existing.match.get("EQ", {})),
        "PaddingStart": existing.padding_start or 0,
        "PaddingEnd": existing.padding_end or 0,
        "Paused": bool(existing.paused) if existing.paused is not None else False,
    }
    for op in ("IN", "NE", "NI", "GT", "LT"):
        if existing.match.get(op):
            body[op] = dict(existing.match[op])
    if existing.keep_num is not None:
        body["KeepNum"] = existing.keep_num
    if existing.keep_only is not None:
        body["KeepOnly"] = existing.keep_only
    if existing.limit is not None:
        body["Limit"] = existing.limit
    if existing.rerecord is not None:
        body["Rerecord"] = existing.rerecord
    if existing.priority is not None:
        body["Priority"] = existing.priority
    if existing.duplicates is not None:
        body["Duplicates"] = existing.duplicates
    if isinstance(raw.get("Image"), str) and raw["Image"]:
        body["Image"] = raw["Image"]

    if patch.name is not None:
        body["Name"] = patch.name
    if patch.paused is not None:
        body["Paused"] = patch.paused
    if patch.padding_start_seconds is not None:
        body["PaddingStart"] = patch.padding_start_seconds
    if patch.padding_end_seconds is not None:
        body["PaddingEnd"] = patch.padding_end_seconds
    if patch.keep_num is not None:
        body["KeepNum"] = patch.keep_num
    if patch.keep_only is not None:
        body["KeepOnly"] = patch.keep_only
    if patch.limit is not None:
        body["Limit"] = patch.limit
    if patch.rerecord is not None:
        body["Rerecord"] = patch.rerecord
    if patch.priority is not None:
        body["Priority"] = patch.priority
    if patch.duplicates is not None:
        body["Duplicates"] = patch.duplicates
    if patch.image_url is not None:
        body["Image"] = patch.image_url
    if patch.match is not None:
        body["EQ"] = dict(patch.match.eq or {})
        for key, attr in (
            ("IN", "in_"),
            ("NE", "ne"),
            ("NI", "ni"),
            ("GT", "gt"),
            ("LT", "lt"),
        ):
            block = getattr(patch.match, attr)
            if block:
                body[key] = dict(block)
            else:
                body.pop(key, None)
    return body


def schedule_job_body(
    *,
    title: str,
    channel: str,
    time_epoch: int,
    duration: int,
    program_id: str | None,
    series_id: str | None,
    episode_title: str | None,
    summary: str | None,
) -> dict[str, Any]:
    """Community-evidenced POST /dvr/jobs/new body (manual/one-shot schedule)."""
    airing: dict[str, Any] = {
        "Source": "manual",
        "Channel": channel,
        "Time": time_epoch,
        "Duration": duration,
        "Title": title,
        "EpisodeTitle": episode_title or "",
        "Summary": summary or "",
        "Raw": "",
    }
    if program_id:
        airing["ProgramID"] = program_id
    if series_id:
        airing["SeriesID"] = series_id
    return {
        "Name": title,
        "Time": time_epoch,
        "Duration": duration,
        "Channels": [channel],
        "Airing": airing,
    }


def rule_test_body_from_raw(raw: RawPass) -> dict[str, Any]:
    """Body suitable for POST /dvr/rules/test from a stored pass."""
    body: dict[str, Any] = {
        "Name": raw.name or "pass",
        "EQ": dict(raw.match.get("EQ", {})),
        "PaddingStart": raw.padding_start or 0,
        "PaddingEnd": raw.padding_end or 0,
        "Paused": bool(raw.paused) if raw.paused is not None else False,
    }
    for op in ("IN", "NE", "NI", "GT", "LT"):
        if raw.match.get(op):
            body[op] = dict(raw.match[op])
    return body


def airing_time_duration(wire: GuideAiringWire) -> tuple[int, int]:
    if wire.Time is None or wire.Duration is None:
        raise ValueError("airing missing Time/Duration")
    return int(wire.Time), int(wire.Duration)
