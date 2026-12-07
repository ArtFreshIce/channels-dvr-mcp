"""Structured, redacting logging. Logs go to stderr only (stdout is the stdio MCP channel).

Only an allowlist of field names may be logged. Titles, searches, raw rules, paths and tokens
are never accepted as fields; ``sanitize_log`` neutralizes CR/LF and terminal escapes.
"""

from __future__ import annotations

import hashlib
import logging
import sys
from typing import Any

from .text import sanitize_log

LOGGER_NAME = "channels_dvr_mcp"

ALLOWED_FIELDS = frozenset(
    {
        "request_id",
        "tool",
        "action",
        "principal",
        "duration_ms",
        "outcome",
        "error_code",
        "endpoint",
        "status",
        "attempt",
        "count",
        "reason",
        "plan_id",
        "operation_id",
        "state",
        "transport",
        "version",
        "capability",
    }
)

_PREFIX = "channels-dvr-mcp:principal:"


def pseudonymize(subject: str) -> str:
    """Stable, non-reversible-in-practice identifier for logs (not a security boundary)."""
    return hashlib.sha256((_PREFIX + subject).encode()).hexdigest()[:12]


class _SafeFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        record.msg = sanitize_log(record.getMessage(), 2000)
        record.args = None
        base = super().format(record)
        # Exception text can embed upstream data; log only the class name.
        if record.exc_info and record.exc_info[0] is not None:
            base += f" exc={record.exc_info[0].__name__}"
        return base.split("\nTraceback", 1)[0]


def configure_logging(level: str = "INFO") -> logging.Logger:
    logger = logging.getLogger(LOGGER_NAME)
    logger.handlers.clear()
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(
        _SafeFormatter("%(asctime)s %(levelname)s %(name)s %(message)s", "%Y-%m-%dT%H:%M:%S%z")
    )
    logger.addHandler(handler)
    logger.setLevel(level.upper())
    logger.propagate = False
    return logger


def log_event(logger: logging.Logger, event: str, **fields: Any) -> None:
    """Log ``event`` with allowlisted ``fields``; unknown fields are dropped, not logged."""
    parts = [sanitize_log(event, 64)]
    for key, value in fields.items():
        if key in ALLOWED_FIELDS and value is not None:
            parts.append(f"{key}={sanitize_log(value)}")
    logger.info(" ".join(parts))
