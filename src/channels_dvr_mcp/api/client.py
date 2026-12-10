"""Fixed-target, policy-enforcing HTTP client for the DVR (DESIGN.md sections 7.1 and 8).

Properties enforced here, independent of any caller:

* only routes in ``ROUTES`` can be sent; callers cannot supply a method or free-form path
* IDs are percent-encoded as a single path segment
* redirects are never followed, environment proxies are ignored, TLS verification is on
* every resolved DVR address must be allowlisted; connections are pinned to a validated IP
* bounded concurrency, bounded response size/depth/elements, JSON content-type required
* only side-effect-free GETs are retried; a write is sent at most once
* a circuit breaker opens after repeated failures of ordinary reads
* ``PREVIEW`` routes need a verified capability and ``WRITE`` routes need a ``WriteGrant``
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote

import httpx

from ..config import Settings
from ..errors import ChannelsError, ConfigError, ErrorCode, OutcomeUnknownError
from ..logging import LOGGER_NAME, log_event
from ..netpolicy import (
    DvrTarget,
    IPAddress,
    Resolver,
    parse_dvr_url,
    parse_networks,
    resolve_and_validate,
    system_resolver,
)
from .routes import ROUTES, Kind, Route

_log = logging.getLogger(LOGGER_NAME)

MAX_RESPONSE_BYTES = 16 * 1024 * 1024
MAX_JSON_DEPTH = 32
MAX_JSON_ELEMENTS = 100_000
MAX_CONCURRENT_READS = 4
RERESOLVE_SECONDS = 60.0
BREAKER_THRESHOLD = 5
BREAKER_OPEN_SECONDS = 30.0
RETRY_STATUSES = frozenset({429, 502, 503, 504})
TIMEOUTS = httpx.Timeout(connect=3.0, read=15.0, write=10.0, pool=3.0)
# A pass update can reschedule jobs before Channels writes the HTTP reply. The NFL padding
# change applied and still exceeded the 15s read timeout, so writes wait longer. Reads stay
# at 15s. 60s fits inside the 90s execute-tool deadline with room for the confirming re-read.
WRITE_TIMEOUTS = httpx.Timeout(connect=3.0, read=60.0, write=10.0, pool=3.0)
WRITE_DEADLINE_SECONDS = 60.0


@dataclass(frozen=True)
class UpstreamResponse:
    data: Any
    size_bytes: int


class WriteGrant:
    """Capability object proving a mutation passed every gate in the operations service."""

    __slots__ = ("action", "plan_id")

    def __init__(self, action: str, plan_id: str) -> None:
        self.action = action
        self.plan_id = plan_id


def check_json_limits(
    value: Any, *, max_depth: int = MAX_JSON_DEPTH, max_elements: int = MAX_JSON_ELEMENTS
) -> None:
    """Iteratively bound nesting depth and total element count of parsed JSON."""
    stack: list[tuple[Any, int]] = [(value, 1)]
    count = 0
    while stack:
        node, depth = stack.pop()
        if depth > max_depth:
            raise ChannelsError(
                ErrorCode.RESULT_TOO_LARGE, "DVR response nesting exceeds the safety limit."
            )
        if isinstance(node, dict):
            count += len(node)
            children: list[Any] = list(node.values())
        elif isinstance(node, list):
            count += len(node)
            children = node
        else:
            continue
        if count > max_elements:
            raise ChannelsError(
                ErrorCode.RESULT_TOO_LARGE,
                "DVR response has too many elements; use a narrower query.",
            )
        stack.extend((child, depth + 1) for child in children if isinstance(child, dict | list))


def parse_json_bytes(body: bytes) -> Any:
    try:
        data = json.loads(body)
    except (ValueError, RecursionError) as exc:
        raise ChannelsError(
            ErrorCode.UPSTREAM_PROTOCOL_ERROR, "DVR returned malformed JSON."
        ) from exc
    check_json_limits(data)
    return data


@dataclass
class _Breaker:
    failures: int = 0
    opened_at: float | None = None
    probe_in_flight: bool = False

    def is_open(self, now: float) -> bool:
        return self.opened_at is not None and now - self.opened_at < BREAKER_OPEN_SECONDS

    def half_open(self, now: float) -> bool:
        return self.opened_at is not None and now - self.opened_at >= BREAKER_OPEN_SECONDS


@dataclass
class ClientStats:
    last_success_monotonic: float | None = None
    last_success_epoch: float | None = None
    requests: int = 0
    failures: int = 0


@dataclass
class DvrClient:
    settings: Settings
    transport: httpx.AsyncBaseTransport | None = None
    resolver: Resolver = system_resolver
    clock: Callable[[], float] = time.monotonic
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep
    rng: random.Random = field(default_factory=random.Random)
    preview_enabled: Callable[[], bool] = lambda: False

    def __post_init__(self) -> None:
        self.target: DvrTarget = parse_dvr_url(self.settings.dvr_url)
        self._networks = parse_networks(self.settings.allowed_dvr_ips)
        self._ips: list[IPAddress] = []
        self._http: httpx.AsyncClient | None = None
        self._last_resolve = 0.0
        self._poisoned = False
        self._read_sem = asyncio.Semaphore(MAX_CONCURRENT_READS)
        self._write_lock = asyncio.Lock()
        self._breaker = _Breaker()
        self.stats = ClientStats()

    # -- lifecycle ----------------------------------------------------------------------

    async def start(self) -> None:
        self._ips = await resolve_and_validate(self.target, self._networks, self.resolver)
        self._last_resolve = self.clock()
        self._http = httpx.AsyncClient(
            transport=self.transport,
            timeout=TIMEOUTS,
            follow_redirects=False,
            trust_env=False,
            verify=True,
            limits=httpx.Limits(max_connections=8, max_keepalive_connections=4),
            headers={"Accept": "application/json", "User-Agent": "channels-dvr-mcp"},
        )

    async def close(self) -> None:
        if self._http is not None:
            await self._http.aclose()
            self._http = None

    # -- address policy -----------------------------------------------------------------

    async def _ensure_address(self) -> IPAddress:
        if self._poisoned:
            raise ChannelsError(
                ErrorCode.UPSTREAM_UNAVAILABLE,
                "Channels' address is outside allowed_dvr_ips, so requests are stopped. "
                "Fix allowed_dvr_ips and restart. Nothing was changed.",
                retryable=False,
            )
        if self.clock() - self._last_resolve >= RERESOLVE_SECONDS:
            try:
                self._ips = await resolve_and_validate(self.target, self._networks, self.resolver)
                self._last_resolve = self.clock()
            except ConfigError as exc:
                detail = str(exc)
                # Only allowlist / rebinding / bad address shapes are permanent poisons.
                permanent = any(
                    needle in detail
                    for needle in (
                        "outside allowed_dvr_ips",
                        "not permitted",
                        "unparsable address",
                        "forbidden",
                    )
                )
                if permanent:
                    self._poisoned = True
                    raise ChannelsError(
                        ErrorCode.UPSTREAM_UNAVAILABLE,
                        "Channels' address is no longer in allowed_dvr_ips, so this server stopped "
                        "talking to it. Update allowed_dvr_ips to the DVR's current address and "
                        "restart. Nothing was changed.",
                        retryable=False,
                    ) from None
                log_event(_log, "dvr_reresolve_transient_failure", error_type="ConfigError")
                if not self._ips:
                    raise ChannelsError(
                        ErrorCode.UPSTREAM_UNAVAILABLE,
                        "The Channels address in the config did not resolve. Check dvr_url, then try again.",
                        retryable=True,
                    ) from None
            except Exception as exc:
                # Unexpected resolver failures: keep last validated address when possible.
                log_event(
                    _log,
                    "dvr_reresolve_transient_failure",
                    error_type=type(exc).__name__,
                )
                if not self._ips:
                    raise ChannelsError(
                        ErrorCode.UPSTREAM_UNAVAILABLE,
                        "The Channels address in the config did not resolve. Check dvr_url, then try again.",
                        retryable=True,
                    ) from None
        return self._ips[0]

    # -- request construction -----------------------------------------------------------

    def _build_url(
        self,
        route: Route,
        ip: IPAddress,
        path_params: Mapping[str, str] | None,
        query: Mapping[str, Any] | None,
    ) -> tuple[str, dict[str, str]]:
        path = route.template
        params = dict(path_params or {})
        for name, value in params.items():
            if "{" + name + "}" not in route.template:
                raise ValueError("unexpected path parameter")
            path = path.replace("{" + name + "}", quote(str(value), safe=""))
        if "{" in path:
            raise ValueError("missing path parameter")
        qs: dict[str, str] = {}
        for key, value in (query or {}).items():
            if key not in route.allowed_query:
                raise ValueError("query parameter not allowed for route")
            qs[key] = ("true" if value else "false") if isinstance(value, bool) else str(value)
        host = f"[{ip}]" if ip.version == 6 else str(ip)
        url = f"{self.target.scheme}://{host}:{self.target.port}{path}"
        return url, qs

    # -- public entry point -------------------------------------------------------------

    async def request(
        self,
        route_key: str,
        *,
        path_params: Mapping[str, str] | None = None,
        query: Mapping[str, Any] | None = None,
        json_body: Any = None,
        deadline_s: float = 30.0,
        grant: WriteGrant | None = None,
        probe: bool = False,
    ) -> UpstreamResponse:
        route = ROUTES.get(route_key)
        if route is None:
            raise ChannelsError(ErrorCode.INTERNAL_ERROR, "Unknown outbound route.")
        self._enforce_policy(route, grant)
        if self._http is None:
            raise ChannelsError(ErrorCode.INTERNAL_ERROR, "DVR client is not started.")
        try:
            url, qs = self._build_url(route, await self._ensure_address(), path_params, query)
        except ValueError as exc:
            raise ChannelsError(ErrorCode.INVALID_ARGUMENT, "Invalid request parameters.") from exc

        if route.kind is Kind.WRITE:
            return await self._send_write(route, url, qs, json_body, deadline_s)
        return await self._send_read(route, url, qs, json_body, deadline_s, probe)

    def _enforce_policy(self, route: Route, grant: WriteGrant | None) -> None:
        if route.requires_profile and self.settings.private_api_profile is None:
            raise ChannelsError(
                ErrorCode.UNSUPPORTED_CAPABILITY,
                "This feature needs private_api_profile to be configured.",
                details={"capability": route.key},
            )
        if route.kind is Kind.PREVIEW and not self.preview_enabled():
            raise ChannelsError(
                ErrorCode.UNSUPPORTED_CAPABILITY,
                "Server-side preview is not verified for this DVR.",
                details={"capability": "preview"},
            )
        if route.kind is Kind.WRITE:
            if not self.settings.enable_writes:
                raise ChannelsError(ErrorCode.WRITE_DISABLED, "Writes are disabled.")
            if grant is None:
                raise ChannelsError(
                    ErrorCode.FORBIDDEN, "A write grant is required for this route."
                )

    # -- reads --------------------------------------------------------------------------

    async def _send_read(
        self,
        route: Route,
        url: str,
        qs: dict[str, str],
        json_body: Any,
        deadline_s: float,
        probe: bool,
    ) -> UpstreamResponse:
        now = self.clock()
        if self._breaker.is_open(now) and not probe:
            raise ChannelsError(
                ErrorCode.UPSTREAM_UNAVAILABLE,
                "DVR is temporarily unavailable (circuit open); try again shortly.",
                details={"circuit": "open"},
            )
        is_probe = self._breaker.half_open(now) or (probe and self._breaker.is_open(now))
        if is_probe:
            if self._breaker.probe_in_flight:
                raise ChannelsError(
                    ErrorCode.UPSTREAM_UNAVAILABLE,
                    "DVR is temporarily unavailable (probe in flight).",
                    details={"circuit": "half_open"},
                )
            self._breaker.probe_in_flight = True
        deadline = self.clock() + deadline_s
        try:
            async with self._read_sem:
                response = await self._with_retries(route, url, qs, json_body, deadline)
        except ChannelsError as exc:
            if exc.code in (ErrorCode.UPSTREAM_UNAVAILABLE, ErrorCode.UPSTREAM_PROTOCOL_ERROR):
                self._record_failure()
            raise
        else:
            self._record_success()
            return response
        finally:
            if is_probe:
                self._breaker.probe_in_flight = False

    def _record_failure(self) -> None:
        self.stats.failures += 1
        self._breaker.failures += 1
        if self._breaker.failures >= BREAKER_THRESHOLD:
            self._breaker.opened_at = self.clock()

    def _record_success(self) -> None:
        self._breaker.failures = 0
        self._breaker.opened_at = None
        self.stats.last_success_monotonic = self.clock()
        self.stats.last_success_epoch = time.time()

    async def _with_retries(
        self, route: Route, url: str, qs: dict[str, str], json_body: Any, deadline: float
    ) -> UpstreamResponse:
        attempts = 3 if route.retry_safe else 1
        last_error: ChannelsError | None = None
        for attempt in range(attempts):
            remaining = deadline - self.clock()
            if remaining <= 0:
                break
            retry_after: float | None = None
            try:
                async with asyncio.timeout(remaining):
                    return await self._attempt(route, url, qs, json_body)
            except _RetryableStatusError as exc:
                last_error = exc.error
                retry_after = exc.retry_after
            except (httpx.TransportError, TimeoutError) as exc:
                last_error = ChannelsError(
                    ErrorCode.UPSTREAM_UNAVAILABLE,
                    "Channels didn't answer in time. Check that the DVR is on and this computer "
                    "can open its web page, then try again.",
                )
                if isinstance(exc, httpx.ConnectError | httpx.ConnectTimeout):
                    self._last_resolve = 0.0
                log_event(
                    _log, "upstream_transport_error", endpoint=route.key, reason=type(exc).__name__
                )
            if attempt == attempts - 1:
                break
            delay = self.rng.uniform(0.25, min(2.0, 0.25 * 2 ** (attempt + 1)))
            if retry_after is not None:
                if retry_after > deadline - self.clock():
                    break
                delay = max(delay, retry_after)
            if delay >= deadline - self.clock():
                break
            await self.sleep(delay)
        if last_error is None:
            last_error = ChannelsError(
                ErrorCode.UPSTREAM_UNAVAILABLE, "DVR request exceeded its deadline."
            )
        raise last_error

    async def _attempt(
        self, route: Route, url: str, qs: dict[str, str], json_body: Any
    ) -> UpstreamResponse:
        assert self._http is not None
        headers = {"Host": self.target.host_header}
        extensions: dict[str, Any] = {}
        if self.target.scheme == "https" and not _is_ip_literal(self.target.host):
            extensions["sni_hostname"] = self.target.host
        self.stats.requests += 1
        timeout = WRITE_TIMEOUTS if route.kind is Kind.WRITE else TIMEOUTS
        async with self._http.stream(
            route.method,
            url,
            params=qs or None,
            json=json_body if route.has_body else None,
            headers=headers,
            extensions=extensions,
            timeout=timeout,
        ) as response:
            return await self._handle_response(route, response)

    async def _handle_response(self, route: Route, response: httpx.Response) -> UpstreamResponse:
        status = response.status_code
        if status in RETRY_STATUSES:
            retry_after = _parse_retry_after(response.headers.get("retry-after"))
            code = ErrorCode.RATE_LIMITED if status == 429 else ErrorCode.UPSTREAM_UNAVAILABLE
            raise _RetryableStatusError(
                ChannelsError(code, f"DVR returned HTTP {status}."), retry_after
            )
        if status == 404:
            raise ChannelsError(
                ErrorCode.NOT_FOUND,
                "Channels has no record with that id. Refresh the list and use a current id.",
            )
        if 300 <= status < 400:
            raise ChannelsError(
                ErrorCode.UPSTREAM_PROTOCOL_ERROR,
                "Channels tried to redirect the request. Check that dvr_url points at the DVR itself.",
            )
        if status >= 500:
            raise ChannelsError(
                ErrorCode.UPSTREAM_UNAVAILABLE,
                f"Channels returned an error (HTTP {status}). Try again in a moment.",
            )
        if status >= 400:
            raise ChannelsError(
                ErrorCode.UPSTREAM_PROTOCOL_ERROR,
                f"Channels rejected the request (HTTP {status}). Nothing was changed.",
                details={"upstream_status": status},
            )
        ctype = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        is_json = ctype == "application/json" or ctype.endswith("+json")
        if not is_json and route.kind is not Kind.WRITE:
            raise ChannelsError(
                ErrorCode.UPSTREAM_PROTOCOL_ERROR,
                "Channels didn't return JSON. Check that dvr_url is the DVR's address and port.",
            )
        declared = response.headers.get("content-length")
        if declared and declared.isdigit() and int(declared) > MAX_RESPONSE_BYTES:
            raise _too_large()
        chunks: list[bytes] = []
        total = 0
        async for chunk in response.aiter_bytes():
            total += len(chunk)
            if total > MAX_RESPONSE_BYTES:
                raise _too_large()
            chunks.append(chunk)
        body = b"".join(chunks)
        if route.kind is Kind.WRITE:
            # Success of a write is proven by re-reading state, never by the reply body.
            try:
                return UpstreamResponse(
                    data=parse_json_bytes(body) if is_json else None, size_bytes=total
                )
            except ChannelsError:
                return UpstreamResponse(data=None, size_bytes=total)
        return UpstreamResponse(data=parse_json_bytes(body), size_bytes=total)

    # -- writes -------------------------------------------------------------------------

    async def _send_write(
        self, route: Route, url: str, qs: dict[str, str], json_body: Any, deadline_s: float
    ) -> UpstreamResponse:
        """Send exactly once. Anything ambiguous after dispatch is an unknown outcome."""
        async with self._write_lock:
            dispatched = False
            try:
                async with asyncio.timeout(deadline_s):
                    dispatched = True
                    return await self._attempt(route, url, qs, json_body)
            except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout):
                # Nothing was transmitted: a definite failure, safe to report as such.
                # Force a DNS refresh on the next call (DESIGN §8) in case the DVR IP moved
                # within the allowlist.
                self._last_resolve = 0.0
                raise ChannelsError(
                    ErrorCode.UPSTREAM_UNAVAILABLE,
                    "Channels didn't accept a connection, so the change was not sent. Check that "
                    "the DVR is on, then prepare it again. Nothing is stuck.",
                ) from None
            except ChannelsError as exc:
                # A definite 4xx/404 means the DVR rejected the request. Anything else
                # (5xx, redirect, unreadable reply) may still have been applied.
                if exc.code is ErrorCode.NOT_FOUND or exc.details.get("upstream_status"):
                    raise
                raise OutcomeUnknownError(
                    "The change was sent once, and Channels' reply could not be read. Call "
                    "channels_get_operation. Do not send it again."
                ) from None
            except _RetryableStatusError:
                raise OutcomeUnknownError(
                    "The change was sent once, and Channels returned a temporary error. Call "
                    "channels_get_operation. Do not send it again."
                ) from None
            except (httpx.HTTPError, TimeoutError, asyncio.CancelledError) as exc:
                if dispatched:
                    if isinstance(exc, asyncio.CancelledError):
                        raise
                    raise OutcomeUnknownError(
                        "The change was sent once, and Channels did not answer in time. Call "
                        "channels_get_operation. Do not send it again."
                    ) from None
                raise


class _RetryableStatusError(Exception):
    def __init__(self, error: ChannelsError, retry_after: float | None) -> None:
        super().__init__(error.message)
        self.error = error
        self.retry_after = retry_after


def _too_large() -> ChannelsError:
    return ChannelsError(
        ErrorCode.RESULT_TOO_LARGE,
        "Channels sent more data than this server will read. Narrow the search or the time window.",
    )


def _parse_retry_after(value: str | None) -> float | None:
    if value is None:
        return None
    try:
        seconds = float(value.strip())
    except ValueError:
        return None
    return seconds if 0 <= seconds <= 3600 else None


def _is_ip_literal(host: str) -> bool:
    import ipaddress

    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True
