"""Principals and authorization policy (DESIGN.md sections 5.3, 8 and 9).

A ``Principal`` is derived from trusted transport context (the OS user for stdio, a validated
access token for HTTP), never from tool arguments. Effective rights are token scopes
intersected with administrator policy.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal

from .config import DESTRUCTIVE_ACTIONS, Action, Settings
from .errors import ChannelsError, ErrorCode
from .logging import pseudonymize

SCOPE_READ = "channels:read"
SCOPE_WRITE = "channels:write"
SCOPE_DESTRUCTIVE = "channels:destructive"
ALL_SCOPES = frozenset({SCOPE_READ, SCOPE_WRITE, SCOPE_DESTRUCTIVE})


@dataclass(frozen=True)
class Principal:
    subject: str
    scopes: frozenset[str]
    transport: Literal["stdio", "http"]

    @property
    def key(self) -> str:
        """Stable principal binding value used in cursors, plans and idempotency keys."""
        return self.subject

    @property
    def pseudonym(self) -> str:
        return pseudonymize(self.subject)


def effective_scopes(token_scopes: Iterable[str], settings: Settings) -> frozenset[str]:
    """Intersect token scopes with administrator policy; write/destructive need read/write."""
    granted = set(token_scopes) & ALL_SCOPES
    if SCOPE_READ not in granted:
        return frozenset()
    if not settings.enable_writes:
        granted.discard(SCOPE_WRITE)
        granted.discard(SCOPE_DESTRUCTIVE)
    if SCOPE_WRITE not in granted or not settings.enable_destructive:
        granted.discard(SCOPE_DESTRUCTIVE)
    return frozenset(granted)


def stdio_principal(os_user: str, settings: Settings) -> Principal:
    scopes = {SCOPE_READ}
    if settings.enable_writes:
        scopes.add(SCOPE_WRITE)
    if settings.enable_destructive:
        scopes.add(SCOPE_DESTRUCTIVE)
    return Principal(f"local:{os_user}", effective_scopes(scopes, settings), "stdio")


class Policy:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    def require_read(self, principal: Principal) -> None:
        if SCOPE_READ not in principal.scopes:
            raise ChannelsError(ErrorCode.FORBIDDEN, "Missing required scope channels:read.")

    def check_execute(self, principal: Principal, action: Action) -> None:
        """Gate order matters: the default deployment must answer WRITE_DISABLED first."""
        s = self._settings
        if not s.enable_writes:
            raise ChannelsError(
                ErrorCode.WRITE_DISABLED,
                "Recording changes are off. Set enable_writes = true in config.local.toml, "
                "list the actions in allowed_actions, then quit the app and open it again. "
                "Searching still works.",
            )
        if SCOPE_READ not in principal.scopes or SCOPE_WRITE not in principal.scopes:
            raise ChannelsError(
                ErrorCode.FORBIDDEN,
                "This connection isn't allowed to change recordings. Searching still works.",
            )
        if action not in s.allowed_actions:
            raise ChannelsError(
                ErrorCode.FORBIDDEN,
                f"{action.value} is not listed in allowed_actions. Add it in the server config "
                "and restart, or choose an action that is already allowed. Nothing was changed.",
                details={"action": action.value},
            )
        if action in DESTRUCTIVE_ACTIONS:
            if not s.enable_destructive:
                raise ChannelsError(
                    ErrorCode.DESTRUCTIVE_DISABLED,
                    "Deleting, cancelling, and trash are off. Set enable_destructive = true "
                    "and include the action in allowed_actions, then restart. Nothing was changed.",
                )
            if SCOPE_DESTRUCTIVE not in principal.scopes:
                raise ChannelsError(
                    ErrorCode.FORBIDDEN,
                    "This connection isn't allowed to delete, cancel, or trash. "
                    "Other recording changes may still work.",
                )
