"""Helpers for write-workflow tests: a controllable clock, a flaky transport and a harness."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
from fastmcp import Client

from channels_dvr_mcp.api.capabilities import dvr_fingerprint
from channels_dvr_mcp.api.client import DvrClient
from channels_dvr_mcp.app import App
from channels_dvr_mcp.config import Settings
from channels_dvr_mcp.fake_dvr import FakeDvr
from channels_dvr_mcp.policy import Principal
from channels_dvr_mcp.server import create_server
from channels_dvr_mcp.services.approval import approve_plan
from channels_dvr_mcp.services.verify import VerificationReport, run_verification

from ..conftest import FIXED_NOW, Tools, write_settings


class Clock:
    def __init__(self, now: float = FIXED_NOW) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class FlakyTransport(httpx.AsyncBaseTransport):
    """Delegates to the fake DVR; can lose the response of the create call after it is applied."""

    def __init__(self, inner: httpx.AsyncBaseTransport) -> None:
        self.inner = inner
        self.lose_create_response: bool = False
        self.fail_create_before_send: bool = False

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        is_create = request.method == "POST" and request.url.path == "/dvr/rules/new"
        if is_create and self.fail_create_before_send:
            raise httpx.ConnectError("refused", request=request)
        response = await self.inner.handle_async_request(request)
        if is_create and self.lose_create_response:
            await response.aread()
            raise httpx.ReadTimeout("response lost", request=request)
        return response


@dataclass
class Harness:
    app: App
    fake: FakeDvr
    tools: Tools
    clock: Clock
    transport: FlakyTransport
    settings: Settings
    state_dir: Path

    @property
    def principal(self) -> Principal:
        return self.app.stdio_principal()

    @property
    def store(self):
        assert self.app.store is not None
        return self.app.store

    async def verify(
        self, series_id: str = "SR1004", *, exercise: bool = True
    ) -> VerificationReport:
        client = DvrClient(self.settings, transport=self.transport, preview_enabled=lambda: True)
        await client.start()
        try:
            report = await run_verification(
                settings=self.settings,
                client=client,
                store=self.store,
                fingerprint=dvr_fingerprint(self.settings.dvr_url),
                series_id=series_id,
                exercise_create=exercise,
                operator="operator@test",
                build="2026.12.01.0000",
                confirm=lambda _: f"CREATE DISPOSABLE PASS ON {client.target.host_header}",
            )
        finally:
            await client.close()
        await self.app.registry.refresh()
        return report

    async def prepare(
        self, series_id: str = "SR1001", name: str = "Mystery pass", **extra: Any
    ) -> dict[str, Any]:
        return await self.tools.ok(
            "channels_prepare_change",
            change={"action": "create_pass", "name": name, "series_id": series_id, **extra},
        )

    async def approve(self, plan_id: str, answer: str = "APPROVE") -> str:
        return await approve_plan(
            self.store,
            plan_id,
            current_fingerprint=dvr_fingerprint(self.settings.dvr_url),
            interactive=True,
            input_fn=lambda _prompt: answer,
            out=_Sink(),  # type: ignore[arg-type]
        )

    async def execute(self, plan_id: str, key: str | None = None) -> dict[str, Any]:
        return await self.tools.call(
            "channels_execute_change",
            plan_id=plan_id,
            idempotency_key=key or str(uuid.uuid4()),
        )

    async def ready_plan(self, series_id: str = "SR1001") -> str:
        """Verified, prepared and approved: everything needed except the execute call."""
        await self.verify()
        plan = await self.prepare(series_id)
        assert plan["executable"] is True, plan["blockers"]
        await self.approve(plan["plan_id"])
        return str(plan["plan_id"])

    def creates(self) -> int:
        return self.fake.post_count("/dvr/rules/new")


class _Sink:
    def write(self, _text: str) -> int:
        return 0

    def flush(self) -> None:
        return None


async def build_harness(
    fake: FakeDvr,
    state_dir: Path,
    clock: Clock | None = None,
    *,
    limit_rates: bool = False,
    **settings_extra: Any,
) -> AsyncIterator[Harness]:
    settings = write_settings(state_dir, **settings_extra)
    clock = clock or Clock()
    transport = FlakyTransport(httpx.ASGITransport(app=fake.app))
    app = App(settings, transport=transport, clock=clock, os_user="tester")
    if not limit_rates:
        app.limiter.check = lambda *args, **kwargs: None  # type: ignore[method-assign]
    async with Client(create_server(app, manage_lifecycle=True)) as client:
        yield Harness(app, fake, Tools(client), clock, transport, settings, state_dir)
