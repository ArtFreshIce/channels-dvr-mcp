"""Guide search: bounded windows fetched in <=8h chunks with honest coverage reporting."""

from __future__ import annotations

import asyncio
import hashlib
import math
from datetime import UTC, datetime, timedelta
from typing import Any

from ..api.private import GuideChunk, PrivateApi
from ..cache import BoundedCache
from ..cursors import Pager, PageResult, Snapshot, SnapshotMeta
from ..envelope import now_rfc3339
from ..errors import ChannelsError, ErrorCode
from ..models.domain import Airing
from ..models.wire import GuideAiringWire, GuideChannelWire
from ..text import clean_list, clean_text, fold, normalize_query
from ..timeutil import format_local, format_utc, load_zone, normalize_epoch, parse_rfc3339

GUIDE_TTL = 60.0
CHUNK_SECONDS = 8 * 3600
MAX_WINDOW = timedelta(days=7)
MAX_AGGREGATE_BYTES = 32 * 1024 * 1024
TOTAL_DEADLINE_SECONDS = 60.0
MAX_CHANNEL_FILTER = 50


def airing_ref(channel: str | None, wire: GuideAiringWire) -> str:
    blob = f"airing|{channel}|{wire.Time}|{wire.SeriesID}|{wire.ProgramID}|{wire.Title}"
    return "air_" + hashlib.sha256(blob.encode()).hexdigest()[:24]


def channel_key(channel: GuideChannelWire) -> str | None:
    return channel.Number or channel.ChannelID


def to_airing(
    channel: GuideChannelWire, wire: GuideAiringWire, zone: Any, warnings: list[str]
) -> Airing:
    start = normalize_epoch("guide", "Time", wire.Time, warnings)
    end = (
        start + timedelta(seconds=wire.Duration)
        if start is not None and wire.Duration is not None and wire.Duration >= 0
        else None
    )
    chan = channel_key(channel)
    return Airing(
        airing_ref=airing_ref(chan, wire),
        series_id=wire.SeriesID,
        program_id=wire.ProgramID,
        title=clean_text(wire.Title, 512) or "Unknown title",
        episode_title=clean_text(wire.EpisodeTitle, 512),
        summary=clean_text(wire.Summary, 2000),
        channel=clean_text(chan, 64),
        channel_name=clean_text(channel.Name, 128),
        start_at=format_utc(start),
        end_at=format_utc(end),
        start_local=format_local(start, zone),
        tags=clean_list(wire.Tags, 30, 100),
        cast=clean_list(wire.Cast, 50, 200),
    )


def _overlaps(airing: Airing, start: datetime, end: datetime) -> bool:
    if airing.start_at is None:
        return False
    a_start = datetime.strptime(airing.start_at, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    a_end = (
        datetime.strptime(airing.end_at, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
        if airing.end_at
        else a_start
    )
    return a_start < end and (a_end > start or (a_end == a_start and a_start >= start))


class GuideService:
    def __init__(self, api: PrivateApi, cache: BoundedCache, pager: Pager) -> None:
        self._api = api
        self._cache = cache
        self._pager = pager

    async def resolve_airing_ref(self, ref: str) -> tuple[str | None, GuideAiringWire, Airing]:
        """Resolve an ``airing_ref`` against the next 7 days of guide data."""
        now = datetime.now(UTC).replace(microsecond=0)
        pairs, _meta = await self.fetch_window(now, now + MAX_WINDOW, fresh=True)
        warnings: list[str] = []
        zone = None
        for channel, wire in pairs:
            chan = channel_key(channel)
            if airing_ref(chan, wire) == ref:
                airing = to_airing(channel, wire, zone, warnings)
                return chan, wire, airing
        raise ChannelsError(
            ErrorCode.NOT_FOUND,
            "airing_ref could not be resolved in the next 7 days of guide data.",
        )

    def validate_window(self, start: str, end: str) -> tuple[datetime, datetime]:
        start_dt = parse_rfc3339(start, field="start")
        end_dt = parse_rfc3339(end, field="end")
        if end_dt <= start_dt:
            raise ChannelsError(ErrorCode.INVALID_ARGUMENT, "end must be after start.")
        if end_dt - start_dt > MAX_WINDOW:
            raise ChannelsError(
                ErrorCode.INVALID_ARGUMENT, "The guide window may not exceed 7 days."
            )
        return start_dt, end_dt

    async def fetch_window(
        self, start_dt: datetime, end_dt: datetime, *, fresh: bool = False
    ) -> tuple[list[tuple[GuideChannelWire, GuideAiringWire]], SnapshotMeta]:
        """Fetch every chunk of the window; return raw wires and honest coverage metadata."""
        total = (end_dt - start_dt).total_seconds()
        count = math.ceil(total / CHUNK_SECONDS)
        starts = [int(start_dt.timestamp()) + i * CHUNK_SECONDS for i in range(count)]
        used_bytes = 0
        lock = asyncio.Lock()

        async def one(ts: int) -> tuple[int, list[GuideChunk]]:
            nonlocal used_bytes
            duration = min(CHUNK_SECONDS, int(end_dt.timestamp()) - ts)
            key = f"guide:{ts}:{duration}"
            if not fresh:
                cached = self._cache.get(key)
                if cached is not None:
                    return ts, cached
            chunks, size = await self._api.get_guide(ts, duration)
            async with lock:
                used_bytes += size
                if used_bytes > MAX_AGGREGATE_BYTES:
                    raise ChannelsError(
                        ErrorCode.RESULT_TOO_LARGE,
                        "The guide window is too large; narrow the time window.",
                    )
            self._cache.set(key, chunks, size, GUIDE_TTL)
            return ts, chunks

        try:
            async with asyncio.timeout(TOTAL_DEADLINE_SECONDS):
                results = await asyncio.gather(*(one(ts) for ts in starts), return_exceptions=True)
        except TimeoutError:
            raise ChannelsError(
                ErrorCode.UPSTREAM_UNAVAILABLE,
                "The guide took too long. Try a shorter time window. Nothing was changed.",
            ) from None

        ok: list[tuple[int, list[GuideChunk]]] = []
        errors: list[ChannelsError] = []
        for res in results:
            if isinstance(res, ChannelsError):
                errors.append(res)
            elif isinstance(res, BaseException):
                raise res
            else:
                ok.append(res)
        if not ok:
            raise errors[0]
        if any(e.code is ErrorCode.RESULT_TOO_LARGE for e in errors):
            raise next(e for e in errors if e.code is ErrorCode.RESULT_TOO_LARGE)

        meta = SnapshotMeta(as_of=now_rfc3339())
        covered_start = min(ts for ts, _ in ok)
        covered_end = max(min(ts + CHUNK_SECONDS, int(end_dt.timestamp())) for ts, _ in ok)
        meta.coverage_start = format_utc(datetime.fromtimestamp(covered_start, tz=UTC))
        meta.coverage_end = format_utc(datetime.fromtimestamp(covered_end, tz=UTC))
        if errors:
            meta.complete = False
            meta.warnings.append(f"GUIDE_CHUNKS_FAILED:{len(errors)}/{len(starts)}")
        pairs: list[tuple[GuideChannelWire, GuideAiringWire]] = []
        seen: set[tuple[str | None, Any, str | None, str | None]] = set()
        for _, chunks in sorted(ok, key=lambda x: x[0]):
            for chunk in chunks:
                for wire in chunk.airings:
                    ident = (channel_key(chunk.channel), wire.Time, wire.ProgramID, wire.Title)
                    if ident in seen:
                        continue
                    seen.add(ident)
                    pairs.append((chunk.channel, wire))
        return pairs, meta

    async def search(
        self,
        principal: str,
        query: str,
        start: str,
        end: str,
        channels: list[str] | None,
        timezone: str | None,
        limit: int,
        cursor: str | None,
    ) -> PageResult:
        needle = normalize_query(query)
        start_dt, end_dt = self.validate_window(start, end)
        if channels is not None and not 1 <= len(channels) <= MAX_CHANNEL_FILTER:
            raise ChannelsError(ErrorCode.INVALID_ARGUMENT, "channels must contain 1-50 entries.")
        zone = load_zone(timezone)
        wanted = set(channels) if channels else None

        async def load() -> Snapshot:
            pairs, meta = await self.fetch_window(start_dt, end_dt)
            warnings: list[str] = []
            matches: list[Airing] = []
            missing_cast = 0
            for channel, wire in pairs:
                if wanted is not None and not ({channel.Number, channel.ChannelID} & wanted):
                    continue
                if not wire.has_cast_field:
                    missing_cast += 1
                airing = to_airing(channel, wire, zone, warnings)
                if not _overlaps(airing, start_dt, end_dt):
                    continue
                haystack = [airing.title, airing.episode_title, airing.summary, *airing.cast]
                if any(isinstance(h, str) and needle in fold(h) for h in haystack):
                    matches.append(airing)
            matches.sort(key=lambda a: (a.start_at or "", a.channel or "", a.airing_ref))
            meta.warnings.extend(sorted(set(warnings)))
            if missing_cast:
                meta.warnings.append("CAST_DATA_INCOMPLETE")
            return Snapshot(list(matches), meta)

        return await self._pager.page(
            namespace="guide",
            principal=principal,
            params={
                "q": needle,
                "start": start_dt.isoformat(),
                "end": end_dt.isoformat(),
                "channels": sorted(channels) if channels else None,
                "tz": timezone,
            },
            limit=limit,
            cursor=cursor,
            load=load,
        )
