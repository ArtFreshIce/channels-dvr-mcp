"""Bounded in-memory TTL/LRU cache with a total byte budget (DESIGN.md section 7.1)."""

from __future__ import annotations

import asyncio
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

DEFAULT_MAX_BYTES = 64 * 1024 * 1024


@dataclass
class _Entry:
    value: Any
    size: int
    expires_at: float


class BoundedCache:
    """LRU cache bounded by total estimated bytes, with per-entry TTL and single-flight loads.

    Cached facts are advisory. Final write preconditions must never read from this cache.
    """

    def __init__(
        self,
        max_bytes: int = DEFAULT_MAX_BYTES,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._max_bytes = max_bytes
        self._clock = clock
        self._entries: OrderedDict[str, _Entry] = OrderedDict()
        self._bytes = 0
        self._locks: dict[str, asyncio.Lock] = {}

    @property
    def total_bytes(self) -> int:
        return self._bytes

    def __len__(self) -> int:
        return len(self._entries)

    def get(self, key: str) -> Any | None:
        entry = self._entries.get(key)
        if entry is None:
            return None
        if entry.expires_at <= self._clock():
            self._remove(key)
            return None
        self._entries.move_to_end(key)
        return entry.value

    def set(self, key: str, value: Any, size: int, ttl: float) -> None:
        size = max(1, size)
        self._remove(key)
        if size > self._max_bytes:
            return  # larger than the whole budget: never cache
        self._entries[key] = _Entry(value, size, self._clock() + ttl)
        self._bytes += size
        while self._bytes > self._max_bytes and self._entries:
            oldest = next(iter(self._entries))
            self._remove(oldest)

    def _remove(self, key: str) -> None:
        entry = self._entries.pop(key, None)
        if entry is not None:
            self._bytes -= entry.size

    def invalidate_prefix(self, prefix: str) -> None:
        for key in [k for k in self._entries if k.startswith(prefix)]:
            self._remove(key)

    def clear(self) -> None:
        self._entries.clear()
        self._bytes = 0

    async def get_or_load(
        self,
        key: str,
        ttl: float,
        loader: Callable[[], Awaitable[tuple[Any, int]]],
    ) -> tuple[Any, bool]:
        """Return ``(value, from_cache)``; concurrent misses for a key share one load."""
        cached = self.get(key)
        if cached is not None:
            return cached, True
        lock = self._locks.setdefault(key, asyncio.Lock())
        try:
            async with lock:
                cached = self.get(key)
                if cached is not None:
                    return cached, True
                value, size = await loader()
                self.set(key, value, size, ttl)
                return value, False
        finally:
            if not lock.locked():
                self._locks.pop(key, None)
