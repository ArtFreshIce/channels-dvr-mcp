"""Shared fixtures. Everything runs against the synthetic fake DVR; no real DVR is contacted."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastmcp import Client

from channels_dvr_mcp.app import App
from channels_dvr_mcp.config import Settings
from channels_dvr_mcp.fake_dvr import FakeDvr, create_fake_dvr
from channels_dvr_mcp.server import create_server

DVR_URL = "http://192.168.1.50:8089"
FIXED_NOW = 1_800_000_000.0  # 2027-01-15, far from "now" so nothing depends on wall clock
PROFILE = "community-2026-12"


@pytest.fixture
def fake() -> FakeDvr:
    return create_fake_dvr(now=FIXED_NOW)


def make_settings(**overrides: Any) -> Settings:
    base: dict[str, Any] = {"dvr_url": DVR_URL, "allowed_dvr_ips": ["192.168.1.0/24"]}
    base.update(overrides)
    return Settings(**base)


@pytest.fixture
def settings_factory() -> Callable[..., Settings]:
    return make_settings


@pytest.fixture
def state_dir(tmp_path: Path) -> Path:
    return tmp_path / "state"


def make_app(settings: Settings, fake: FakeDvr, **kw: Any) -> App:
    return App(
        settings,
        transport=httpx.ASGITransport(app=fake.app),
        os_user="tester",
        **kw,
    )


@pytest.fixture
def app_factory(fake: FakeDvr) -> Callable[..., App]:
    def factory(**overrides: Any) -> App:
        return make_app(make_settings(**overrides), fake)

    return factory


class Tools:
    """Thin helper around an in-memory FastMCP client returning decoded envelopes."""

    def __init__(self, client: Client) -> None:
        self.client = client

    async def call(self, name: str, **args: Any) -> dict[str, Any]:
        result = await self.client.call_tool(name, args, raise_on_error=False)
        payload = result.structured_content
        if payload is None:
            text = result.content[0].text  # type: ignore[union-attr]
            try:
                payload = json.loads(text)
            except ValueError:
                # Protocol-level schema validation (before our handler) returns plain text.
                payload = {"error": {"code": "INVALID_ARGUMENT", "message": text}}
        assert isinstance(payload, dict)
        return payload

    async def ok(self, name: str, **args: Any) -> dict[str, Any]:
        payload = await self.call(name, **args)
        assert "error" not in payload, payload
        return payload["data"]

    async def err(self, name: str, **args: Any) -> dict[str, Any]:
        payload = await self.call(name, **args)
        assert "error" in payload, payload
        return payload["error"]


@pytest.fixture
async def read_tools(app_factory: Callable[..., App]) -> AsyncIterator[Tools]:
    app = app_factory()
    async with Client(create_server(app, manage_lifecycle=True)) as client:
        yield Tools(client)


def write_settings(state_dir: Path, **extra: Any) -> Settings:
    return make_settings(
        enable_writes=True,
        enable_destructive=True,
        private_api_profile=PROFILE,
        state_dir=state_dir,
        allowed_actions=[
            "create_pass",
            "update_pass",
            "delete_pass",
            "schedule_airing",
            "cancel_job",
            "trash_recording",
        ],
        dvr_profile_build="2026.12.01.0000",
        **extra,
    )
