"""Fixed-target network policy for the DVR connection (DESIGN.md section 8).

The administrator supplies one origin. Every resolved address must be allowed, and the HTTP
client connects to a validated IP literal so validation and connection cannot race.
"""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from urllib.parse import SplitResult, urlsplit

from .errors import ConfigError

IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address
IPNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network

Resolver = Callable[[str, int], Awaitable[list[str]]]


@dataclass(frozen=True)
class DvrTarget:
    scheme: str
    host: str
    port: int

    @property
    def origin(self) -> str:
        host = f"[{self.host}]" if ":" in self.host else self.host
        return f"{self.scheme}://{host}:{self.port}"

    @property
    def host_header(self) -> str:
        host = f"[{self.host}]" if ":" in self.host else self.host
        default = 443 if self.scheme == "https" else 80
        return host if self.port == default else f"{host}:{self.port}"


def parse_dvr_url(url: str) -> DvrTarget:
    """Validate the administrator-supplied origin. Messages never echo the value."""
    try:
        parts: SplitResult = urlsplit(url.strip())
        port = parts.port
    except ValueError as exc:
        raise ConfigError("dvr_url is not a valid URL.") from exc
    if parts.scheme not in ("http", "https"):
        raise ConfigError("dvr_url must use http or https.")
    if not parts.hostname:
        raise ConfigError("dvr_url must include a hostname or IP address.")
    if parts.username is not None or parts.password is not None:
        raise ConfigError("dvr_url must not contain credentials.")
    if parts.query or parts.fragment:
        raise ConfigError("dvr_url must not contain a query or fragment.")
    if parts.path not in ("", "/"):
        raise ConfigError("dvr_url must be an origin only (no base path).")
    if port is None:
        port = 443 if parts.scheme == "https" else 80
    host = parts.hostname.lower()
    return DvrTarget(scheme=parts.scheme, host=host, port=port)


def parse_networks(entries: Sequence[str]) -> list[IPNetwork]:
    nets: list[IPNetwork] = []
    for entry in entries:
        try:
            nets.append(ipaddress.ip_network(entry.strip(), strict=False))
        except ValueError as exc:
            raise ConfigError("allowed_dvr_ips contains an invalid IP address or CIDR.") from exc
    return nets


def _is_forbidden(ip: IPAddress) -> bool:
    """Addresses that are never valid DVR targets, even if allowlisted."""
    if ip.is_loopback:
        return False  # loopback is governed by the allowlist rule, not "reserved"
    return bool(
        ip.is_unspecified
        or ip.is_multicast
        or ip.is_link_local  # includes 169.254.169.254 cloud metadata
        or ip.is_reserved
    )


def _unmap(ip: IPAddress) -> IPAddress:
    """Judge ``::ffff:a.b.c.d`` by the embedded IPv4 address so it cannot bypass the checks."""
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return ip.ipv4_mapped
    return ip


def is_ip_allowed(ip: IPAddress, allowlist: Sequence[IPNetwork]) -> bool:
    """Allowed iff listed, or (no allowlist and loopback). Forbidden classes always fail."""
    ip = _unmap(ip)
    if _is_forbidden(ip):
        return False
    if any(ip in net for net in allowlist if net.version == ip.version):
        return True
    return not allowlist and ip.is_loopback


def validate_static(target: DvrTarget, allowlist: Sequence[IPNetwork]) -> None:
    """Config-time validation that needs no DNS: IP literals are fully checked."""
    try:
        ip = ipaddress.ip_address(target.host)
    except ValueError:
        if not allowlist and target.host != "localhost":
            raise ConfigError(
                "allowed_dvr_ips is required unless dvr_url resolves only to loopback."
            ) from None
        return
    if not is_ip_allowed(ip, allowlist):
        raise ConfigError(
            "dvr_url address is not permitted: list it in allowed_dvr_ips "
            "(loopback is allowed only without an allowlist; link-local, multicast, "
            "unspecified and reserved addresses are never allowed)."
        )


async def system_resolver(host: str, port: int) -> list[str]:
    loop = asyncio.get_running_loop()
    infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    seen: list[str] = []
    for info in infos:
        addr = str(info[4][0])
        if addr not in seen:
            seen.append(addr)
    return seen


async def resolve_and_validate(
    target: DvrTarget, allowlist: Sequence[IPNetwork], resolver: Resolver = system_resolver
) -> list[IPAddress]:
    """Resolve the target and require *every* answer to be allowed (fail closed)."""
    try:
        ipaddress.ip_address(target.host)
        raw = [target.host]
    except ValueError:
        try:
            raw = await resolver(target.host, target.port)
        except OSError as exc:
            raise ConfigError("dvr_url hostname could not be resolved.") from exc
    if not raw:
        raise ConfigError("dvr_url hostname resolved to no addresses.")
    result: list[IPAddress] = []
    for item in raw:
        try:
            ip = ipaddress.ip_address(item.split("%", 1)[0])
        except ValueError as exc:
            raise ConfigError("dvr_url resolved to an unparsable address.") from exc
        if not is_ip_allowed(ip, allowlist):
            raise ConfigError(
                "dvr_url resolved to an address outside allowed_dvr_ips "
                "(possible DNS change or rebinding); refusing to connect."
            )
        result.append(ip)
    return result
