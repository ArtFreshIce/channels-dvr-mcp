"""JWT verification: every way a token can be wrong must be rejected (fail closed)."""

from __future__ import annotations

import base64
import json
import time
from typing import Any

import pytest
from fastmcp.server.auth.providers.jwt import RSAKeyPair
from joserfc import jwt as jose_jwt
from joserfc.jwk import RSAKey

from channels_dvr_mcp.auth import (
    MAX_TOKEN_LIFETIME_SECONDS,
    StrictJWTVerifier,
    build_auth_provider,
    discover_jwks_uri,
)
from channels_dvr_mcp.errors import ConfigError

from ..conftest import make_settings

ISSUER = "https://idp.example"
AUDIENCE = "channels-dvr-mcp"
BASE = "https://mcp.example"


@pytest.fixture(scope="module")
def keys() -> RSAKeyPair:
    return RSAKeyPair.generate()


@pytest.fixture(scope="module")
def other_keys() -> RSAKeyPair:
    return RSAKeyPair.generate()


def verifier(keys: RSAKeyPair, algorithms: tuple[str, ...] = ("RS256",)) -> StrictJWTVerifier:
    return StrictJWTVerifier(
        issuer=ISSUER,
        audience=AUDIENCE,
        algorithms=list(algorithms),
        base_url=BASE,
        public_key=keys.public_key,
    )


def claims(**overrides: Any) -> dict[str, Any]:
    now = int(time.time())
    base: dict[str, Any] = {
        "iss": ISSUER,
        "aud": AUDIENCE,
        "sub": "alice",
        "iat": now,
        "exp": now + 600,
        "scope": "channels:read",
    }
    base.update(overrides)
    return {k: v for k, v in base.items() if v is not None}


def sign(keys: RSAKeyPair, payload: dict[str, Any], header: dict[str, Any] | None = None) -> str:
    key = RSAKey.import_key(keys.private_key.get_secret_value())
    return jose_jwt.encode({"alg": "RS256", **(header or {})}, payload, key)


def b64(data: dict[str, Any] | bytes) -> str:
    raw = data if isinstance(data, bytes) else json.dumps(data).encode()
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


async def test_valid_token_is_accepted(keys: RSAKeyPair) -> None:
    access = await verifier(keys).verify_token(sign(keys, claims()))
    assert access is not None
    assert access.claims["sub"] == "alice"
    assert "channels:read" in access.scopes


@pytest.mark.parametrize(
    ("name", "overrides"),
    [
        ("wrong issuer", {"iss": "https://evil.example"}),
        ("missing issuer", {"iss": None}),
        ("wrong audience", {"aud": "someone-else"}),
        ("missing audience", {"aud": None}),
        ("expired", {"exp": int(time.time()) - 5}),
        ("missing exp", {"exp": None}),
        ("string exp", {"exp": "9999999999"}),
        ("bool exp", {"exp": True}),
        ("lifetime too long", {"exp": int(time.time()) + MAX_TOKEN_LIFETIME_SECONDS + 600}),
        ("missing sub", {"sub": None}),
        ("empty sub", {"sub": ""}),
        ("non-string sub", {"sub": 5}),
        ("overlong sub", {"sub": "x" * 300}),
        ("nbf in future", {"nbf": int(time.time()) + 3600}),
        ("iat in future", {"iat": int(time.time()) + 3600}),
        ("missing read scope", {"scope": "channels:write"}),
        ("no scope", {"scope": None}),
    ],
)
async def test_bad_claims_are_rejected(
    keys: RSAKeyPair, name: str, overrides: dict[str, Any]
) -> None:
    assert await verifier(keys).verify_token(sign(keys, claims(**overrides))) is None, name


async def test_token_signed_by_another_key_is_rejected(
    keys: RSAKeyPair, other_keys: RSAKeyPair
) -> None:
    assert await verifier(keys).verify_token(sign(other_keys, claims())) is None


async def test_alg_none_is_rejected(keys: RSAKeyPair) -> None:
    token = f"{b64({'alg': 'none', 'typ': 'JWT'})}.{b64(claims())}."
    assert await verifier(keys).verify_token(token) is None
    assert await verifier(keys).verify_token(token + "sig") is None


async def test_hs256_key_confusion_is_rejected(keys: RSAKeyPair) -> None:
    """Classic attack: sign with HMAC using the RSA *public* key as the secret."""
    import hashlib
    import hmac

    head = b64({"alg": "HS256", "typ": "JWT"})
    body = b64(claims())
    sig = hmac.new(keys.public_key.encode(), f"{head}.{body}".encode(), hashlib.sha256).digest()
    token = f"{head}.{body}.{b64(sig)}"
    assert await verifier(keys).verify_token(token) is None
    # Even if the administrator (wrongly) allowed only HS256 it could not be configured:
    with pytest.raises(ConfigError):
        make_settings(oidc_algorithms=["HS256"])


async def test_algorithm_not_in_allowlist_is_rejected(keys: RSAKeyPair) -> None:
    assert await verifier(keys, ("ES256",)).verify_token(sign(keys, claims())) is None


@pytest.mark.parametrize("header", ["jku", "jwk", "x5u", "x5c"])
async def test_token_controlled_key_material_is_never_honored(
    keys: RSAKeyPair, header: str
) -> None:
    values: dict[str, Any] = {
        "jku": "https://evil.example/keys",
        "x5u": "https://evil.example/cert",
        "x5c": ["abc"],
        "jwk": RSAKey.import_key(keys.public_key).as_dict(),
    }
    token = sign(keys, claims(), {header: values[header]})
    assert await verifier(keys).verify_token(token) is None


@pytest.mark.parametrize("junk", ["", "a", "a.b", "a.b.c", "....", "not a token", "x" * 9000])
async def test_garbage_tokens_are_rejected(keys: RSAKeyPair, junk: str) -> None:
    assert await verifier(keys).verify_token(junk) is None


async def test_header_that_is_not_an_object_is_rejected(keys: RSAKeyPair) -> None:
    token = f"{b64(b'[1,2,3]')}.{b64(claims())}.sig"
    assert await verifier(keys).verify_token(token) is None


def test_verifier_requires_an_algorithm(keys: RSAKeyPair) -> None:
    with pytest.raises(ConfigError):
        verifier(keys, ())


async def test_injected_clock_controls_expiry(keys: RSAKeyPair) -> None:
    now = int(time.time())
    v = StrictJWTVerifier(
        issuer=ISSUER,
        audience=AUDIENCE,
        algorithms=["RS256"],
        base_url=BASE,
        public_key=keys.public_key,
        clock=lambda: float(now + 10_000),
    )
    assert await v.verify_token(sign(keys, claims(exp=now + 600))) is None


# -- provider construction and discovery --------------------------------------------------


def http_settings(**extra: Any):
    return make_settings(
        transport="http",
        oidc_issuer=ISSUER,
        oidc_audience=AUDIENCE,
        public_url=f"{BASE}/mcp",
        **extra,
    )


def test_build_auth_provider_with_injected_verifier(keys: RSAKeyPair) -> None:
    provider = build_auth_provider(http_settings(), verifier=verifier(keys))
    assert provider is not None


def test_configured_jwks_uri_wins_over_discovery() -> None:
    s = http_settings(oidc_jwks_uri="https://idp.example/keys.json")
    assert discover_jwks_uri(s) == "https://idp.example/keys.json"


class _Resp:
    def __init__(self, status: int, doc: Any, size: int | None = None) -> None:
        self.status_code = status
        self._doc = doc
        self.content = b"x" * (size or 100)

    def json(self) -> Any:
        if isinstance(self._doc, Exception):
            raise self._doc
        return self._doc


class _Client:
    def __init__(self, resp: _Resp | Exception) -> None:
        self.resp = resp
        self.urls: list[str] = []

    def get(self, url: str, **_: Any) -> _Resp:
        self.urls.append(url)
        if isinstance(self.resp, Exception):
            raise self.resp
        return self.resp


def test_discovery_requires_exact_issuer_match_and_https_jwks() -> None:
    s = http_settings()
    good = _Client(_Resp(200, {"issuer": ISSUER, "jwks_uri": "https://idp.example/jwks"}))
    assert discover_jwks_uri(s, good) == "https://idp.example/jwks"  # type: ignore[arg-type]
    assert good.urls == [f"{ISSUER}/.well-known/openid-configuration"]

    cases = [
        _Resp(200, {"issuer": "https://other", "jwks_uri": "https://idp.example/jwks"}),
        _Resp(200, {"issuer": ISSUER, "jwks_uri": "http://idp.example/jwks"}),
        _Resp(200, {"issuer": ISSUER}),
        _Resp(200, ["not", "a", "dict"]),
        _Resp(500, {}),
        _Resp(200, {"issuer": ISSUER, "jwks_uri": "https://x"}, size=10**6),
        _Resp(200, ValueError("bad json")),
    ]
    for resp in cases:
        with pytest.raises(ConfigError):
            discover_jwks_uri(s, _Client(resp))  # type: ignore[arg-type]


def test_discovery_network_failure_is_a_config_error() -> None:
    import httpx

    with pytest.raises(ConfigError):
        discover_jwks_uri(http_settings(), _Client(httpx.ConnectError("x")))  # type: ignore[arg-type]


def test_discovery_refuses_private_issuer_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    import socket

    def fake_getaddrinfo(host: str, port: int, **_: Any) -> list[Any]:
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.5", port))]

    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)
    with pytest.raises(ConfigError, match="private/forbidden"):
        discover_jwks_uri(http_settings())

    def metadata(host: str, port: int, **_: Any) -> list[Any]:
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", port))]

    monkeypatch.setattr(socket, "getaddrinfo", metadata)
    with pytest.raises(ConfigError):
        discover_jwks_uri(http_settings(oidc_allow_private_network=True))

    def broken(host: str, port: int, **_: Any) -> list[Any]:
        raise OSError("no dns")

    monkeypatch.setattr(socket, "getaddrinfo", broken)
    with pytest.raises(ConfigError):
        discover_jwks_uri(http_settings())
