"""Streamable HTTP transport end to end over ASGI (no sockets)."""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from fastmcp.server.auth.providers.jwt import RSAKeyPair
from joserfc import jwt as jose_jwt
from joserfc.jwk import RSAKey

from channels_dvr_mcp.app import App
from channels_dvr_mcp.auth import StrictJWTVerifier, build_auth_provider
from channels_dvr_mcp.fake_dvr import FakeDvr
from channels_dvr_mcp.server import MAX_REQUEST_BODY, build_http_app, create_server

from ..conftest import make_settings

ISSUER = "https://idp.example"
AUDIENCE = "channels-dvr-mcp"
URL = "https://mcp.example/mcp"
HEADERS = {
    "accept": "application/json, text/event-stream",
    "content-type": "application/json",
    "host": "mcp.example",
}
INIT = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "test", "version": "0"},
    },
}


@pytest.fixture(scope="module")
def keys() -> RSAKeyPair:
    return RSAKeyPair.generate()


def token(keys: RSAKeyPair, sub: str = "alice", scope: str = "channels:read", **extra: Any) -> str:
    now = int(time.time())
    payload = {
        "iss": ISSUER,
        "aud": AUDIENCE,
        "sub": sub,
        "iat": now,
        "exp": now + 600,
        "scope": scope,
        **extra,
    }
    key = RSAKey.import_key(keys.private_key.get_secret_value())
    return jose_jwt.encode({"alg": "RS256"}, payload, key)


@contextlib.asynccontextmanager
async def lifespan_task(asgi: Any) -> AsyncIterator[None]:
    """Enter/exit the ASGI lifespan in ONE task (anyio cancel scopes require that)."""
    started, stop = asyncio.Event(), asyncio.Event()

    async def runner() -> None:
        async with asgi.lifespan(asgi):
            started.set()
            await stop.wait()

    task = asyncio.create_task(runner())
    waiter = asyncio.create_task(started.wait())
    await asyncio.wait({task, waiter}, return_when=asyncio.FIRST_COMPLETED)
    if task.done():
        await task  # surfaces startup errors
    try:
        yield
    finally:
        stop.set()
        await task


@pytest.fixture
async def http(fake: FakeDvr, keys: RSAKeyPair) -> AsyncIterator[httpx.AsyncClient]:
    settings = make_settings(
        transport="http",
        oidc_issuer=ISSUER,
        oidc_audience=AUDIENCE,
        public_url=URL,
    )
    app = App(settings, transport=httpx.ASGITransport(app=fake.app), os_user="tester")
    verifier = StrictJWTVerifier(
        issuer=ISSUER,
        audience=AUDIENCE,
        algorithms=["RS256", "ES256"],
        base_url="https://mcp.example",
        public_key=keys.public_key,
    )
    auth = build_auth_provider(settings, verifier=verifier)
    mcp = create_server(app, manage_lifecycle=True, auth=auth)
    asgi = build_http_app(mcp, app)
    async with lifespan_task(asgi):
        yield httpx.AsyncClient(
            transport=httpx.ASGITransport(app=asgi), base_url="https://mcp.example"
        )


def rpc_result(response: httpx.Response) -> dict[str, Any]:
    """Parse a JSON or SSE JSON-RPC response."""
    text = response.text
    if response.headers.get("content-type", "").startswith("text/event-stream"):
        lines = [ln[5:].strip() for ln in text.splitlines() if ln.startswith("data:")]
        text = lines[-1]
    return json.loads(text)  # type: ignore[no-any-return]


async def call(
    http: httpx.AsyncClient,
    tok: str | None,
    method: str,
    params: dict[str, Any] | None = None,
    **kw: Any,
) -> httpx.Response:
    headers = dict(HEADERS)
    if tok:
        headers["authorization"] = f"Bearer {tok}"
    headers.update(kw.pop("headers", {}))
    body = {"jsonrpc": "2.0", "id": 2, "method": method, "params": params or {}}
    return await http.post("/mcp", json=body, headers=headers, **kw)


async def test_unauthenticated_request_gets_a_bearer_challenge(http: httpx.AsyncClient) -> None:
    response = await http.post("/mcp", json=INIT, headers=HEADERS)
    assert response.status_code == 401
    challenge = response.headers["www-authenticate"]
    assert challenge.lower().startswith("bearer")
    assert "resource_metadata" in challenge


async def test_protected_resource_metadata_is_published(http: httpx.AsyncClient) -> None:
    response = await http.get("/.well-known/oauth-protected-resource/mcp")
    assert response.status_code == 200
    doc = response.json()
    assert doc["resource"] == URL
    assert doc["authorization_servers"] == [ISSUER + "/"] or doc["authorization_servers"] == [
        ISSUER
    ]


@pytest.mark.parametrize("bad", ["garbage", "Bearer", "Basic abc"])
async def test_bad_credentials_are_401(http: httpx.AsyncClient, bad: str) -> None:
    response = await http.post("/mcp", json=INIT, headers={**HEADERS, "authorization": bad})
    assert response.status_code == 401


async def test_valid_token_can_list_and_call_tools(
    http: httpx.AsyncClient, keys: RSAKeyPair
) -> None:
    tok = token(keys)
    init = await call(http, tok, "initialize", INIT["params"])  # type: ignore[arg-type]
    assert init.status_code == 200, init.text
    assert rpc_result(init)["result"]["serverInfo"]["name"] == "channels-dvr-mcp"

    listed = rpc_result(await call(http, tok, "tools/list"))
    names = {t["name"] for t in listed["result"]["tools"]}
    assert "channels_list_shows" in names
    assert "channels_execute_change" not in names

    called = rpc_result(
        await call(http, tok, "tools/call", {"name": "channels_list_shows", "arguments": {}})
    )
    payload = called["result"]["structuredContent"]
    assert len(payload["data"]["items"]) == 3


async def test_server_is_stateless_no_session_ids(
    http: httpx.AsyncClient, keys: RSAKeyPair
) -> None:
    response = await call(http, token(keys), "initialize", INIT["params"])  # type: ignore[arg-type]
    assert "mcp-session-id" not in {k.lower() for k in response.headers}


async def test_cursors_are_bound_to_the_token_subject(
    http: httpx.AsyncClient, keys: RSAKeyPair
) -> None:
    def args(cursor: str | None = None) -> dict[str, Any]:
        arguments: dict[str, Any] = {"limit": 1}
        if cursor:
            arguments["cursor"] = cursor
        return {"name": "channels_list_shows", "arguments": arguments}

    alice, mallory = token(keys, "alice"), token(keys, "mallory")
    first = rpc_result(await call(http, alice, "tools/call", args()))
    cursor = first["result"]["structuredContent"]["data"]["next_cursor"]
    assert cursor
    ok = rpc_result(await call(http, alice, "tools/call", args(cursor)))
    assert "error" not in ok["result"]["structuredContent"]
    stolen = rpc_result(await call(http, mallory, "tools/call", args(cursor)))
    assert stolen["result"]["structuredContent"]["error"]["code"] == "INVALID_ARGUMENT"


async def test_write_scope_cannot_exceed_admin_policy(
    http: httpx.AsyncClient, keys: RSAKeyPair
) -> None:
    tok = token(keys, scope="channels:read channels:write channels:destructive")
    result = rpc_result(
        await call(
            http,
            tok,
            "tools/call",
            {
                "name": "channels_prepare_change",
                "arguments": {"change": {"action": "create_pass", "name": "n", "series_id": "S"}},
            },
        )
    )
    # Read-only deployment without state: prepare cannot even persist a plan.
    err = result["result"]["structuredContent"]["error"]
    assert err["code"] == "UNSUPPORTED_CAPABILITY"


@pytest.mark.parametrize("host", ["evil.example", "mcp.example.evil.com", "10.0.0.5"])
async def test_host_header_attacks_are_rejected(
    http: httpx.AsyncClient, keys: RSAKeyPair, host: str
) -> None:
    response = await call(http, token(keys), "tools/list", headers={"host": host})
    assert response.status_code in (400, 403, 421), response.status_code


async def test_foreign_origin_is_rejected_and_allowed_origin_passes(
    http: httpx.AsyncClient, keys: RSAKeyPair
) -> None:
    tok = token(keys)
    bad = await call(http, tok, "tools/list", headers={"origin": "https://evil.example"})
    assert bad.status_code == 403
    for origin in ("null", "http://mcp.example", "https://mcp.example.evil.example"):
        resp = await call(http, tok, "tools/list", headers={"origin": origin})
        assert resp.status_code == 403, origin
    good = await call(http, tok, "tools/list", headers={"origin": "https://mcp.example"})
    assert good.status_code == 200


async def test_oversized_request_body_is_rejected(
    http: httpx.AsyncClient, keys: RSAKeyPair
) -> None:
    headers = {**HEADERS, "authorization": f"Bearer {token(keys)}"}
    response = await http.post("/mcp", content=b"x" * (MAX_REQUEST_BODY + 1024), headers=headers)
    assert response.status_code == 413


async def test_health_endpoints_are_unauthenticated_and_leak_nothing(
    http: httpx.AsyncClient,
) -> None:
    live = await http.get("/healthz", headers={"host": "mcp.example"})
    assert live.status_code == 200
    assert live.json() == {"status": "ok"}
    ready = await http.get("/readyz", headers={"host": "mcp.example"})
    assert ready.status_code == 200
    body = ready.text
    for secret in ("192.168.1.50", "8089", "tester", "state"):
        assert secret not in body


async def test_readyz_reports_unready_when_dvr_down(fake: FakeDvr, http: httpx.AsyncClient) -> None:
    fake.status_on["jobs"] = 500
    ready = await http.get("/readyz", headers={"host": "mcp.example"})
    assert ready.status_code == 503
    assert "192.168.1.50" not in ready.text


async def test_get_and_other_methods_on_mcp_are_not_a_session_surface(
    http: httpx.AsyncClient, keys: RSAKeyPair
) -> None:
    headers = {
        "authorization": f"Bearer {token(keys)}",
        "host": "mcp.example",
        "accept": "text/event-stream",
    }
    for method in ("GET", "DELETE"):
        response = await http.request(method, "/mcp", headers=headers)
        assert response.status_code in (400, 404, 405, 406), (method, response.status_code)


async def test_loopback_host_is_allowed_for_local_probes_but_still_needs_a_token(
    http: httpx.AsyncClient,
) -> None:
    """FastMCP always allows loopback Host values (needed for the container health probe).

    DNS rebinding presents the attacker's hostname, not a loopback one, and /mcp still
    requires a valid bearer token.
    """
    response = await http.post("/mcp", json=INIT, headers={**HEADERS, "host": "127.0.0.1:8101"})
    assert response.status_code == 401
