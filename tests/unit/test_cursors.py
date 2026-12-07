from __future__ import annotations

import base64
import json

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import BaseModel

from channels_dvr_mcp.cache import BoundedCache
from channels_dvr_mcp.cursors import (
    CursorCodec,
    Pager,
    Snapshot,
    SnapshotMeta,
    filter_hash,
)
from channels_dvr_mcp.errors import ChannelsError, ErrorCode


class Item(BaseModel):
    n: int
    pad: str = ""


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


def codec(clock: Clock | None = None, key: bytes = b"k" * 32) -> CursorCodec:
    return CursorCodec(key, clock or Clock())


def test_roundtrip() -> None:
    c = codec()
    token = c.mint("snap", "fh", 25, "alice")
    assert c.decode(token, "fh", "alice") == ("snap", 25)


def test_cursor_is_bound_to_principal() -> None:
    c = codec()
    token = c.mint("snap", "fh", 25, "alice")
    with pytest.raises(ChannelsError) as exc:
        c.decode(token, "fh", "mallory")
    assert exc.value.code is ErrorCode.INVALID_ARGUMENT


def test_cursor_is_bound_to_filters() -> None:
    c = codec()
    token = c.mint("snap", "fh", 25, "alice")
    with pytest.raises(ChannelsError, match="different filters"):
        c.decode(token, "other", "alice")


def test_cursor_expires() -> None:
    clock = Clock()
    c = codec(clock)
    token = c.mint("snap", "fh", 1, "a")
    clock.t += 301
    with pytest.raises(ChannelsError) as exc:
        c.decode(token, "fh", "a")
    assert exc.value.code is ErrorCode.CURSOR_EXPIRED


def test_cursor_from_another_process_key_is_rejected() -> None:
    token = codec(key=b"a" * 32).mint("s", "f", 1, "p")
    with pytest.raises(ChannelsError):
        codec(key=b"b" * 32).decode(token, "f", "p")


def test_tampered_payload_is_rejected() -> None:
    c = codec()
    token = c.mint("snap", "fh", 1, "a")
    raw_b64, sig = token.split(".")
    payload = json.loads(base64.urlsafe_b64decode(raw_b64 + "=="))
    payload["i"] = 9999
    forged = base64.urlsafe_b64encode(json.dumps(payload).encode()).rstrip(b"=").decode()
    with pytest.raises(ChannelsError):
        c.decode(f"{forged}.{sig}", "fh", "a")


@given(st.text(max_size=300))
def test_decode_never_raises_anything_but_channels_error(token: str) -> None:
    with pytest.raises(ChannelsError):
        codec().decode(token, "f", "p")


def test_filter_hash_is_stable_and_sensitive() -> None:
    assert filter_hash("ns", {"a": 1, "b": 2}) == filter_hash("ns", {"b": 2, "a": 1})
    assert filter_hash("ns", {"a": 1}) != filter_hash("ns", {"a": 2})
    assert filter_hash("ns", {"a": 1}) != filter_hash("other", {"a": 1})


def make_pager() -> Pager:
    return Pager(BoundedCache(), codec())


def loader(n: int, pad: str = ""):
    async def load() -> Snapshot:
        return Snapshot([Item(n=i, pad=pad) for i in range(n)], SnapshotMeta(as_of="t"))

    return load


async def test_pages_cover_snapshot_exactly_once() -> None:
    pager = make_pager()
    seen: list[int] = []
    cursor = None
    pages = 0
    while True:
        page = await pager.page(
            namespace="ns", principal="p", params={}, limit=10, cursor=cursor, load=loader(25)
        )
        seen += [i.n for i in page.items]  # type: ignore[attr-defined]
        pages += 1
        cursor = page.next_cursor
        if cursor is None:
            break
    assert seen == list(range(25))
    assert pages == 3


async def test_snapshot_is_stable_across_pages() -> None:
    pager = make_pager()
    first = await pager.page(
        namespace="ns", principal="p", params={}, limit=5, cursor=None, load=loader(12)
    )

    async def must_not_reload() -> Snapshot:
        raise AssertionError("continuation must not reload")

    second = await pager.page(
        namespace="ns",
        principal="p",
        params={},
        limit=5,
        cursor=first.next_cursor,
        load=must_not_reload,
    )
    assert next(i.n for i in second.items) == 5  # type: ignore[attr-defined]


async def test_evicted_snapshot_gives_cursor_expired() -> None:
    cache = BoundedCache()
    pager = Pager(cache, codec())
    first = await pager.page(
        namespace="ns", principal="p", params={}, limit=5, cursor=None, load=loader(12)
    )
    cache.clear()
    with pytest.raises(ChannelsError) as exc:
        await pager.page(
            namespace="ns",
            principal="p",
            params={},
            limit=5,
            cursor=first.next_cursor,
            load=loader(12),
        )
    assert exc.value.code is ErrorCode.CURSOR_EXPIRED


async def test_page_shrinks_to_fit_byte_budget() -> None:
    pager = make_pager()
    page = await pager.page(
        namespace="ns",
        principal="p",
        params={},
        limit=100,
        cursor=None,
        load=loader(100, pad="x" * 10_000),
    )
    assert 0 < len(page.items) < 100
    assert page.next_cursor is not None  # remaining items are reachable


async def test_single_oversized_record_is_an_error_not_truncated() -> None:
    pager = make_pager()
    with pytest.raises(ChannelsError) as exc:
        await pager.page(
            namespace="ns",
            principal="p",
            params={},
            limit=1,
            cursor=None,
            load=loader(1, pad="x" * 300_000),
        )
    assert exc.value.code is ErrorCode.RESULT_TOO_LARGE
