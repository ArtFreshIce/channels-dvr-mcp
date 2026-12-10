"""Series pass reads (private API, profile-gated)."""

from __future__ import annotations

from typing import Any

from ..api.private import PrivateApi, RawPass
from ..cache import BoundedCache
from ..cursors import Pager, PageResult, Snapshot, SnapshotMeta
from ..envelope import now_rfc3339
from ..errors import ChannelsError, ErrorCode
from ..models.domain import Pass, PassCriteria
from ..text import clean_list, clean_text, fold, normalize_query
from ..timeutil import format_utc, normalize_epoch
from .write_actions import rule_test_body_from_raw

PASSES_TTL = 10.0
MATCH_SAMPLE = 25
MATCH_MAX = 2000


def _clean_match_map(raw: dict[str, str | list[str]]) -> dict[str, str | list[str]]:
    out: dict[str, str | list[str]] = {}
    for key, value in raw.items():
        if isinstance(value, list):
            cleaned = clean_list(value, 20, 200)
            if cleaned:
                out[key] = cleaned
        else:
            text = clean_text(value, 200)
            if text:
                out[key] = text
    return out


def to_pass(raw: RawPass) -> Pass:
    match = raw.match
    return Pass(
        id=raw.id,
        name=clean_text(raw.name, 512),
        criteria=PassCriteria(
            series_id=raw.series_id,
            tags=clean_list(raw.tags, 20, 100),
            eq=_clean_match_map(match.get("EQ", {})),
            in_=_clean_match_map(match.get("IN", {})),
            ne=_clean_match_map(match.get("NE", {})),
            ni=_clean_match_map(match.get("NI", {})),
            gt=_clean_match_map(match.get("GT", {})),
            lt=_clean_match_map(match.get("LT", {})),
        ),
        paused=raw.paused,
        padding_start_seconds=raw.padding_start,
        padding_end_seconds=raw.padding_end,
        keep_num=raw.keep_num,
        keep_only=raw.keep_only,
        limit=raw.limit,
        rerecord=raw.rerecord,
        priority=raw.priority,
        duplicates=raw.duplicates,
        has_unsupported_fields=raw.has_unsupported_fields,
        revision_hash=raw.revision_hash,
        criteria_fingerprint=raw.fingerprint,
    )


class PassService:
    def __init__(self, api: PrivateApi, cache: BoundedCache, pager: Pager) -> None:
        self._api = api
        self._cache = cache
        self._pager = pager

    def invalidate(self) -> None:
        self._cache.invalidate_prefix("passes:")

    async def fetch(self, *, fresh: bool = False) -> tuple[list[RawPass], int, str]:
        """Return (passes, skipped, as_of). ``fresh=True`` bypasses the cache (write
        preconditions must never use cached facts)."""
        key = "passes:all"
        if not fresh:
            cached = self._cache.get(key)
            if cached is not None:
                return cached  # type: ignore[no-any-return]
        passes, skipped, size = await self._api.list_rules()
        value = (passes, skipped, now_rfc3339())
        if not fresh:
            self._cache.set(key, value, max(1, size), PASSES_TTL)
        return value

    async def list_passes(
        self, principal: str, query: str | None, limit: int, cursor: str | None
    ) -> PageResult:
        needle = normalize_query(query) if query else None

        async def load() -> Snapshot:
            raws, skipped, as_of = await self.fetch()
            out = [to_pass(p) for p in raws]
            if needle:
                filtered: list[Pass] = []
                for p in out:
                    haystacks = [p.name or "", p.criteria.series_id or ""]
                    for block in (
                        p.criteria.eq,
                        p.criteria.in_,
                        p.criteria.ne,
                        p.criteria.ni,
                    ):
                        for value in block.values():
                            if isinstance(value, list):
                                haystacks.extend(value)
                            else:
                                haystacks.append(value)
                    if any(needle in fold(h) for h in haystacks if h):
                        filtered.append(p)
                out = filtered
            out.sort(key=lambda p: (fold(p.name or ""), p.id or "", p.revision_hash))
            meta = SnapshotMeta(as_of=as_of)
            if skipped:
                meta.complete = False
                meta.warnings.append(f"ITEMS_SKIPPED:{skipped}")
            if any(p.id is None for p in out):
                meta.warnings.append("PASS_ID_UNAVAILABLE")
            return Snapshot(list(out), meta)

        return await self._pager.page(
            namespace="passes",
            principal=principal,
            params={"query": needle},
            limit=limit,
            cursor=cursor,
            load=load,
        )

    async def list_matches(self, pass_id: str) -> dict[str, Any]:
        """Server rule-test matches for an existing pass (guide matches, not a schedule promise)."""
        try:
            raw = await self._api.get_rule(pass_id)
        except ChannelsError as exc:
            if exc.code is ErrorCode.NOT_FOUND:
                raise ChannelsError(ErrorCode.NOT_FOUND, "No such pass.") from exc
            raise
        if raw is None or raw.id is None:
            # Fallback: some builds only list rules without a get-by-id route.
            passes, _, _ = await self.fetch(fresh=True)
            raw = next((p for p in passes if p.id == pass_id), None)
        if raw is None or raw.id is None:
            raise ChannelsError(ErrorCode.NOT_FOUND, "No such pass.")
        body = rule_test_body_from_raw(raw)
        wires = await self._api.rule_test(body)
        capped = wires[:MATCH_MAX]
        samples: list[dict[str, Any]] = []
        times = []
        for wire in capped:
            start = normalize_epoch("guide", "Time", wire.Time)
            if start is not None:
                times.append(start)
            if len(samples) < MATCH_SAMPLE:
                samples.append(
                    {
                        "title": wire.Title,
                        "episode_title": wire.EpisodeTitle,
                        "start_at": format_utc(start),
                        "program_id": wire.ProgramID,
                        "series_id": wire.SeriesID,
                        "channel": None,
                        "tags": list(wire.Tags or []),
                    }
                )
        return {
            "pass_id": raw.id,
            "pass_name": raw.name,
            "mode": "server_rule_test",
            "match_count": len(capped),
            "samples": samples,
            "coverage_start": format_utc(min(times)) if times else None,
            "coverage_end": format_utc(max(times)) if times else None,
            "complete": len(wires) <= MATCH_MAX,
            "notes": [
                "Matches are guide matches from POST /dvr/rules/test, not a promise that all "
                "will be scheduled or recorded."
            ],
        }
