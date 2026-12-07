"""CLI smoke tests — operator commands must stay unreachable from MCP but work locally."""

from __future__ import annotations

from pathlib import Path

import pytest

from channels_dvr_mcp.cli import EXIT_CONFIG, EXIT_FAIL, EXIT_OK, main


def _write_config(path: Path, body: str) -> Path:
    path.write_text(body, encoding="utf-8")
    return path


def test_version_flag(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["--version"])
    assert exc.value.code == 0
    assert "channels-dvr-mcp" in capsys.readouterr().out


def test_check_config_loopback_ok(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    cfg = _write_config(
        tmp_path / "c.toml",
        'dvr_url = "http://127.0.0.1:18089"\ntransport = "stdio"\n',
    )
    assert main(["--config", str(cfg), "check-config"]) == EXIT_OK
    out = capsys.readouterr().out
    assert "Transport" in out
    assert "disabled (read-only)" in out


def test_check_config_missing_file() -> None:
    assert main(["--config", "/no/such/config.toml", "check-config"]) == EXIT_CONFIG


def test_healthcheck_fails_when_nothing_listens() -> None:
    assert main(["--port", "1", "healthcheck", "--local"]) == EXIT_FAIL
    assert main(["healthcheck", "--local", "--port", "1"]) == EXIT_FAIL


def test_plans_requires_state_dir(tmp_path: Path) -> None:
    cfg = _write_config(
        tmp_path / "c.toml",
        'dvr_url = "http://127.0.0.1:18089"\n',
    )
    assert main(["--config", str(cfg), "plans"]) == EXIT_CONFIG
