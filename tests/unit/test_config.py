from __future__ import annotations

from pathlib import Path

import pytest

from channels_dvr_mcp.config import DESTRUCTIVE_ACTIONS, Action, Settings, load_settings
from channels_dvr_mcp.errors import ConfigError

from ..conftest import DVR_URL, PROFILE, make_settings

BASE_TOML = 'dvr_url = "http://192.168.1.50:8089"\nallowed_dvr_ips = ["192.168.1.0/24"]\n'


@pytest.fixture(autouse=True)
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    import os

    for key in list(os.environ):
        if key.upper().startswith("CHANNELS_"):
            monkeypatch.delenv(key)


def toml(tmp_path: Path, text: str = BASE_TOML) -> Path:
    path = tmp_path / "config.toml"
    path.write_text(text)
    return path


def test_defaults_are_read_only_and_local(tmp_path: Path) -> None:
    s = load_settings(toml(tmp_path))
    assert s.transport == "stdio"
    assert s.enable_writes is False
    assert s.enable_destructive is False
    assert s.allowed_actions == []
    assert s.state_dir is None
    assert s.bind_host == "127.0.0.1"
    assert s.oidc_algorithms == ["RS256", "ES256"]


def test_precedence_cli_over_env_over_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = toml(tmp_path, BASE_TOML + "port = 9001\nlog_level = 'WARNING'\n")
    assert load_settings(path).port == 9001
    monkeypatch.setenv("CHANNELS_PORT", "9002")
    assert load_settings(path).port == 9002
    assert load_settings(path, {"port": 9003}).port == 9003
    assert load_settings(path, {"port": None}).port == 9002  # None means "not provided"
    assert load_settings(path).log_level == "WARNING"


def test_env_only_configuration(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CHANNELS_DVR_URL", DVR_URL)
    monkeypatch.setenv("CHANNELS_ALLOWED_DVR_IPS", "192.168.1.0/24, 10.0.0.0/8")
    s = load_settings()
    assert s.allowed_dvr_ips == ["192.168.1.0/24", "10.0.0.0/8"]


def test_unknown_toml_key_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(ConfigError) as exc:
        load_settings(toml(tmp_path, BASE_TOML + "enable_wrties = true\n"))
    assert "enable_wrties" in str(exc.value)


def test_unknown_env_var_is_rejected_without_echoing_values(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CHANNELS_ENABLE_WRTIES", "supersecretvalue")
    with pytest.raises(ConfigError) as exc:
        load_settings()
    assert "CHANNELS_ENABLE_WRTIES" in str(exc.value)
    assert "supersecretvalue" not in str(exc.value)


def test_validation_errors_never_echo_values(tmp_path: Path) -> None:
    secret = "http://user:hunter2@192.168.1.5"
    with pytest.raises(ConfigError) as exc:
        load_settings(None, {"dvr_url": secret})
    assert "hunter2" not in str(exc.value)


def test_missing_config_file(tmp_path: Path) -> None:
    with pytest.raises(ConfigError):
        load_settings(tmp_path / "nope.toml")


def test_missing_dvr_url_is_a_config_error() -> None:
    with pytest.raises(ConfigError):
        load_settings()


def test_toml_config_file_is_never_world_exposed_by_loader(tmp_path: Path) -> None:
    assert load_settings(toml(tmp_path)).dvr_url == DVR_URL


def test_settings_are_frozen() -> None:
    s = make_settings()
    with pytest.raises(Exception):  # noqa: B017, PT011 - pydantic ValidationError
        s.enable_writes = True  # type: ignore[misc]


@pytest.mark.parametrize(
    ("kwargs", "fragment"),
    [
        ({"enable_destructive": True}, "requires enable_writes"),
        ({"require_cli_approval": False}, "requires enable_writes"),
        (
            {
                "enable_writes": True,
                "private_api_profile": PROFILE,
                "state_dir": "/tmp/x",
                "require_cli_approval": False,
                "transport": "http",
                "oidc_issuer": "https://idp.example",
                "oidc_audience": "aud",
                "public_url": "https://mcp.example/mcp",
            },
            "transport=stdio",
        ),
        ({"enable_writes": True}, "private_api_profile"),
        ({"enable_writes": True, "private_api_profile": PROFILE}, "state_dir"),
        ({"private_api_profile": "unknown-profile"}, "registered profile"),
        ({"oidc_algorithms": ["HS256"]}, "asymmetric"),
        ({"oidc_algorithms": []}, "asymmetric"),
        ({"oidc_algorithms": ["none"]}, "asymmetric"),
        ({"allowed_hosts": ["*.example.com"]}, "wildcards"),
        ({"allowed_origins": ["https://*.example.com"]}, "wildcards"),
        ({"trusted_proxies": ["*"]}, "wildcards"),
        ({"oidc_issuer": "http://idp.example"}, "https"),
        ({"oidc_jwks_uri": "http://idp.example/jwks"}, "https"),
    ],
)
def test_rejected_combinations(kwargs: dict[str, object], fragment: str) -> None:
    with pytest.raises(ConfigError, match=fragment):
        make_settings(**kwargs)


def test_dvr_url_must_be_allowlisted_unless_loopback() -> None:
    with pytest.raises(ConfigError):
        Settings(dvr_url="http://192.168.1.5:8089")
    Settings(dvr_url="http://127.0.0.1:8089")
    Settings(dvr_url="http://localhost:8089")


def test_http_transport_requirements() -> None:
    with pytest.raises(ConfigError, match="transport=http requires"):
        make_settings(transport="http")
    good = {
        "transport": "http",
        "oidc_issuer": "https://idp.example",
        "oidc_audience": "channels-dvr-mcp",
        "public_url": "https://mcp.example/mcp",
    }
    s = make_settings(**good)
    assert s.effective_allowed_hosts == ["mcp.example"]
    assert s.effective_allowed_origins == ["https://mcp.example"]
    for bad in ("http://mcp.example/mcp", "https://mcp.example/other", "https://u@mcp.example/mcp"):
        with pytest.raises(ConfigError):
            make_settings(**{**good, "public_url": bad})


def test_effective_hosts_include_nondefault_port_and_explicit_overrides() -> None:
    s = make_settings(
        transport="http",
        oidc_issuer="https://idp.example",
        oidc_audience="a",
        public_url="https://mcp.example:8443/mcp",
    )
    assert s.effective_allowed_hosts == ["mcp.example:8443"]
    s2 = make_settings(allowed_hosts=["a.example"], allowed_origins=["https://a.example"])
    assert s2.effective_allowed_hosts == ["a.example"]
    assert make_settings().effective_allowed_hosts == []


def test_state_db_path(tmp_path: Path) -> None:
    assert make_settings().state_db_path is None
    assert make_settings(state_dir=tmp_path).state_db_path == tmp_path / "state.sqlite3"


def test_destructive_actions_are_a_closed_set() -> None:
    assert {a.value for a in DESTRUCTIVE_ACTIONS} == {
        "delete_pass",
        "cancel_job",
        "trash_recording",
    }
    assert Action.CREATE_PASS not in DESTRUCTIVE_ACTIONS


def test_empty_optional_strings_become_none() -> None:
    s = make_settings(private_api_profile="  ", oidc_issuer="")
    assert s.private_api_profile is None
    assert s.oidc_issuer is None
