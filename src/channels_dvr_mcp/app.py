"""Application container: owns every long-lived resource (DESIGN.md section 4).

Configuration is injected once and never mutated. ``start``/``stop`` are the only places that
open and close the HTTP client and the SQLite state store.
"""

from __future__ import annotations

import contextlib
import getpass
import logging
import time
from collections.abc import AsyncIterator, Callable
from typing import Any

import httpx

from .api.capabilities import CapabilityRegistry
from .api.client import DvrClient
from .api.private import PrivateApi
from .api.public import PublicApi
from .cache import BoundedCache
from .config import Settings
from .cursors import CursorCodec, Pager
from .errors import ChannelsError
from .logging import LOGGER_NAME, log_event
from .netpolicy import Resolver, system_resolver
from .policy import Policy, Principal, stdio_principal
from .ratelimit import RateLimiter
from .services.duplicates import DuplicateService
from .services.guide import GuideService
from .services.library import LibraryService
from .services.operations import OperationsService
from .services.passes import PassService
from .state.database import StateStore

_log = logging.getLogger(LOGGER_NAME)
OPERATION_RETENTION_SECONDS = 30 * 86400
BUILD_REFRESH_SECONDS = 300.0


class App:
    def __init__(
        self,
        settings: Settings,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        resolver: Resolver = system_resolver,
        clock: Callable[[], float] = time.time,
        os_user: str | None = None,
    ) -> None:
        self.settings = settings
        self._transport = transport
        self._resolver = resolver
        self._clock = clock
        self._os_user = os_user
        self._started = False
        self._build_checked = 0.0

        self.store: StateStore | None = (
            StateStore(settings.state_db_path, clock=clock) if settings.state_db_path else None
        )
        self.registry = CapabilityRegistry(settings, self.store)
        self.client = DvrClient(
            settings,
            transport=transport,
            resolver=resolver,
            preview_enabled=self.registry.preview_enabled,
        )
        self.public = PublicApi(self.client)
        self.private = PrivateApi(self.client)
        self.cache = BoundedCache()
        self.pager = Pager(self.cache, CursorCodec())
        self.limiter = RateLimiter()
        self.policy = Policy(settings)
        self.library = LibraryService(self.public, self.cache, self.pager, clock)
        self.passes = PassService(self.private, self.cache, self.pager)
        self.guide = GuideService(self.private, self.cache, self.pager)
        self.duplicates = DuplicateService(settings, self.library, self.passes, self.private)
        self.operations = OperationsService(
            settings=settings,
            store=self.store,
            registry=self.registry,
            private_api=self.private,
            passes=self.passes,
            duplicates=self.duplicates,
            library=self.library,
            guide=self.guide,
            policy=self.policy,
            clock=clock,
        )

    # -- lifecycle -----------------------------------------------------------------------

    async def start(self) -> None:
        if self._started:
            return
        if self.store is not None:
            await self.store.open()
            recovered = await self.store.recover_on_start()
            await self.store.purge_audit(self.settings.audit_retention_days)
            await self.store.purge_old_operations(OPERATION_RETENTION_SECONDS)
            if recovered["operations_marked_unknown"]:
                log_event(
                    _log,
                    "recovered_unknown_operations",
                    count=recovered["operations_marked_unknown"],
                )
        await self.client.start()
        await self.registry.refresh()
        await self.refresh_build()
        self._started = True
        log_event(_log, "started", transport=self.settings.transport)

    async def stop(self) -> None:
        if not self._started and self.store is None:
            await self.client.close()
            return
        await self.client.close()
        if self.store is not None:
            await self.store.close()
        self._started = False

    async def __aenter__(self) -> App:
        await self.start()
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.stop()

    @contextlib.asynccontextmanager
    async def verification_client(self) -> AsyncIterator[DvrClient]:
        """Short-lived client allowed to POST the rule-test probe during setup."""
        client = DvrClient(
            self.settings,
            transport=self._transport,
            resolver=self._resolver,
            preview_enabled=lambda: True,
        )
        await client.start()
        try:
            yield client
        finally:
            await client.close()

    async def refresh_build(self, force: bool = False) -> None:
        """Best-effort DVR build detection (evidence H); only when a private profile is set."""
        if self.settings.private_api_profile is None:
            return
        now = time.monotonic()
        if not force and self._build_checked and now - self._build_checked < BUILD_REFRESH_SECONDS:
            return
        self._build_checked = now
        self.registry.detected_build = await self.private.build_string()

    # -- principals ----------------------------------------------------------------------

    def stdio_principal(self) -> Principal:
        try:
            user = self._os_user or getpass.getuser()
        except Exception:
            user = "unknown"
        return stdio_principal(user, self.settings)

    # -- health --------------------------------------------------------------------------

    async def health(self) -> dict[str, Any]:
        reachable = True
        try:
            await self.client.request("jobs.list", deadline_s=5.0, probe=True)
        except ChannelsError:
            reachable = False
        stats = self.client.stats
        last = stats.last_success_epoch
        return {
            "mcp": "ok",
            "dvr_reachable": reachable,
            "dvr_message": (
                "Channels answered."
                if reachable
                else (
                    "Channels did not answer. Confirm the DVR is running and that this computer "
                    "can open its web page. Nothing is stuck. Try again once it answers."
                )
            ),
            "last_successful_read_epoch": int(last) if last else None,
            "capabilities": [
                {"key": c.key, "status": c.status} for c in self.registry.capability_items()
            ],
        }
