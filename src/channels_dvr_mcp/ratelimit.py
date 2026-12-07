"""Per-principal token-bucket rate limiting (DESIGN.md section 9.2)."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass

from .errors import ChannelsError, ErrorCode

_MAX_BUCKETS = 10_000


@dataclass
class _Bucket:
    tokens: float
    updated: float


class RateLimiter:
    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._buckets: dict[tuple[str, str], _Bucket] = {}

    def check(self, principal: str, klass: str, per_minute: int, burst: int) -> None:
        """Consume one token or raise ``RATE_LIMITED`` with a retry hint."""
        now = self._clock()
        key = (principal, klass)
        rate = per_minute / 60.0
        bucket = self._buckets.get(key)
        if bucket is None:
            if len(self._buckets) >= _MAX_BUCKETS:
                self._evict(now)
            bucket = _Bucket(tokens=float(burst), updated=now)
            self._buckets[key] = bucket
        bucket.tokens = min(float(burst), bucket.tokens + (now - bucket.updated) * rate)
        bucket.updated = now
        if bucket.tokens < 1.0:
            wait = (1.0 - bucket.tokens) / rate
            raise ChannelsError(
                ErrorCode.RATE_LIMITED,
                "Rate limit exceeded; slow down.",
                details={"retry_after_seconds": max(1, round(wait))},
            )
        bucket.tokens -= 1.0

    def _evict(self, now: float) -> None:
        # Drop the least recently used half; a flood of principals cannot grow memory.
        ordered = sorted(self._buckets.items(), key=lambda kv: kv[1].updated)
        for key, _ in ordered[: len(ordered) // 2]:
            del self._buckets[key]
