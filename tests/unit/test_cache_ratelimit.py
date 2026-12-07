from __future__ import annotations

import asyncio

import pytest

from channels_dvr_mcp.cache import BoundedCache
from channels_dvr_mcp.errors import ChannelsError, ErrorCode
from channels_dvr_mcp.ratelimit import RateLimiter


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


def test_cache_ttl_expiry() -> None:
    clock = Clock()
    cache = BoundedCache(clock=clock)
    cache.set("k", "v", 10, ttl=5)
    assert cache.get("k") == "v"
    clock.t += 5
    assert cache.get("k") is None
    assert cache.total_bytes == 0


def test_cache_lru_eviction_by_bytes() -> None:
    cache = BoundedCache(max_bytes=100, clock=Clock())
    cache.set("a", 1, 40, 60)
    cache.set("b", 2, 40, 60)
    assert cache.get("a") == 1  # refresh a; b is now least recent
    cache.set("c", 3, 40, 60)
    assert cache.get("b") is None
    assert cache.get("a") == 1
    assert cache.get("c") == 3
    assert cache.total_bytes <= 100


def test_cache_never_stores_item_larger_than_budget() -> None:
    cache = BoundedCache(max_bytes=10, clock=Clock())
    cache.set("big", "x", 11, 60)
    assert len(cache) == 0


def test_cache_replace_and_invalidate() -> None:
    cache = BoundedCache(clock=Clock())
    cache.set("lib:a", 1, 5, 60)
    cache.set("lib:a", 2, 7, 60)
    assert cache.total_bytes == 7
    cache.set("other", 3, 1, 60)
    cache.invalidate_prefix("lib:")
    assert cache.get("lib:a") is None
    assert cache.get("other") == 3
    cache.clear()
    assert len(cache) == 0
    assert cache.total_bytes == 0


async def test_single_flight_loads_once() -> None:
    cache = BoundedCache()
    calls = 0

    async def loader() -> tuple[str, int]:
        nonlocal calls
        calls += 1
        await asyncio.sleep(0.01)
        return "value", 5

    results = await asyncio.gather(*(cache.get_or_load("k", 60, loader) for _ in range(10)))
    assert calls == 1
    assert {value for value, _ in results} == {"value"}
    assert sum(1 for _, hit in results if not hit) == 1
    assert (await cache.get_or_load("k", 60, loader))[1] is True


async def test_failed_load_is_not_cached_and_releases_lock() -> None:
    cache = BoundedCache()

    async def bad() -> tuple[str, int]:
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError):
        await cache.get_or_load("k", 60, bad)
    assert cache.get("k") is None

    async def good() -> tuple[str, int]:
        return "ok", 1

    assert (await cache.get_or_load("k", 60, good))[0] == "ok"


def test_rate_limiter_burst_then_refill() -> None:
    clock = Clock()
    rl = RateLimiter(clock=clock)
    for _ in range(3):
        rl.check("p", "read", per_minute=60, burst=3)
    with pytest.raises(ChannelsError) as exc:
        rl.check("p", "read", per_minute=60, burst=3)
    assert exc.value.code is ErrorCode.RATE_LIMITED
    assert exc.value.details["retry_after_seconds"] >= 1
    clock.t += 1.0  # one token per second at 60/min
    rl.check("p", "read", per_minute=60, burst=3)


def test_rate_limiter_isolated_per_principal_and_class() -> None:
    rl = RateLimiter(clock=Clock())
    rl.check("a", "read", 1, 1)
    rl.check("b", "read", 1, 1)
    rl.check("a", "execute", 1, 1)
    with pytest.raises(ChannelsError):
        rl.check("a", "read", 1, 1)


def test_rate_limiter_bucket_table_is_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    import channels_dvr_mcp.ratelimit as module

    monkeypatch.setattr(module, "_MAX_BUCKETS", 10)
    clock = Clock()
    rl = RateLimiter(clock=clock)
    for i in range(100):
        clock.t += 0.001
        rl.check(f"p{i}", "read", 60, 5)
    assert len(rl._buckets) <= 10
