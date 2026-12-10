"""Shared tool runner: auth, scope, rate limit, deadline, envelope, logging, error mapping.

No tool function builds its own result. Everything flows through ``run_tool`` so that error
text, redaction, size caps and logging behave identically for every tool.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any

from fastmcp.server.dependencies import get_access_token
from fastmcp.tools import ToolResult
from pydantic import BaseModel, TypeAdapter

from ..app import App
from ..cursors import PageResult
from ..envelope import (
    build_meta,
    error_result,
    new_request_id,
    success_result,
)
from ..errors import ChannelsError, ErrorCode
from ..logging import LOGGER_NAME, log_event
from ..models.domain import ErrorBody, Meta
from ..policy import Principal, effective_scopes

_log = logging.getLogger(LOGGER_NAME)

MAX_RESULT_BYTES = 256 * 1024
ORDINARY_DEADLINE = 30.0
GUIDE_DEADLINE = 60.0
SETUP_DEADLINE = 150.0

Handler = Callable[[Principal], Awaitable[tuple[Any, Meta]]]


def resolve_principal(app: App) -> Principal:
    """Derive the caller from trusted transport context, never from tool arguments."""
    if app.settings.transport == "stdio":
        return app.stdio_principal()
    token = get_access_token()
    if token is None:
        raise ChannelsError(ErrorCode.UNAUTHENTICATED, "Authentication required.")
    subject = token.claims.get("sub") or token.subject
    if not isinstance(subject, str) or not subject:
        raise ChannelsError(ErrorCode.UNAUTHENTICATED, "Token has no subject.")
    return Principal(
        subject=f"oidc:{subject}",
        scopes=effective_scopes(token.scopes or [], app.settings),
        transport="http",
    )


async def run_tool(
    app: App,
    tool: str,
    handler: Handler,
    *,
    rate_class: str = "read",
    deadline: float = ORDINARY_DEADLINE,
) -> ToolResult:
    request_id = new_request_id()
    started = time.monotonic()
    principal_pseudonym: str | None = None
    try:
        principal = resolve_principal(app)
        principal_pseudonym = principal.pseudonym
        app.policy.require_read(principal)
        _rate_limit(app, principal, rate_class)
        try:
            async with asyncio.timeout(deadline):
                data, meta = await handler(principal)
        except TimeoutError:
            raise _deadline_error(tool) from None
        result = success_result(tool, request_id, data, meta)
        _enforce_size(result)
    except ChannelsError as exc:
        _log_outcome(tool, request_id, principal_pseudonym, started, "error", exc.code.value)
        return error_result(request_id, exc)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        log_event(
            _log,
            "tool_internal_error",
            tool=tool,
            request_id=request_id,
            reason=type(exc).__name__,
        )
        return error_result(
            request_id,
            ChannelsError(
                ErrorCode.INTERNAL_ERROR,
                "Something unexpected went wrong. Nothing further was changed. Try again. "
                "The request id is included with this error.",
                retryable=False,
            ),
        )
    _log_outcome(tool, request_id, principal_pseudonym, started, "ok", None)
    return result


def _deadline_error(tool: str) -> ChannelsError:
    if tool == "channels_setup":
        return ChannelsError(
            ErrorCode.UPSTREAM_UNAVAILABLE,
            "The setup check took too long waiting for the guide. Nothing was recorded or "
            "deleted, and the server is not stuck. Ask me to try again. Searching recordings "
            "still works when Channels is up.",
            retryable=True,
        )
    if tool == "channels_execute_change":
        return ChannelsError(
            ErrorCode.OUTCOME_UNKNOWN,
            "The save took too long to confirm. Do not send it again. Call "
            "channels_get_operation if you have an operation id; otherwise look at passes and "
            "jobs before preparing again. A later change can proceed once any unfinished save "
            "has been re-read.",
            retryable=False,
        )
    return ChannelsError(
        ErrorCode.UPSTREAM_UNAVAILABLE,
        "That request took too long. Try a smaller search, or try again. Nothing was changed.",
        retryable=True,
    )


def _rate_limit(app: App, principal: Principal, rate_class: str) -> None:
    s = app.settings
    if rate_class == "execute":
        app.limiter.check(
            principal.key, "execute", s.execute_rate_per_minute, min(s.execute_rate_per_minute, 3)
        )
    else:
        app.limiter.check(principal.key, "read", s.read_rate_per_minute, s.read_burst)


def _enforce_size(result: ToolResult) -> None:
    structured = result.structured_content
    if structured is not None and len(json.dumps(structured)) > MAX_RESULT_BYTES:
        raise ChannelsError(
            ErrorCode.RESULT_TOO_LARGE,
            "The result exceeds the 256 KiB limit; narrow the query or reduce limit.",
        )


def _log_outcome(
    tool: str,
    request_id: str,
    principal: str | None,
    started: float,
    outcome: str,
    code: str | None,
) -> None:
    log_event(
        _log,
        "tool_call",
        tool=tool,
        request_id=request_id,
        principal=principal,
        duration_ms=int((time.monotonic() - started) * 1000),
        outcome=outcome,
        error_code=code,
    )


def page_payload(page: PageResult) -> tuple[dict[str, Any], Meta]:
    """Convert a snapshot page into ``(data, meta)`` for the success envelope."""
    meta = build_meta(
        complete=page.meta.complete,
        coverage_start=page.meta.coverage_start,
        coverage_end=page.meta.coverage_end,
        warnings=page.meta.warnings,
        as_of=page.meta.as_of,
    )
    data = {
        "items": [item.model_dump(mode="json") for item in page.items],
        "next_cursor": page.next_cursor,
    }
    return data, meta


def envelope_schema(data_type: Any) -> dict[str, Any]:
    """Output schema for a tool: success or error envelope with a typed ``data`` member."""
    ref = "#/properties/data/$defs/{model}"
    data_schema = TypeAdapter(data_type).json_schema(ref_template=ref)
    meta_schema = TypeAdapter(Meta).json_schema(ref_template="#/properties/meta/$defs/{model}")
    error_schema = TypeAdapter(ErrorBody).json_schema(
        ref_template="#/properties/error/$defs/{model}"
    )
    return {
        "type": "object",
        "properties": {
            "schema_version": {"type": "string"},
            "request_id": {"type": "string"},
            "data": data_schema,
            "meta": meta_schema,
            "error": error_schema,
        },
        "required": ["schema_version", "request_id"],
    }


class _AnyObject(BaseModel):
    model_config = {"extra": "allow"}


GENERIC_OBJECT = dict[str, Any]
