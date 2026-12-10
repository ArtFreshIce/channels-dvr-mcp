"""The outbound DVR client: allowlist enforcement, pinning, retries, limits, breaker."""

from __future__ import annotations

import json
from collections.abc import Callable

import httpx
import pytest

from channels_dvr_mcp.api.client import (
    BREAKER_OPEN_SECONDS,
    DvrClient,
    WriteGrant,
    check_json_limits,
    parse_json_bytes,
)
from channels_dvr_mcp.errors import ChannelsError, ErrorCode, OutcomeUnknownError

from ..conftest import make_settings

Handler = Callable[[httpx.Request], httpx.Response]


def json_response(data: object, status: int = 200, **kw: object) -> httpx.Response:
    return httpx.Response(status, json=data, **kw)  # type: ignore[arg-type]


class Env:
    def __init__(self) -> None:
        self.now = 1000.0
        self.slept: list[float] = []
        self.requests: list[httpx.Request] = []
        self.handler: Handler = lambda r: json_response([])
        self.resolved = ["192.168.1.50"]

    def clock(self) -> float:
        return self.now

    async def sleep(self, delay: float) -> None:
        self.slept.append(delay)
        self.now += delay

    async def resolver(self, host: str, port: int) -> list[str]:
        return list(self.resolved)

    def transport(self) -> httpx.MockTransport:
        def handle(request: httpx.Request) -> httpx.Response:
            self.requests.append(request)
            return self.handler(request)

        return httpx.MockTransport(handle)


def make_client(env: Env, url: str = "http://dvr.lan:8089", **settings: object) -> DvrClient:
    s = make_settings(dvr_url=url, **settings)
    return DvrClient(
        s,
        transport=env.transport(),
        resolver=env.resolver,
        clock=env.clock,
        sleep=env.sleep,
        preview_enabled=lambda: True,
    )


@pytest.fixture
def env() -> Env:
    return Env()


async def test_connection_is_pinned_to_validated_ip_with_host_header(env: Env) -> None:
    client = make_client(env)
    await client.start()
    await client.request("jobs.list")
    request = env.requests[0]
    assert request.url.host == "192.168.1.50"
    assert request.headers["host"] == "dvr.lan:8089"
    assert request.headers["accept"] == "application/json"
    await client.close()


async def test_start_fails_closed_when_dns_points_outside_allowlist(env: Env) -> None:
    env.resolved = ["10.9.9.9"]
    client = make_client(env)
    with pytest.raises(Exception, match="outside allowed_dvr_ips"):
        await client.start()


async def test_dns_change_after_start_poisons_the_client(env: Env) -> None:
    client = make_client(env)
    await client.start()
    await client.request("jobs.list")
    env.resolved = ["169.254.169.254"]  # rebinding to cloud metadata
    env.now += 61
    with pytest.raises(ChannelsError) as exc:
        await client.request("jobs.list")
    assert exc.value.code is ErrorCode.UPSTREAM_UNAVAILABLE
    assert exc.value.retryable is False
    sent = len(env.requests)
    env.resolved = ["192.168.1.50"]  # even if DNS "recovers", the client stays closed
    env.now += 61
    with pytest.raises(ChannelsError):
        await client.request("jobs.list")
    assert len(env.requests) == sent


async def test_transient_dns_failure_keeps_last_validated_address(env: Env) -> None:
    client = make_client(env)
    await client.start()
    await client.request("jobs.list")

    async def boom(host: str, port: int) -> list[str]:
        raise OSError("resolver down")

    client.resolver = boom
    env.now += 61
    await client.request("jobs.list")  # still uses 192.168.1.50
    assert env.requests[-1].url.host == "192.168.1.50"


async def test_dns_refresh_to_another_allowed_address_is_followed(env: Env) -> None:
    client = make_client(env)
    await client.start()
    env.resolved = ["192.168.1.77"]
    env.now += 61
    await client.request("jobs.list")
    assert env.requests[-1].url.host == "192.168.1.77"


async def test_redirects_are_refused_not_followed(env: Env) -> None:
    env.handler = lambda r: httpx.Response(302, headers={"location": "http://169.254.169.254/"})
    client = make_client(env)
    await client.start()
    with pytest.raises(ChannelsError) as exc:
        await client.request("jobs.list")
    assert exc.value.code is ErrorCode.UPSTREAM_PROTOCOL_ERROR
    assert len(env.requests) == 1


async def test_unknown_route_and_method_confusion_are_impossible(env: Env) -> None:
    client = make_client(env)
    await client.start()
    for key in ("tuner.delete", "does.not.exist", "GET /api/v1/jobs", "../../etc/passwd"):
        with pytest.raises(ChannelsError) as exc:
            await client.request(key)
        assert exc.value.code is ErrorCode.INTERNAL_ERROR
    assert env.requests == []


async def test_invalid_path_and_query_parameters_are_rejected(env: Env) -> None:
    client = make_client(env)
    await client.start()
    with pytest.raises(ChannelsError):
        await client.request("jobs.list", path_params={"id": "1"})  # unexpected param
    with pytest.raises(ChannelsError):
        await client.request("jobs.get")  # missing param
    with pytest.raises(ChannelsError):
        await client.request("jobs.list", query={"evil": "1"})
    assert env.requests == []


async def test_ids_are_encoded_as_one_path_segment(env: Env) -> None:
    client = make_client(env)
    await client.start()
    await client.request("jobs.get", path_params={"id": "../../dvr/rules?x=1#y"})
    raw = env.requests[0].url.raw_path.decode()
    assert raw == "/api/v1/jobs/..%2F..%2Fdvr%2Frules%3Fx%3D1%23y"


async def test_write_route_needs_enabled_writes_and_a_grant(env: Env) -> None:
    ro = make_client(env)
    await ro.start()
    with pytest.raises(ChannelsError) as exc:
        await ro.request("rules.new", json_body={}, grant=WriteGrant("create_pass", "p"))
    assert exc.value.code is ErrorCode.UNSUPPORTED_CAPABILITY  # no profile configured

    import tempfile
    from pathlib import Path

    rw = make_client(
        env,
        enable_writes=True,
        private_api_profile="community-2026-12",
        state_dir=Path(tempfile.mkdtemp()),
    )
    await rw.start()
    with pytest.raises(ChannelsError) as exc:
        await rw.request("rules.new", json_body={})
    assert exc.value.code is ErrorCode.FORBIDDEN
    assert env.requests == []


async def test_preview_route_needs_verified_capability(env: Env) -> None:
    client = make_client(env, private_api_profile="community-2026-12")
    client.preview_enabled = lambda: False
    await client.start()
    with pytest.raises(ChannelsError) as exc:
        await client.request("rules.test", json_body={"Name": "x", "EQ": {}})
    assert exc.value.details["capability"] == "preview"
    client.preview_enabled = lambda: True
    await client.request("rules.test", json_body={"Name": "x", "EQ": {}})
    assert env.requests[-1].method == "POST"


async def test_private_routes_need_a_profile(env: Env) -> None:
    client = make_client(env)
    await client.start()
    with pytest.raises(ChannelsError) as exc:
        await client.request("rules.list")
    assert exc.value.code is ErrorCode.UNSUPPORTED_CAPABILITY


# -- retries ---------------------------------------------------------------------------


async def test_reads_retry_transient_statuses_then_succeed(env: Env) -> None:
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return json_response([]) if calls["n"] == 3 else httpx.Response(503)

    env.handler = handler
    client = make_client(env)
    await client.start()
    await client.request("jobs.list")
    assert calls["n"] == 3
    assert len(env.slept) == 2
    assert all(0.25 <= d <= 2.0 for d in env.slept)


async def test_retry_after_is_honoured_within_the_deadline(env: Env) -> None:
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(429, headers={"retry-after": "5"})
        return json_response([])

    env.handler = handler
    client = make_client(env)
    await client.start()
    await client.request("jobs.list", deadline_s=30)
    assert env.slept[0] >= 5


async def test_retry_after_longer_than_deadline_gives_up_immediately(env: Env) -> None:
    env.handler = lambda r: httpx.Response(429, headers={"retry-after": "120"})
    client = make_client(env)
    await client.start()
    with pytest.raises(ChannelsError) as exc:
        await client.request("jobs.list", deadline_s=10)
    assert exc.value.code is ErrorCode.RATE_LIMITED
    assert len(env.requests) == 1


async def test_exhausted_retries_surface_the_last_error(env: Env) -> None:
    env.handler = lambda r: httpx.Response(503)
    client = make_client(env)
    await client.start()
    with pytest.raises(ChannelsError) as exc:
        await client.request("jobs.list")
    assert exc.value.code is ErrorCode.UPSTREAM_UNAVAILABLE
    assert exc.value.retryable
    assert len(env.requests) == 3


async def test_transport_errors_are_retried_for_reads(env: Env) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    env.handler = handler
    client = make_client(env)
    await client.start()
    with pytest.raises(ChannelsError) as exc:
        await client.request("jobs.list")
    assert exc.value.code is ErrorCode.UPSTREAM_UNAVAILABLE
    assert len(env.requests) == 3


async def test_preview_post_is_never_retried(env: Env) -> None:
    env.handler = lambda r: httpx.Response(503)
    client = make_client(env, private_api_profile="community-2026-12")
    await client.start()
    with pytest.raises(ChannelsError):
        await client.request("rules.test", json_body={"Name": "x", "EQ": {}})
    assert len(env.requests) == 1


# -- breaker -------------------------------------------------------------------------------


async def test_breaker_opens_then_half_opens(env: Env) -> None:
    mode = {"fail": True}
    env.handler = lambda r: httpx.Response(503) if mode["fail"] else json_response([])
    client = make_client(env)
    await client.start()
    for _ in range(5):
        with pytest.raises(ChannelsError):
            await client.request("jobs.list")
    sent = len(env.requests)
    with pytest.raises(ChannelsError) as exc:
        await client.request("jobs.list")
    assert exc.value.details["circuit"] == "open"
    assert len(env.requests) == sent

    env.now += BREAKER_OPEN_SECONDS + 1
    mode["fail"] = False
    await client.request("jobs.list")  # half-open probe succeeds and closes the breaker
    await client.request("jobs.list")


async def test_health_probe_bypasses_an_open_breaker(env: Env) -> None:
    env.handler = lambda r: httpx.Response(503)
    client = make_client(env)
    await client.start()
    for _ in range(5):
        with pytest.raises(ChannelsError):
            await client.request("jobs.list")
    env.handler = lambda r: json_response([])
    await client.request("jobs.list", probe=True)


# -- response limits -------------------------------------------------------------------------


async def test_html_and_non_json_responses_are_protocol_errors(env: Env) -> None:
    env.handler = lambda r: httpx.Response(
        200, text="<html></html>", headers={"content-type": "text/html"}
    )
    client = make_client(env)
    await client.start()
    with pytest.raises(ChannelsError) as exc:
        await client.request("jobs.list")
    assert exc.value.code is ErrorCode.UPSTREAM_PROTOCOL_ERROR
    assert "dvr_url" in exc.value.message


async def test_malformed_json_is_a_protocol_error(env: Env) -> None:
    env.handler = lambda r: httpx.Response(
        200, content=b"{not json", headers={"content-type": "application/json"}
    )
    client = make_client(env)
    await client.start()
    with pytest.raises(ChannelsError) as exc:
        await client.request("jobs.list")
    assert exc.value.code is ErrorCode.UPSTREAM_PROTOCOL_ERROR


async def test_declared_oversize_is_rejected_without_reading(env: Env) -> None:
    env.handler = lambda r: httpx.Response(
        200,
        content=b"[]",
        headers={"content-type": "application/json", "content-length": str(10**9)},
    )
    client = make_client(env)
    await client.start()
    with pytest.raises(ChannelsError) as exc:
        await client.request("jobs.list")
    assert exc.value.code is ErrorCode.RESULT_TOO_LARGE


async def test_streamed_oversize_is_cut_off(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    import channels_dvr_mcp.api.client as module

    monkeypatch.setattr(module, "MAX_RESPONSE_BYTES", 1024)
    env.handler = lambda r: httpx.Response(
        200, content=b"[" + b"1," * 5000 + b"1]", headers={"content-type": "application/json"}
    )
    client = make_client(env)
    await client.start()
    with pytest.raises(ChannelsError) as exc:
        await client.request("jobs.list")
    assert exc.value.code is ErrorCode.RESULT_TOO_LARGE


async def test_404_maps_to_not_found(env: Env) -> None:
    env.handler = lambda r: httpx.Response(404)
    client = make_client(env)
    await client.start()
    with pytest.raises(ChannelsError) as exc:
        await client.request("jobs.get", path_params={"id": "x"})
    assert exc.value.code is ErrorCode.NOT_FOUND
    assert len(env.requests) == 1  # not retried


async def test_unstarted_client_refuses() -> None:
    env = Env()
    client = make_client(env)
    with pytest.raises(ChannelsError):
        await client.request("jobs.list")


def test_json_depth_and_element_limits() -> None:
    deep: object = 1
    for _ in range(40):
        deep = [deep]
    with pytest.raises(ChannelsError):
        check_json_limits(deep)
    with pytest.raises(ChannelsError):
        check_json_limits(list(range(200_000)))
    check_json_limits({"a": [1, 2, {"b": 3}]})
    with pytest.raises(ChannelsError):
        parse_json_bytes(b"[" * 100_000 + b"]" * 100_000)  # RecursionError path
    assert parse_json_bytes(json.dumps({"ok": 1}).encode()) == {"ok": 1}


async def test_write_outcome_classification(env: Env) -> None:
    import tempfile
    from pathlib import Path

    client = make_client(
        env,
        enable_writes=True,
        private_api_profile="community-2026-12",
        state_dir=Path(tempfile.mkdtemp()),
    )
    await client.start()
    grant = WriteGrant("create_pass", "p")

    env.handler = lambda r: httpx.Response(200)
    assert (await client.request("rules.new", json_body={}, grant=grant)).data is None

    env.handler = lambda r: httpx.Response(302)
    with pytest.raises(OutcomeUnknownError):
        await client.request("rules.new", json_body={}, grant=grant)

    env.handler = lambda r: httpx.Response(500)
    with pytest.raises(OutcomeUnknownError):
        await client.request("rules.new", json_body={}, grant=grant)

    env.handler = lambda r: httpx.Response(422)
    with pytest.raises(ChannelsError) as exc:
        await client.request("rules.new", json_body={}, grant=grant)
    assert not isinstance(exc.value, OutcomeUnknownError)

    def timeout(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    env.handler = timeout
    with pytest.raises(OutcomeUnknownError):
        await client.request("rules.new", json_body={}, grant=grant)

    sent = len(env.requests)
    assert sent == 5  # every write attempt was sent exactly once


async def test_concurrent_writes_are_serialized(env: Env) -> None:
    import asyncio
    import tempfile
    from pathlib import Path

    active = {"now": 0, "max": 0}

    class Slow(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            active["now"] += 1
            active["max"] = max(active["max"], active["now"])
            await asyncio.sleep(0.01)
            active["now"] -= 1
            return httpx.Response(200)

    s = make_settings(
        dvr_url="http://dvr.lan:8089",
        enable_writes=True,
        private_api_profile="community-2026-12",
        state_dir=Path(tempfile.mkdtemp()),
    )
    client = DvrClient(s, transport=Slow(), resolver=env.resolver)
    await client.start()
    grant = WriteGrant("create_pass", "p")
    await asyncio.gather(
        *(client.request("rules.new", json_body={}, grant=grant) for _ in range(5))
    )
    assert active["max"] == 1
