"""The manifest, the route allowlist and the code must never drift apart."""

from __future__ import annotations

import re
from pathlib import Path

from channels_dvr_mcp import __version__
from channels_dvr_mcp.api.capabilities import ADAPTER_VERSION, IMPLEMENTED_ACTIONS, load_manifest
from channels_dvr_mcp.api.routes import ROUTES, Kind
from channels_dvr_mcp.config import KNOWN_PROFILES, Action

ROOT = Path(__file__).resolve().parents[2]


def test_manifest_operations_match_routes_exactly() -> None:
    manifest = load_manifest()
    ops = {o["id"]: o for o in manifest["operations"]}
    assert set(ops) == set(ROUTES)
    for key, route in ROUTES.items():
        op = ops[key]
        assert op["method"] == route.method, key
        assert op["path"] == route.template, key
        assert op["evidence"] == route.evidence, key
        expected = {Kind.READ: "read", Kind.WRITE: "write"}.get(route.kind, "preview_unverified")
        assert op["side_effect"] == expected, key


def test_write_and_preview_routes_are_explicit() -> None:
    assert {r.method for r in ROUTES.values()} == {"GET", "POST", "PUT", "DELETE"}
    posts = {k for k, r in ROUTES.items() if r.method == "POST"}
    assert posts == {"rules.test", "rules.new", "jobs.new"}
    writes = sorted(k for k, r in ROUTES.items() if r.kind is Kind.WRITE)
    assert writes == [
        "files.delete",
        "jobs.delete",
        "jobs.new",
        "rules.delete",
        "rules.new",
        "rules.update",
    ]
    for key, route in ROUTES.items():
        if route.kind is Kind.WRITE:
            assert route.requires_profile, key
            if route.method in ("POST", "PUT"):
                assert route.has_body, key
            else:
                assert not route.has_body, key
        elif route.kind is Kind.PREVIEW:
            assert route.requires_profile, key
            assert route.has_body, key
        else:
            assert not route.has_body, key


def test_every_private_or_hypothesis_route_is_gated_correctly() -> None:
    for key, route in ROUTES.items():
        if route.evidence == "C":
            assert route.requires_profile, key
        if route.evidence == "D":
            assert not route.requires_profile, key


def test_profiles_and_capabilities_agree() -> None:
    manifest = load_manifest()
    assert set(manifest["profiles"]) == set(KNOWN_PROFILES)
    for profile in manifest["profiles"].values():
        assert profile["verified_builds"] == [], "project-level verification must stay empty"


def test_actions_are_either_implemented_or_declared_unregistered() -> None:
    manifest = load_manifest()
    unregistered = set(manifest["unregistered_actions"])
    all_actions = {a.value for a in Action}
    implemented = {a.value for a in IMPLEMENTED_ACTIONS}
    assert implemented == all_actions
    assert unregistered == all_actions - implemented


def test_state_package_is_not_excluded_from_builds() -> None:
    """A bare ``state`` ignore also matches the Python package and drops it from the wheel."""
    gitignore = (ROOT / ".gitignore").read_text().splitlines()
    dockerignore = (ROOT / ".dockerignore").read_text().splitlines()
    assert "state/" not in gitignore
    assert "state" not in dockerignore
    assert "/state/" in gitignore
    assert "/state" in dockerignore
    packaged = (ROOT / "pyproject.toml").read_text()
    for path in (ROOT / "src" / "channels_dvr_mcp" / "state").glob("*.py"):
        assert f'"{path.relative_to(ROOT).as_posix()}"' in packaged


def test_versions_are_consistent() -> None:
    assert ADAPTER_VERSION == __version__ == load_manifest()["adapter_version"]
    pyproject = (ROOT / "pyproject.toml").read_text()
    assert 'dynamic = ["version"]' in pyproject
    changelog = (ROOT / "CHANGELOG.md").read_text()
    assert re.search(rf"^## \[{re.escape(__version__)}\]", changelog, re.M)


def test_manifest_operations_declare_failure_cases() -> None:
    for op in load_manifest()["operations"]:
        assert op["failure_cases"], op["id"]
        assert op["source_urls"] or op["evidence"] in {"C", "H"}, op["id"]
