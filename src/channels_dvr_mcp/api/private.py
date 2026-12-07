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
from ..models.wire import GuideAiringWire, GuideChannelWire, GuideGroupWire, parse_guide_airing
from .client import DvrClient, WriteGrant

SUPPORTED_PASS_KEYS = frozenset({"ID", "id", "Name", "EQ", "Paused", "PaddingStart", "PaddingEnd"})
SUPPORTED_EQ_KEYS = frozenset({"SeriesID", "Tags"})
MAX_OBSERVED_VALUE_CHARS = 200
# Only retention-like keys may be surfaced in MCP plan retention (never raw paths/URLs).
_RETENTION_KEY = re.compile(r"^(Keep|Retention|Rerecord|Delete|Limit|Max|Min)", re.IGNORECASE)


def _canon(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)


def criteria_fingerprint(series_id: str | None, tags: list[str]) -> str:
    """Canonical fingerprint of supported criteria; the display name is excluded."""
    blob = _canon({"series_id": series_id, "tags": sorted(tags)})
    return hashlib.sha256(blob.encode()).hexdigest()[:32]


@dataclass(frozen=True)
class RawPass:
    id: str | None
    name: str | None
    series_id: str | None
    tags: list[str]
    paused: bool | None
    padding_start: int | None
    padding_end: int | None
    has_unsupported_fields: bool
    revision_hash: str
    fingerprint: str | None
    unsupported_values: dict[str, Any] = field(default_factory=dict)


def _opt_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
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
    eq = raw.get("EQ")
    series_id: str | None = None
    tags: list[str] = []
    unsupported = {k for k in raw if k not in SUPPORTED_PASS_KEYS}
    if isinstance(eq, dict):
        sid = eq.get("SeriesID")
        if isinstance(sid, str | int) and not isinstance(sid, bool):
            series_id = str(sid)
        elif sid is not None:
            unsupported.add("EQ.SeriesID")
        raw_tags = eq.get("Tags")
        if isinstance(raw_tags, str):
            tags = [raw_tags]
        elif isinstance(raw_tags, list) and all(isinstance(t, str) for t in raw_tags):
            tags = sorted(raw_tags)
        elif raw_tags is not None:
            unsupported.add("EQ.Tags")
        unsupported.update(f"EQ.{k}" for k in eq if k not in SUPPORTED_EQ_KEYS)
    elif eq is not None:
        unsupported.add("EQ")
    name = raw.get("Name")
    paused = raw.get("Paused")
    observed: dict[str, Any] = {}
    for key in sorted(k for k in unsupported if "." not in k and k in raw):
        value = raw[key]
        text = _canon(value)
        observed[key] = value if len(text) <= MAX_OBSERVED_VALUE_CHARS else "(too large)"
    return RawPass(
        id=pass_id,
        name=name if isinstance(name, str) else None,
        series_id=series_id,
        tags=tags,
        paused=paused if isinstance(paused, bool) else None,
        padding_start=_opt_int(raw.get("PaddingStart")),
        padding_end=_opt_int(raw.get("PaddingEnd")),
        has_unsupported_fields=bool(unsupported),
        revision_hash=hashlib.sha256(_canon(raw).encode()).hexdigest()[:32],
        fingerprint=criteria_fingerprint(series_id, tags) if series_id else None,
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

    async def get_guide(self, start_epoch: int, duration_s: int) -> tuple[list[GuideChunk], int]:
        resp = await self._client.request(
            "guide.get", query={"time": start_epoch, "duration": duration_s}, deadline_s=60.0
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
        await self._client.request("rules.new", json_body=body, grant=grant, deadline_s=30.0)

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
