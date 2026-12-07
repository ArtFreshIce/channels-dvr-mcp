"""Application error taxonomy (DESIGN.md section 7.3).

Errors carry a stable code, a safe message and optional bounded details. They never carry
upstream response bodies, stack traces, tokens or filesystem paths.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any


class ErrorCode(StrEnum):
    INVALID_ARGUMENT = "INVALID_ARGUMENT"
    UNAUTHENTICATED = "UNAUTHENTICATED"
    FORBIDDEN = "FORBIDDEN"
    WRITE_DISABLED = "WRITE_DISABLED"
    DESTRUCTIVE_DISABLED = "DESTRUCTIVE_DISABLED"
    APPROVAL_REQUIRED = "APPROVAL_REQUIRED"
    PLAN_EXPIRED = "PLAN_EXPIRED"
    STALE_PLAN = "STALE_PLAN"
    DUPLICATE_FOUND = "DUPLICATE_FOUND"
    UNSUPPORTED_CAPABILITY = "UNSUPPORTED_CAPABILITY"
    UPSTREAM_UNAVAILABLE = "UPSTREAM_UNAVAILABLE"
    UPSTREAM_PROTOCOL_ERROR = "UPSTREAM_PROTOCOL_ERROR"
    UPSTREAM_SCHEMA_CHANGED = "UPSTREAM_SCHEMA_CHANGED"
    NOT_FOUND = "NOT_FOUND"
    RATE_LIMITED = "RATE_LIMITED"
    RESULT_TOO_LARGE = "RESULT_TOO_LARGE"
    CURSOR_EXPIRED = "CURSOR_EXPIRED"
    IDEMPOTENCY_CONFLICT = "IDEMPOTENCY_CONFLICT"
    OUTCOME_UNKNOWN = "OUTCOME_UNKNOWN"
    INTERNAL_ERROR = "INTERNAL_ERROR"


_RETRYABLE = frozenset(
    {
        ErrorCode.UPSTREAM_UNAVAILABLE,
        ErrorCode.RATE_LIMITED,
    }
)


class ChannelsError(Exception):
    """An error that is safe to show to an MCP client."""

    def __init__(
        self,
        code: ErrorCode,
        message: str,
        *,
        retryable: bool | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = code in _RETRYABLE if retryable is None else retryable
        self.details: dict[str, Any] = details or {}

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code.value,
            "message": self.message,
            "retryable": self.retryable,
            "details": self.details,
        }


class OutcomeUnknownError(ChannelsError):
    """A write was (possibly) dispatched and its outcome could not be established."""

    def __init__(self, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(ErrorCode.OUTCOME_UNKNOWN, message, retryable=False, details=details)


class ConfigError(Exception):
    """Invalid administrator configuration. Messages never echo configuration values."""
