"""Series pass reads (private API, profile-gated)."""

from __future__ import annotations

from ..api.private import PrivateApi, RawPass
from ..cache import BoundedCache
from ..cursors import Pager, PageResult, Snapshot, SnapshotMeta
from ..envelope import now_rfc3339
from ..models.domain import Pass, PassCriteria
from ..text import clean_list, clean_text, fold, normalize_query

PASSES_TTL = 10.0


def to_pass(raw: RawPass) -> Pass:
    return Pass(
        id=raw.id,
        name=clean_text(raw.name, 512),
        criteria=PassCriteria(series_id=raw.series_id, tags=clean_list(raw.tags, 20, 100)),
        paused=raw.paused,
        padding_start_seconds=raw.padding_start,
        padding_end_seconds=raw.padding_end,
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
                out = [
                    p
                    for p in out
                    if (p.name and needle in fold(p.name))
                    or (p.criteria.series_id and needle in fold(p.criteria.series_id))
                ]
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
