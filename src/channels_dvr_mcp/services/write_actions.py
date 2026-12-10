"""Shared helpers for update/delete/schedule/cancel/trash write actions."""

from __future__ import annotations

from typing import Any

from ..api.private import RawPass
from ..models.tools import PassPatch
from ..models.wire import GuideAiringWire

IMAGE_UPDATE_MESSAGE = (
    "Channels DVR does not persist pass Image on PUT /dvr/rules/{id}; artwork can only be "
    "set when the pass is created. To change artwork, delete the pass and recreate it with "
    "the same criteria plus image_url (see recreate_suggestion)."
)


def apply_pass_patch(existing: RawPass, raw: dict[str, Any], patch: PassPatch) -> dict[str, Any]:
    """Merge a patch onto the current rule wire object for PUT /dvr/rules/{id}.

    ``patch.image_url`` is intentionally ignored here: live Channels clears or ignores Image on
    update. Callers must use recreate-with-image instead.
    """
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
    # Preserve existing artwork only; never set Image from an update patch.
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
    if patch.match is not None:
        # Merge operators: only fields explicitly provided in the patch replace existing ones.
        m = patch.match
        if m.eq is not None:
            body["EQ"] = dict(m.eq)
        for key, attr in (
            ("IN", "in_"),
            ("NE", "ne"),
            ("NI", "ni"),
            ("GT", "gt"),
            ("LT", "lt"),
        ):
            # None = omitted (preserve); empty dict = clear that operator.
            block = getattr(m, attr)
            if block is None:
                continue
            if block:
                body[key] = dict(block)
            else:
                body.pop(key, None)
    return body


def patch_non_image_fields(patch: PassPatch) -> bool:
    """True when the patch changes something other than image_url."""
    return any(
        getattr(patch, field) is not None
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
        )
    )


def recreate_suggestion(
    *,
    existing: RawPass,
    raw: dict[str, Any],
    image_url: str,
    patch: PassPatch | None = None,
) -> dict[str, Any]:
    """Build delete + create_pass payloads so artwork can be set on create.

    Optional ``patch`` applies non-image field changes onto the create suggestion so a single
    recreate can also rename/retune retention/criteria.
    """
    effective = apply_pass_patch(existing, raw, patch or PassPatch())
    create: dict[str, Any] = {
        "action": "create_pass",
        "name": effective.get("Name") or existing.name or "pass",
        "padding_start_seconds": int(effective.get("PaddingStart") or 0),
        "padding_end_seconds": int(effective.get("PaddingEnd") or 0),
        "paused": bool(effective.get("Paused")),
        "image_url": image_url,
    }
    match: dict[str, Any] = {}
    for key, out in (
        ("EQ", "eq"),
        ("IN", "in"),
        ("NE", "ne"),
        ("NI", "ni"),
        ("GT", "gt"),
        ("LT", "lt"),
    ):
        block = effective.get(key)
        if isinstance(block, dict) and block:
            match[out] = dict(block)
    if match:
        create["match"] = match
    # Prefer convenience series_id when EQ is only SeriesID (+ optional Tags).
    eq_raw = match.get("eq")
    eq: dict[str, Any] = dict(eq_raw) if isinstance(eq_raw, dict) else {}
    series_raw = eq.get("SeriesID")
    series_id = series_raw if isinstance(series_raw, str) else None
    tags = eq.get("Tags")
    if series_id and set(eq) <= {"SeriesID", "Tags"}:
        create["series_id"] = series_id
        create["new_only"] = tags in ("New", ["New"])
        # Keep match for extra operators if present; series convenience still useful.
    for src, dest in (
        ("KeepNum", "keep_num"),
        ("KeepOnly", "keep_only"),
        ("Limit", "limit"),
        ("Rerecord", "rerecord"),
        ("Priority", "priority"),
        ("Duplicates", "duplicates"),
    ):
        if src in effective:
            create[dest] = effective[src]
    return {
        "reason": IMAGE_UPDATE_MESSAGE,
        "delete_pass": {
            "action": "delete_pass",
            "pass_id": existing.id,
            "expected_revision": existing.revision_hash,
        },
        "create_pass": create,
        "notes": [
            "Channels only stores Image on POST /dvr/rules/new.",
            "After operator confirmation: execute delete_pass, then create_pass with image_url.",
            "Criteria fingerprint should match unless the recreate patch intentionally changes match.",
        ],
    }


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
