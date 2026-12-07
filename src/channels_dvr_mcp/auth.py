"""Authentication for the Streamable HTTP transport (DESIGN.md section 9.2).

FastMCP's ``RemoteAuthProvider`` publishes OAuth protected-resource metadata and bearer
challenges. Token verification is FastMCP's ``JWTVerifier`` wrapped in ``StrictJWTVerifier``,
which closes gaps found in review: the stock verifier accepts tokens without ``exp``, accepts
a single algorithm rather than an allowlist, and does not require ``sub``.
"""

from __future__ import annotations

import base64
import json
import time
from collections.abc import Callable, Sequence
from typing import Any
from urllib.parse import urlsplit

import httpx
from fastmcp.server.auth import AccessToken, AuthProvider, RemoteAuthProvider, TokenVerifier
from fastmcp.server.auth.providers.jwt import JWTVerifier
from pydantic import AnyHttpUrl

from .config import Settings
from .errors import ConfigError
from .netpolicy import _is_forbidden
from .policy import SCOPE_READ

MAX_TOKEN_LIFETIME_SECONDS = 24 * 3600
CLOCK_SKEW_SECONDS = 60
_FORBIDDEN_HEADERS = frozenset({"jku", "jwk", "x5u", "x5c"})
MAX_TOKEN_CHARS = 8192


def _peek_header(token: str) -> dict[str, Any] | None:
    try:
        head = token.split(".", 2)[0]
        raw = base64.urlsafe_b64decode(head + "=" * (-len(head) % 4))
        decoded = json.loads(raw)
    except (ValueError, TypeError, IndexError):
        return None
    return decoded if isinstance(decoded, dict) else None


class StrictJWTVerifier(TokenVerifier):
    """Fail-closed JWT verification with an explicit algorithm allowlist."""

    def __init__(
        self,
        *,
        issuer: str,
        audience: str,
        algorithms: Sequence[str],
        base_url: str,
        jwks_uri: str | None = None,
        public_key: str | bytes | None = None,
        http_client: Any | None = None,
        ssrf_safe: bool = True,
        clock: Callable[[], float] = time.time,
        required_scopes: Sequence[str] = (SCOPE_READ,),
    ) -> None:
        super().__init__(base_url=base_url, required_scopes=list(required_scopes))
        if not algorithms:
            raise ConfigError("at least one signing algorithm must be allowed.")
        self._clock = clock
        self._issuer = issuer
        self._audience = audience
        self._inner: dict[str, JWTVerifier] = {
            alg: JWTVerifier(
                jwks_uri=jwks_uri,
                public_key=public_key,
                issuer=issuer,
                audience=audience,
                algorithm=alg,
                required_scopes=list(required_scopes),
                base_url=base_url,
                ssrf_safe=ssrf_safe if http_client is None else False,
                http_client=http_client,
            )
            for alg in algorithms
        }

    async def verify_token(self, token: str) -> AccessToken | None:
        if not token or len(token) > MAX_TOKEN_CHARS:
            return None
        header = _peek_header(token)
        if header is None:
            return None
        alg = header.get("alg")
        if not isinstance(alg, str) or alg not in self._inner:
            return None  # includes "none" and any HS* confusion attempt
        if _FORBIDDEN_HEADERS & header.keys():
            return None  # token-controlled key material or key URLs are never honored
        access = await self._inner[alg].verify_token(token)
        if access is None:
            return None
        return access if self._claims_ok(access.claims) else None

    def _claims_ok(self, claims: dict[str, Any]) -> bool:
        now = self._clock()
        exp = claims.get("exp")
        if isinstance(exp, bool) or not isinstance(exp, int | float):
            return False  # missing/invalid expiry fails closed
        if exp <= now or exp - now > MAX_TOKEN_LIFETIME_SECONDS:
            return False
        for claim in ("nbf", "iat"):
            value = claims.get(claim)
            if value is not None and (
                isinstance(value, bool)
                or not isinstance(value, int | float)
                or value > now + CLOCK_SKEW_SECONDS
            ):
                return False
        sub = claims.get("sub")
        if not isinstance(sub, str) or not sub or len(sub) > 256:
            return False
        return claims.get("iss") == self._issuer


def _address_ok(host: str, allow_private: bool) -> bool:
    import ipaddress
    import socket

    try:
        infos = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except OSError:
        return False
    for info in infos:
        ip = ipaddress.ip_address(str(info[4][0]).split("%", 1)[0])
        if _is_forbidden(ip):
            return False
        if not allow_private and (ip.is_private or ip.is_loopback):
            return False
    return True


def discover_jwks_uri(settings: Settings, client: httpx.Client | None = None) -> str:
    """Resolve the JWKS URI once at startup. Never taken from a token.

    If ``oidc_jwks_uri`` is configured it wins. Otherwise fetch the issuer's OIDC discovery
    document over HTTPS (no redirects, no proxies, size-capped) and require its ``issuer`` to
    equal the configured issuer exactly.
    """
    if settings.oidc_jwks_uri:
        return settings.oidc_jwks_uri
    assert settings.oidc_issuer is not None
    issuer = settings.oidc_issuer
    host = urlsplit(issuer).hostname or ""
    if client is None and not _address_ok(host, settings.oidc_allow_private_network):
        raise ConfigError(
            "oidc_issuer resolves to a private/forbidden address; set "
            "oidc_allow_private_network=true only for a trusted internal IdP."
        )
    url = issuer.rstrip("/") + "/.well-known/openid-configuration"
    own = client is None
    http = client or httpx.Client(timeout=5.0, follow_redirects=False, trust_env=False)
    try:
        resp = http.get(url, headers={"Accept": "application/json"})
        if resp.status_code != 200 or len(resp.content) > 256 * 1024:
            raise ConfigError("OIDC discovery failed (unexpected status or size).")
        doc = resp.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise ConfigError("OIDC discovery failed (unreachable or invalid JSON).") from exc
    finally:
        if own:
            http.close()
    if not isinstance(doc, dict) or doc.get("issuer") != issuer:
        raise ConfigError("OIDC discovery issuer does not match oidc_issuer exactly.")
    jwks = doc.get("jwks_uri")
    if not isinstance(jwks, str) or urlsplit(jwks).scheme != "https":
        raise ConfigError("OIDC discovery did not provide an https jwks_uri.")
    jwks_host = urlsplit(jwks).hostname or ""
    if client is None and not _address_ok(jwks_host, settings.oidc_allow_private_network):
        raise ConfigError(
            "discovered jwks_uri resolves to a private/forbidden address; set "
            "oidc_jwks_uri explicitly or oidc_allow_private_network=true for a trusted IdP."
        )
    # Re-check issuer DNS after the fetch to shrink the TOCTOU window (DESIGN §9.2 residual).
    if client is None and not _address_ok(host, settings.oidc_allow_private_network):
        raise ConfigError("oidc_issuer DNS changed during discovery; refusing to continue.")
    return jwks


def build_auth_provider(
    settings: Settings, *, verifier: TokenVerifier | None = None, jwks_uri: str | None = None
) -> AuthProvider:
    """Create the resource-server provider. ``verifier`` is for tests only."""
    assert settings.public_url is not None
    parts = urlsplit(settings.public_url)
    base_url = f"{parts.scheme}://{parts.netloc}"
    if verifier is None:
        assert settings.oidc_issuer is not None
        assert settings.oidc_audience is not None
        http_client = None
        if settings.oidc_allow_private_network:
            import httpx2

            http_client = httpx2.AsyncClient(timeout=5.0, follow_redirects=False, trust_env=False)
        verifier = StrictJWTVerifier(
            issuer=settings.oidc_issuer,
            audience=settings.oidc_audience,
            algorithms=settings.oidc_algorithms,
            base_url=base_url,
            jwks_uri=jwks_uri or discover_jwks_uri(settings),
            http_client=http_client,
        )
    assert settings.oidc_issuer is not None
    return RemoteAuthProvider(
        token_verifier=verifier,
        authorization_servers=[AnyHttpUrl(settings.oidc_issuer)],
        base_url=base_url,
        scopes_supported=["channels:read", "channels:write", "channels:destructive"],
        resource_name="Channels DVR MCP",
    )
