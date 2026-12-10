"""Library and jobs service: normalization, literal search, stable sorting, snapshot paging."""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from zoneinfo import ZoneInfo

from ..api.public import Fetched, PublicApi
from ..cache import BoundedCache
from ..cursors import Pager, PageResult, Snapshot, SnapshotMeta
from ..envelope import now_rfc3339
from ..errors import ChannelsError, ErrorCode
from ..models.domain import Job, Recording, RecordingDetail, Show
from ..models.wire import JobWire, RecordingWire, ShowWire
from ..text import clean_list, clean_text, fold, normalize_query
from ..timeutil import format_local, format_utc, load_zone, normalize_epoch, parse_rfc3339


def _revision(*parts: Any) -> str:
    blob = json.dumps(parts, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(blob.encode()).hexdigest()[:32]


LIBRARY_TTL = 30.0
JOBS_TTL = 10.0
MAX_JOB_WINDOW = timedelta(days=31)
UNKNOWN_TITLE = "Unknown title"


def to_show(wire: ShowWire, warnings: list[str]) -> Show:
    return Show(
        id=wire.id,
        name=clean_text(wire.name, 512) or UNKNOWN_TITLE,
        episode_count=wire.episode_count,
        unwatched_count=wire.number_unwatched,
        updated_at=format_utc(normalize_epoch("show", "updated_at", wire.updated_at, warnings)),
    )


def to_recording(kind: str, wire: RecordingWire, warnings: list[str]) -> RecordingDetail:
    summary = clean_text(wire.full_summary or wire.summary, 2000)
    locked = wire.locked if kind == "episode" else None
    return RecordingDetail(
        id=wire.id,
        kind=kind,
        title=clean_text(wire.title, 512) or UNKNOWN_TITLE,
        episode_title=clean_text(wire.episode_title, 512),
        show_id=wire.show_id,
        program_id=wire.program_id,
        channel=clean_text(wire.channel, 64),
        duration_seconds=wire.duration,
        watched=wire.watched,
        completed=wire.completed,
        # The movie page documents no `locked`: it stays null (unknown), never false.
        locked=locked,
        corrupted=wire.corrupted,
        recorded_at=format_utc(normalize_epoch(kind, "created_at", wire.created_at, warnings)),
        updated_at=format_utc(normalize_epoch(kind, "updated_at", wire.updated_at, warnings)),
        revision_hash=_revision(wire.id, wire.updated_at, locked, wire.watched, wire.completed),
        summary=summary,
        genres=clean_list(wire.genres, 20, 100),
        tags=clean_list(wire.tags, 30, 100),
        cast=clean_list(wire.cast, 50, 200),
        season_number=wire.season_number,
        episode_number=wire.episode_number,
        original_air_date=clean_text(wire.original_air_date, 32),
    )


def to_job(wire: JobWire, zone: ZoneInfo | None, warnings: list[str]) -> Job:
    start = normalize_epoch("job", "start_time", wire.start_time, warnings)
    end = normalize_epoch("job", "end_time", wire.end_time, warnings)
    if end is None and start is not None and wire.duration is not None and wire.duration >= 0:
        end = start + timedelta(seconds=wire.duration)
    return Job(
        id=wire.id,
        name=clean_text(wire.name, 512),
        start_at=format_utc(start),
        end_at=format_utc(end),
        start_local=format_local(start, zone),
        end_local=format_local(end, zone),
        candidate_channels=clean_list(wire.channels, 100, 64),
        selected_channel=clean_text(wire.channel, 64),
        skipped=wire.skipped,
        failed=wire.failed,
        error_summary=clean_text(wire.error, 300),
        program_id=wire.item.program_id if wire.item else None,
        revision_hash=_revision(
            wire.id, wire.updated_at, wire.skipped, wire.failed, wire.start_time
        ),
    )


def _text_matches(needle: str, *haystacks: Any) -> bool:
    for hay in haystacks:
        if isinstance(hay, str) and needle in fold(hay):
            return True
        if isinstance(hay, list) and any(isinstance(h, str) and needle in fold(h) for h in hay):
            return True
    return False


class LibraryService:
    def __init__(
        self,
        api: PublicApi,
        cache: BoundedCache,
        pager: Pager,
        clock: Any = time.time,
    ) -> None:
        self._api = api
        self._cache = cache
        self._pager = pager
        self._clock = clock

    def invalidate(self) -> None:
        self._cache.invalidate_prefix("lib:")

    # -- cached fetch helpers ------------------------------------------------------------

    async def _cached(self, key: str, ttl: float, fetch: Any) -> tuple[Fetched[Any], str]:
        async def loader() -> tuple[Any, int]:
            fetched = await fetch()
            return (fetched, now_rfc3339()), max(1, fetched.size_bytes)

        value, _ = await self._cache.get_or_load(key, ttl, loader)
        return cast("tuple[Fetched[Any], str]", value)

    async def all_recordings(self) -> tuple[list[RecordingDetail], list[str], int, str]:
        """Episodes (source=recordings) and movies as normalized details.

        Returns (items, warnings, skipped_count, as_of).
        """
        (eps, eps_asof), (movies, movies_asof) = await asyncio.gather(
            self._cached("lib:episodes", LIBRARY_TTL, self._api.list_episodes),
            self._cached("lib:movies", LIBRARY_TTL, self._api.list_movies),
        )
        warnings: list[str] = []
        items = [to_recording("episode", w, warnings) for w in eps.items]
        items += [to_recording("movie", w, warnings) for w in movies.items]
        return items, warnings, eps.skipped + movies.skipped, min(eps_asof, movies_asof)

    # -- tools ---------------------------------------------------------------------------

    async def list_shows(
        self, principal: str, query: str | None, limit: int, cursor: str | None
    ) -> PageResult:
        needle = normalize_query(query) if query else None

        async def load() -> Snapshot:
            fetched, as_of = await self._cached("lib:shows", LIBRARY_TTL, self._api.list_shows)
            warnings: list[str] = []
            shows = [to_show(w, warnings) for w in fetched.items]
            raw_by_id = {w.id: w for w in fetched.items}
            if needle:
                shows = [s for s in shows if _text_matches(needle, s.name, raw_by_id[s.id].summary)]
            shows.sort(key=lambda s: (fold(s.name), s.id))
            return Snapshot(shows, _meta(as_of, fetched.skipped, warnings))

        return await self._pager.page(
            namespace="shows",
            principal=principal,
            params={"query": needle},
            limit=limit,
            cursor=cursor,
            load=load,
        )

    async def list_recordings(
        self,
        principal: str,
        kind: str | None,
        show_id: str | None,
        query: str | None,
        watched: bool | None,
        limit: int,
        cursor: str | None,
    ) -> PageResult:
        if show_id is not None and kind == "movie":
            raise ChannelsError(
                ErrorCode.INVALID_ARGUMENT, "show_id cannot be combined with kind=movie."
            )
        needle = normalize_query(query) if query else None

        async def load() -> Snapshot:
            warnings: list[str] = []
            skipped = 0
            items: list[RecordingDetail] = []
            as_of = now_rfc3339()
            if show_id is not None:
                fetched, as_of = await self._cached(
                    f"lib:show-eps:{show_id}:{watched}",
                    LIBRARY_TTL,
                    lambda: self._api.list_show_episodes(show_id, watched=watched),
                )
                skipped += fetched.skipped
                items += [to_recording("episode", w, warnings) for w in fetched.items]
            else:
                if kind in (None, "episode"):
                    fetched, as_of = await self._cached(
                        f"lib:episodes:{watched}",
                        LIBRARY_TTL,
                        lambda: self._api.list_episodes(watched=watched),
                    )
                    skipped += fetched.skipped
                    items += [to_recording("episode", w, warnings) for w in fetched.items]
                if kind in (None, "movie"):
                    fetched_m, as_of_m = await self._cached(
                        f"lib:movies:{watched}",
                        LIBRARY_TTL,
                        lambda: self._api.list_movies(watched=watched),
                    )
                    skipped += fetched_m.skipped
                    as_of = min(as_of, as_of_m)
                    items += [to_recording("movie", w, warnings) for w in fetched_m.items]
            if needle:
                items = [
                    r
                    for r in items
                    if _text_matches(needle, r.title, r.episode_title, r.summary, r.cast, r.genres)
                ]
            _sort_recordings(items)
            return Snapshot([_list_view(r) for r in items], _meta(as_of, skipped, warnings))

        return await self._pager.page(
            namespace="recordings",
            principal=principal,
            params={"kind": kind, "show_id": show_id, "query": needle, "watched": watched},
            limit=limit,
            cursor=cursor,
            load=load,
        )

    async def get_recording(
        self, kind: str, recording_id: str
    ) -> tuple[RecordingDetail, list[str]]:
        warnings: list[str] = ["SOURCE_NOT_FILTERED"]
        wire = (
            await self._api.get_episode(recording_id)
            if kind == "episode"
            else await self._api.get_movie(recording_id)
        )
        return to_recording(kind, wire, warnings), warnings

    async def list_jobs(
        self,
        principal: str,
        start: str | None,
        end: str | None,
        failed: bool | None,
        timezone: str | None,
        limit: int,
        cursor: str | None,
    ) -> PageResult:
        start_dt = parse_rfc3339(start, field="start") if start else None
        end_dt = parse_rfc3339(end, field="end") if end else None
        if start_dt and end_dt:
            if end_dt <= start_dt:
                raise ChannelsError(ErrorCode.INVALID_ARGUMENT, "end must be after start.")
            if end_dt - start_dt > MAX_JOB_WINDOW:
                raise ChannelsError(
                    ErrorCode.INVALID_ARGUMENT, "The job window may not exceed 31 days."
                )
        zone = load_zone(timezone)

        async def load() -> Snapshot:
            fetched, as_of = await self._cached("lib:jobs", JOBS_TTL, self._api.list_jobs)
            warnings: list[str] = []
            jobs = [to_job(w, zone, warnings) for w in fetched.items]
            untimed = 0
            if start_dt or end_dt:
                kept: list[Job] = []
                for job in jobs:
                    j_start = _parse_opt(job.start_at)
                    j_end = _parse_opt(job.end_at) or j_start
                    if j_start is None or j_end is None:
                        untimed += 1
                        continue
                    # Overlap with [start, end): job.start < end and job.end > start.
                    if (end_dt is None or j_start < end_dt) and (
                        start_dt is None or j_end > start_dt
                    ):
                        kept.append(job)
                jobs = kept
            if failed is not None:
                jobs = [j for j in jobs if j.failed is failed]
            jobs.sort(key=lambda j: (j.start_at or "9999", j.id))
            meta = _meta(as_of, fetched.skipped, warnings)
            if untimed:
                meta.complete = False
                meta.warnings.append(f"JOBS_WITHOUT_TIME:{untimed}")
            return Snapshot(jobs, meta)

        return await self._pager.page(
            namespace="jobs",
            principal=principal,
            params={
                "start": start_dt.isoformat() if start_dt else None,
                "end": end_dt.isoformat() if end_dt else None,
                "failed": failed,
                "timezone": timezone,
            },
            limit=limit,
            cursor=cursor,
            load=load,
        )

    async def all_jobs(self) -> tuple[list[Job], int]:
        fetched, _ = await self._cached("lib:jobs", JOBS_TTL, self._api.list_jobs)
        warnings: list[str] = []
        return [to_job(w, None, warnings) for w in fetched.items], fetched.skipped


def _parse_opt(value: str | None) -> datetime | None:
    if value is None:
        return None
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)


def _meta(as_of: str, skipped: int, warnings: list[str]) -> SnapshotMeta:
    meta = SnapshotMeta(as_of=as_of, warnings=sorted(set(warnings)))
    if skipped:
        meta.complete = False
        meta.warnings.append(f"ITEMS_SKIPPED:{skipped}")
    return meta


def _sort_recordings(items: list[RecordingDetail]) -> None:
    """Newest first; ties broken by resource kind then ID (stable, reproducible paging)."""
    items.sort(key=lambda r: (r.kind, r.id))
    items.sort(key=lambda r: r.recorded_at or "", reverse=True)


def _list_view(r: RecordingDetail) -> Recording:
    """List results carry the compact fields only; details come from get_recording."""
    return Recording.model_validate(r.model_dump(include=set(Recording.model_fields)))
