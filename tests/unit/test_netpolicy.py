from __future__ import annotations

import ipaddress

import pytest

from channels_dvr_mcp.errors import ConfigError
from channels_dvr_mcp.netpolicy import (
    is_ip_allowed,
    parse_dvr_url,
    parse_networks,
    resolve_and_validate,
    validate_static,
)


def ip(text: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address:
    return ipaddress.ip_address(text)


def test_parse_dvr_url_defaults_and_normalization() -> None:
    t = parse_dvr_url("HTTP://DVR.Example:8089/")
    assert (t.scheme, t.host, t.port) == ("http", "dvr.example", 8089)
    assert t.origin == "http://dvr.example:8089"
    assert parse_dvr_url("https://dvr.example").port == 443
    assert parse_dvr_url("http://dvr.example").host_header == "dvr.example"
    assert parse_dvr_url("http://dvr.example:8089").host_header == "dvr.example:8089"
    v6 = parse_dvr_url("http://[fd00::5]:8089")
    assert v6.origin == "http://[fd00::5]:8089"
    assert v6.host_header == "[fd00::5]:8089"


@pytest.mark.parametrize(
    "url",
    [
        "ftp://dvr:8089",
        "http://",
        "http://user:pw@dvr:8089",
        "http://dvr:8089/base",
        "http://dvr:8089/?x=1",
        "http://dvr:8089/#frag",
        "http://dvr:99999",
        "not a url",
    ],
)
def test_parse_dvr_url_rejects(url: str) -> None:
    with pytest.raises(ConfigError) as exc:
        parse_dvr_url(url)
    assert "pw" not in str(exc.value)  # values are never echoed


def test_parse_networks_rejects_garbage() -> None:
    assert [str(n) for n in parse_networks(["10.0.0.0/8", "192.168.1.5"])] == [
        "10.0.0.0/8",
        "192.168.1.5/32",
    ]
    with pytest.raises(ConfigError):
        parse_networks(["not-an-ip"])


@pytest.mark.parametrize(
    "addr",
    [
        "169.254.169.254",  # cloud metadata
        "169.254.1.1",
        "0.0.0.0",
        "224.0.0.1",
        "255.255.255.255",
        "fe80::1",
        "::",
        "ff02::1",
    ],
)
def test_forbidden_classes_fail_even_when_allowlisted(addr: str) -> None:
    allowlist = parse_networks(["0.0.0.0/0", "::/0"])
    assert not is_ip_allowed(ip(addr), allowlist)


@pytest.mark.parametrize("addr", ["::ffff:169.254.169.254", "::ffff:224.0.0.1", "::ffff:0.0.0.0"])
def test_ipv4_mapped_ipv6_cannot_bypass_forbidden_classes(addr: str) -> None:
    allowlist = parse_networks(["::/0", "0.0.0.0/0"])
    assert not is_ip_allowed(ip(addr), allowlist)


def test_ipv4_mapped_address_is_judged_as_ipv4() -> None:
    assert is_ip_allowed(ip("::ffff:192.168.1.9"), parse_networks(["192.168.1.0/24"]))
    assert not is_ip_allowed(ip("::ffff:192.168.2.9"), parse_networks(["192.168.1.0/24"]))


def test_loopback_only_without_allowlist() -> None:
    assert is_ip_allowed(ip("127.0.0.1"), [])
    assert is_ip_allowed(ip("::1"), [])
    assert not is_ip_allowed(ip("127.0.0.1"), parse_networks(["10.0.0.0/8"]))
    assert not is_ip_allowed(ip("192.168.1.5"), [])


def test_allowlist_membership_and_family() -> None:
    allow = parse_networks(["192.168.1.0/24"])
    assert is_ip_allowed(ip("192.168.1.9"), allow)
    assert not is_ip_allowed(ip("192.168.2.9"), allow)
    assert not is_ip_allowed(ip("fd00::1"), allow)


def test_validate_static_cases() -> None:
    validate_static(parse_dvr_url("http://127.0.0.1:8089"), [])
    validate_static(parse_dvr_url("http://localhost:8089"), [])
    validate_static(parse_dvr_url("http://dvr.lan:8089"), parse_networks(["192.168.1.0/24"]))
    with pytest.raises(ConfigError):
        validate_static(parse_dvr_url("http://dvr.lan:8089"), [])
    with pytest.raises(ConfigError):
        validate_static(parse_dvr_url("http://169.254.169.254"), parse_networks(["0.0.0.0/0"]))


async def test_resolve_literal_skips_resolver() -> None:
    async def boom(host: str, port: int) -> list[str]:
        raise AssertionError("resolver must not be used for IP literals")

    out = await resolve_and_validate(
        parse_dvr_url("http://192.168.1.5:8089"), parse_networks(["192.168.1.0/24"]), boom
    )
    assert out == [ip("192.168.1.5")]


async def test_resolve_requires_every_answer_allowed() -> None:
    async def mixed(host: str, port: int) -> list[str]:
        return ["192.168.1.5", "169.254.169.254"]

    with pytest.raises(ConfigError, match="outside allowed_dvr_ips"):
        await resolve_and_validate(
            parse_dvr_url("http://dvr.lan:8089"), parse_networks(["192.168.1.0/24"]), mixed
        )


async def test_resolve_failures_fail_closed() -> None:
    async def nxdomain(host: str, port: int) -> list[str]:
        raise OSError("nope")

    async def empty(host: str, port: int) -> list[str]:
        return []

    async def junk(host: str, port: int) -> list[str]:
        return ["not-an-ip"]

    target = parse_dvr_url("http://dvr.lan:8089")
    allow = parse_networks(["192.168.1.0/24"])
    for resolver in (nxdomain, empty, junk):
        with pytest.raises(ConfigError):
            await resolve_and_validate(target, allow, resolver)


async def test_resolve_strips_ipv6_zone() -> None:
    async def zoned(host: str, port: int) -> list[str]:
        return ["fd00::5%en0"]

    out = await resolve_and_validate(
        parse_dvr_url("http://dvr.lan:8089"), parse_networks(["fd00::/8"]), zoned
    )
    assert out == [ip("fd00::5")]
