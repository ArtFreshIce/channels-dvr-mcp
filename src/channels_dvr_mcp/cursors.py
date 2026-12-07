"""Opaque HMAC-bound cursors and snapshot paging (DESIGN.md section 5.1).

A cursor binds a snapshot ID, a filter hash, an index, the principal and an expiry. The HMAC
key is random per process, so cursors never survive a restart. A cursor never makes the
server contact the DVR again: paging reads only from the in-memory snapshot.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel

from .cache import BoundedCache
from .errors import ChannelsError, ErrorCode

CURSOR_TTL_SECONDS = 300
MAX_PAGE_BYTES = 200 * 1024  # leaves headroom under the 256 KiB tool result cap
SNAPSHOT_ITEM_COST = 1024


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def filter_hash(namespace: str, params: dict[str, Any]) -> str:
    blob = json.dumps([namespace, params], sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(blob.encode()).hexdigest()[:24]


class CursorCodec:
    def __init__(
        self,
        key: bytes | None = None,
        clock: Callable[[], float] = time.time,
        ttl: int = CURSOR_TTL_SECONDS,
    ) -> None:
        self._key = key or secrets.token_bytes(32)
        self._clock = clock
        self._ttl = ttl

    def mint(self, snapshot_id: str, fhash: str, index: int, principal: str) -> str:
        payload = {
            "s": snapshot_id,
            "f": fhash,
            "i": index,
            "p": hashlib.sha256(principal.encode()).hexdigest()[:16],
            "e": int(self._clock()) + self._ttl,
        }
        raw = json.dumps(payload, separators=(",", ":")).encode()
        sig = hmac.new(self._key, raw, hashlib.sha256).digest()
        return f"{_b64(raw)}.{_b64(sig)}"

    def decode(self, token: str, fhash: str, principal: str) -> tuple[str, int]:
        invalid = ChannelsError(ErrorCode.INVALID_ARGUMENT, "Invalid cursor.")
        try:
            raw_b64, sig_b64 = token.split(".", 1)
            raw, sig = _unb64(raw_b64), _unb64(sig_b64)
        except (ValueError, TypeError):
            raise invalid from None
        expected = hmac.new(self._key, raw, hashlib.sha256).digest()
        if not hmac.compare_digest(sig, expected):
            raise invalid
        try:
            payload = json.loads(raw)
            snapshot_id, f, index, p, exp = (
                payload["s"],
                payload["f"],
                payload["i"],
                payload["p"],
                payload["e"],
            )
        except (ValueError, KeyError, TypeError):
            raise invalid from None
        if not (isinstance(index, int) and index >= 0 and isinstance(snapshot_id, str)):
            raise invalid
        if exp < self._clock():
            raise ChannelsError(
                ErrorCode.CURSOR_EXPIRED, "The cursor has expired; repeat the query."
            )
        wanted = hashlib.sha256(principal.encode()).hexdigest()[:16]
        if not hmac.compare_digest(str(p), wanted):
            raise invalid
        if f != fhash:
            raise ChannelsError(
                ErrorCode.INVALID_ARGUMENT, "The cursor was issued for different filters."
            )
        return snapshot_id, index


@dataclass
class SnapshotMeta:
    as_of: str
    complete: bool = True
    coverage_start: str | None = None
    coverage_end: str | None = None
    warnings: list[str] = field(default_factory=list)


@dataclass
class Snapshot:
    items: Sequence[BaseModel]
    meta: SnapshotMeta


@dataclass
class PageResult:
    items: Sequence[BaseModel]
    next_cursor: str | None
    meta: SnapshotMeta


class Pager:
    def __init__(self, cache: BoundedCache, codec: CursorCodec) -> None:
        self._cache = cache
        self._codec = codec

    async def page(
        self,
        *,
        namespace: str,
        principal: str,
        params: dict[str, Any],
        limit: int,
        cursor: str | None,
        load: Callable[[], Awaitable[Snapshot]],
    ) -> PageResult:
        fhash = filter_hash(namespace, params)
        if cursor is None:
            snapshot = await load()
            snapshot_id = uuid.uuid4().hex
            self._cache.set(
                f"snap:{snapshot_id}",
                snapshot,
                SNAPSHOT_ITEM_COST * (len(snapshot.items) + 1),
                CURSOR_TTL_SECONDS,
            )
            index = 0
        else:
            snapshot_id, index = self._codec.decode(cursor, fhash, principal)
            cached = self._cache.get(f"snap:{snapshot_id}")
            if cached is None:
                raise ChannelsError(
                    ErrorCode.CURSOR_EXPIRED, "The cursor has expired; repeat the query."
                )
            snapshot = cached
        window = snapshot.items[index : index + limit]
        window = _fit(window)
        end = index + len(window)
        next_cursor = (
            self._codec.mint(snapshot_id, fhash, end, principal)
            if end < len(snapshot.items)
            else None
        )
        return PageResult(window, next_cursor, snapshot.meta)


def _fit(items: Sequence[BaseModel]) -> Sequence[BaseModel]:
    """Shrink a page until it fits the per-result byte budget; never truncate a record."""
    window = items
    while window:
        size = sum(len(i.model_dump_json()) for i in window)
        if size <= MAX_PAGE_BYTES:
            return window
        if len(window) == 1:
            raise ChannelsError(
                ErrorCode.RESULT_TOO_LARGE, "A single record exceeds the result size limit."
            )
        window = window[: max(1, len(window) // 2)]
    return window
