"""Adapter for community-evidenced private endpoints (evidence level C), profile
``community-2026-12``. Everything here is gated by ``private_api_profile`` and, for preview and
create, by local verification records (DESIGN.md section 11.1).

Pass wire objects are parsed into ``RawPass`` which retains only normalized, bounded facts and a
revision hash; the raw upstream object is never returned to clients.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from pydantic import ValidationError

from ..errors import ChannelsError, ErrorCode
from ..models.tools import (
    EQ_MATCH_FIELDS,
    GT_LT_MATCH_FIELDS,
    IN_MATCH_FIELDS,
    MAX_MATCH_LIST_ITEMS,
    MAX_MATCH_VALUE_CHARS,
)
from ..models.wire import GuideAiringWire, GuideChannelWire, GuideGroupWire, parse_guide_airing
from .client import WRITE_DEADLINE_SECONDS, DvrClient, WriteGrant

# Writable / interpreted pass keys. Read-only server fields are ignored, not "unsupported".
SUPPORTED_PASS_KEYS = frozenset(
    {
        "ID",
        "id",
        "Name",
        "EQ",
        "IN",
        "NE",
        "NI",
        "GT",
        "LT",
        "Paused",
        "PaddingStart",
        "PaddingEnd",
        "KeepNum",
        "KeepOnly",
        "Limit",
        "Rerecord",
        "Priority",
        "Duplicates",
        "Image",
    }
)
KNOWN_IGNORED_PASS_KEYS = frozenset({"NumJobs", "UpdatedAt"})
MATCH_OPERATORS = ("EQ", "IN", "NE", "NI", "GT", "LT")
MAX_OBSERVED_VALUE_CHARS = 200
# Only retention-like keys may be surfaced in MCP plan retention (never raw paths/URLs).
_RETENTION_KEY = re.compile(r"^(Keep|Retention|Rerecord|Delete|Limit|Max|Min)", re.IGNORECASE)


def _canon(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)


def _normalize_match_value(value: Any) -> str | list[str] | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int | float) and not isinstance(value, bool):
        text = str(int(value)) if isinstance(value, float) and value.is_integer() else str(value)
        return text if 1 <= len(text) <= MAX_MATCH_VALUE_CHARS else None
    if isinstance(value, str):
        if not 1 <= len(value) <= MAX_MATCH_VALUE_CHARS:
            return None
        return value
    if isinstance(value, list):
        if not 1 <= len(value) <= MAX_MATCH_LIST_ITEMS:
            return None
        items: list[str] = []
        for item in value:
            if not isinstance(item, str) or not 1 <= len(item) <= MAX_MATCH_VALUE_CHARS:
                return None
            items.append(item)
        return items
    return None


def _normalize_op_map(
    raw: Any, *, allowed: frozenset[str]
) -> tuple[dict[str, str | list[str]], set[str]]:
    """Return (normalized map, unsupported field markers)."""
    unsupported: set[str] = set()
    if raw is None:
        return {}, unsupported
    if not isinstance(raw, dict):
        return {}, {"<non-object>"}
    out: dict[str, str | list[str]] = {}
    for key, value in raw.items():
        if not isinstance(key, str):
            unsupported.add("<bad-key>")
            continue
        if key not in allowed:
            unsupported.add(key)
            continue
        normalized = _normalize_match_value(value)
        if normalized is None:
            unsupported.add(key)
            continue
        out[key] = normalized
    return out, unsupported


def criteria_fingerprint_ops(ops: Mapping[str, Mapping[str, Any]]) -> str:
    """Canonical fingerprint of match operators; name and retention are excluded."""
    blob: dict[str, Any] = {}
    for op in MATCH_OPERATORS:
        block = ops.get(op)
        if not block:
            continue
        normalized: dict[str, Any] = {}
        for key in sorted(block):
            value = block[key]
            if isinstance(value, list):
                normalized[key] = list(value)
            else:
                normalized[key] = value
        if normalized:
            blob[op] = normalized
    return hashlib.sha256(_canon(blob).encode()).hexdigest()[:32]


def criteria_fingerprint(series_id: str | None, tags: list[str]) -> str:
    """Canonical fingerprint for a series pass (SeriesID + optional Tags)."""
    eq: dict[str, Any] = {}
    if series_id:
        eq["SeriesID"] = series_id
    if len(tags) == 1:
        eq["Tags"] = tags[0]
    elif tags:
        eq["Tags"] = sorted(tags)
    return criteria_fingerprint_ops({"EQ": eq} if eq else {})


def fingerprint_from_rule_body(body: Mapping[str, Any]) -> str:
    """Fingerprint the match operators in a create/test body."""
    ops: dict[str, dict[str, Any]] = {}
    for op in MATCH_OPERATORS:
        block = body.get(op)
        if isinstance(block, dict) and block:
            ops[op] = dict(block)
    return criteria_fingerprint_ops(ops)


@dataclass(frozen=True)
class RawPass:
    id: str | None
    name: str | None
    series_id: str | None
    tags: list[str]
    match: dict[str, dict[str, str | list[str]]]
    paused: bool | None
    padding_start: int | None
    padding_end: int | None
    keep_num: int | None
    keep_only: str | None
    limit: int | None
    rerecord: bool | None
    priority: int | None
    duplicates: bool | None
    has_unsupported_fields: bool
    revision_hash: str
    fingerprint: str | None
    unsupported_values: dict[str, Any] = field(default_factory=dict)

    def retention_wire(self) -> dict[str, Any]:
        """Retention-like fields for verification observation."""
        out: dict[str, Any] = {}
        if self.keep_num is not None:
            out["KeepNum"] = self.keep_num
        if self.keep_only is not None:
            out["KeepOnly"] = self.keep_only
        if self.limit is not None:
            out["Limit"] = self.limit
        if self.rerecord is not None:
            out["Rerecord"] = self.rerecord
        return out


def _opt_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return None


def _opt_bool(value: Any) -> bool | None:
    return value if isinstance(value, bool) else None


def _opt_keep_only(value: Any) -> str | None:
    if isinstance(value, str) and len(value) <= 64:
        return value
    return None


def parse_pass(raw: Any) -> RawPass | None:
    """Return a ``RawPass`` or ``None`` when the item is not an object."""
    if not isinstance(raw, dict):
        return None
    pass_id: str | None = None
    for key in ("ID", "id"):
        candidate = raw.get(key)
        if isinstance(candidate, str | int) and not isinstance(candidate, bool) and str(candidate):
            pass_id = str(candidate)
            break

    unsupported: set[str] = set()
    for key in raw:
        if key in SUPPORTED_PASS_KEYS or key in KNOWN_IGNORED_PASS_KEYS:
            continue
        unsupported.add(key)

    match: dict[str, dict[str, str | list[str]]] = {}
    for op in MATCH_OPERATORS:
        raw_op = raw.get(op)
        if raw_op is None:
            continue
        if not isinstance(raw_op, dict):
            unsupported.add(op)
            continue
        if op in ("EQ", "NE"):
            allowed = EQ_MATCH_FIELDS
        elif op in ("GT", "LT"):
            allowed = GT_LT_MATCH_FIELDS
        else:
            allowed = IN_MATCH_FIELDS
        block, bad = _normalize_op_map(raw_op, allowed=allowed)
        unsupported.update(f"{op}.{k}" for k in bad)
        # Keep empty EQ {} (advanced passes often send it); skip other empty operators.
        if block or op == "EQ":
            match[op] = block

    eq = match.get("EQ", {})
    series_id: str | None = None
    tags: list[str] = []
    sid = eq.get("SeriesID")
    if isinstance(sid, str):
        series_id = sid
    elif isinstance(sid, list) and len(sid) == 1:
        series_id = sid[0]
    raw_tags = eq.get("Tags")
    if isinstance(raw_tags, str):
        tags = [raw_tags]
    elif isinstance(raw_tags, list):
        tags = sorted(raw_tags)

    name = raw.get("Name")
    paused = raw.get("Paused")
    observed: dict[str, Any] = {}
    for key in sorted(k for k in unsupported if "." not in k and k in raw):
        value = raw[key]
        text = _canon(value)
        observed[key] = value if len(text) <= MAX_OBSERVED_VALUE_CHARS else "(too large)"

    fingerprint = criteria_fingerprint_ops(match) if match else None

    return RawPass(
        id=pass_id,
        name=name if isinstance(name, str) else None,
        series_id=series_id,
        tags=tags,
        match=match,
        paused=paused if isinstance(paused, bool) else None,
        padding_start=_opt_int(raw.get("PaddingStart")),
        padding_end=_opt_int(raw.get("PaddingEnd")),
        keep_num=_opt_int(raw.get("KeepNum")),
        keep_only=_opt_keep_only(raw.get("KeepOnly")),
        limit=_opt_int(raw.get("Limit")),
        rerecord=_opt_bool(raw.get("Rerecord")),
        priority=_opt_int(raw.get("Priority")),
        duplicates=_opt_bool(raw.get("Duplicates")),
        has_unsupported_fields=bool(unsupported),
        revision_hash=hashlib.sha256(_canon(raw).encode()).hexdigest()[:32],
        fingerprint=fingerprint,
        unsupported_values=observed,
    )


def sanitize_observed_defaults(raw: Mapping[str, Any]) -> dict[str, Any]:
    """Allowlist retention-like keys and drop path/URL-shaped values before MCP exposure."""
    out: dict[str, Any] = {}
    for key, value in raw.items():
        if not isinstance(key, str) or not _RETENTION_KEY.match(key):
            continue
        if isinstance(value, bool | int) or (isinstance(value, float) and math.isfinite(value)):
            out[key] = value
            continue
        if isinstance(value, str) and len(value) <= 64:
            if "/" in value or "\\" in value or "://" in value or "\x00" in value:
                continue
            out[key] = value
    return out


@dataclass(frozen=True)
class GuideChunk:
    channel: GuideChannelWire
    airings: list[GuideAiringWire]


class PrivateApi:
    def __init__(self, client: DvrClient) -> None:
        self._client = client

    async def list_rules(self) -> tuple[list[RawPass], int, int]:
        """Return (passes, skipped_count, size_bytes)."""
        resp = await self._client.request("rules.list")
        if not isinstance(resp.data, list):
            raise ChannelsError(
                ErrorCode.UPSTREAM_SCHEMA_CHANGED, "DVR returned an unexpected pass list shape."
            )
        passes: list[RawPass] = []
        skipped = 0
        for item in resp.data:
            parsed = parse_pass(item)
            if parsed is None:
                skipped += 1
            else:
                passes.append(parsed)
        return passes, skipped, resp.size_bytes

    async def list_program_ids(self) -> tuple[set[str], int]:
        """Recorded-program memory (schema unverified): collect ``ProgramID`` strings only."""
        resp = await self._client.request("programs.list")
        if not isinstance(resp.data, list):
            raise ChannelsError(
                ErrorCode.UPSTREAM_SCHEMA_CHANGED, "DVR returned an unexpected history shape."
            )
        ids: set[str] = set()
        for item in resp.data:
            if isinstance(item, dict):
                pid = item.get("ProgramID")
                if isinstance(pid, str) and pid:
                    ids.add(pid)
        return ids, resp.size_bytes

    async def get_guide(
        self, start_epoch: int, duration_s: int, *, deadline_s: float = 60.0
    ) -> tuple[list[GuideChunk], int]:
        resp = await self._client.request(
            "guide.get", query={"time": start_epoch, "duration": duration_s}, deadline_s=deadline_s
        )
        if not isinstance(resp.data, list):
            raise ChannelsError(
                ErrorCode.UPSTREAM_SCHEMA_CHANGED, "DVR returned an unexpected guide shape."
            )
        chunks: list[GuideChunk] = []
        for item in resp.data:
            if not isinstance(item, dict):
                continue
            try:
                group = GuideGroupWire.model_validate(item)
            except ValidationError:
                continue
            airings: list[GuideAiringWire] = []
            for raw in group.Airings:
                try:
                    airings.append(parse_guide_airing(raw))
                except ValidationError:
                    continue
            chunks.append(GuideChunk(group.Channel or GuideChannelWire(), airings))
        return chunks, resp.size_bytes

    async def rule_test(self, body: dict[str, Any]) -> list[GuideAiringWire]:
        """POST /dvr/rules/test. Only callable once the non-mutation check has passed."""
        resp = await self._client.request("rules.test", json_body=body)
        data = resp.data
        if isinstance(data, dict):
            data = data.get("Airings") or data.get("airings") or []
        if not isinstance(data, list):
            raise ChannelsError(
                ErrorCode.UPSTREAM_SCHEMA_CHANGED, "DVR returned an unexpected preview shape."
            )
        airings: list[GuideAiringWire] = []
        for raw in data:
            if isinstance(raw, dict):
                try:
                    airings.append(parse_guide_airing(raw))
                except ValidationError:
                    continue
        return airings

    async def create_rule(self, body: dict[str, Any], grant: WriteGrant) -> None:
        """POST /dvr/rules/new, sent at most once. The reply body is never trusted."""
        await self._client.request(
            "rules.new", json_body=body, grant=grant, deadline_s=WRITE_DEADLINE_SECONDS
        )

    async def get_rule(self, pass_id: str) -> RawPass | None:
        resp = await self._client.request("rules.get", path_params={"id": pass_id})
        return parse_pass(resp.data)

    async def update_rule(self, pass_id: str, body: dict[str, Any], grant: WriteGrant) -> None:
        await self._client.request(
            "rules.update",
            path_params={"id": pass_id},
            json_body=body,
            grant=grant,
            deadline_s=WRITE_DEADLINE_SECONDS,
        )

    async def delete_rule(self, pass_id: str, grant: WriteGrant) -> None:
        await self._client.request(
            "rules.delete",
            path_params={"id": pass_id},
            grant=grant,
            deadline_s=WRITE_DEADLINE_SECONDS,
        )

    async def create_job(self, body: dict[str, Any], grant: WriteGrant) -> None:
        await self._client.request(
            "jobs.new", json_body=body, grant=grant, deadline_s=WRITE_DEADLINE_SECONDS
        )

    async def delete_job(self, job_id: str, grant: WriteGrant) -> None:
        await self._client.request(
            "jobs.delete",
            path_params={"id": job_id},
            grant=grant,
            deadline_s=WRITE_DEADLINE_SECONDS,
        )

    async def list_private_jobs(self) -> list[dict[str, Any]]:
        resp = await self._client.request("jobs.private_list")
        return resp.data if isinstance(resp.data, list) else []

    async def get_file(self, file_id: str) -> dict[str, Any] | None:
        resp = await self._client.request("files.get", path_params={"id": file_id})
        return resp.data if isinstance(resp.data, dict) else None

    async def delete_file(self, file_id: str, grant: WriteGrant) -> None:
        await self._client.request(
            "files.delete",
            path_params={"id": file_id},
            grant=grant,
            deadline_s=WRITE_DEADLINE_SECONDS,
        )

    async def build_string(self) -> str | None:
        """Best-effort ``GET /status`` (evidence H). Any problem means 'build unknown'."""
        try:
            resp = await self._client.request("status.get", deadline_s=5.0)
        except ChannelsError:
            return None
        if isinstance(resp.data, dict):
            version = resp.data.get("version") or resp.data.get("Version")
            if isinstance(version, str) and 0 < len(version) <= 64 and version.isprintable():
                return version
        return None
