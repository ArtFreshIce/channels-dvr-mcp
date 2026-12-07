"""Common success/error envelopes and their short text rendering (DESIGN.md sections 5.1, 7.3)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from fastmcp.tools import ToolResult
from mcp_types import TextContent
from pydantic import BaseModel

from .errors import ChannelsError
from .models.domain import SCHEMA_VERSION, ErrorBody, Meta

MAX_TEXT_LINES = 25
MAX_TEXT_CHARS = 8000


def new_request_id() -> str:
    return str(uuid.uuid4())


def now_rfc3339() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def build_meta(
    *,
    complete: bool = True,
    stale: bool = False,
    coverage_start: str | None = None,
    coverage_end: str | None = None,
    warnings: list[str] | None = None,
    as_of: str | None = None,
) -> Meta:
    return Meta(
        as_of=as_of or now_rfc3339(),
        stale=stale,
        complete=complete,
        coverage_start=coverage_start,
        coverage_end=coverage_end,
        warnings=list(warnings or []),
    )


def _plain(data: Any) -> Any:
    if isinstance(data, BaseModel):
        return data.model_dump(mode="json")
    if isinstance(data, list):
        return [_plain(d) for d in data]
    if isinstance(data, dict):
        return {k: _plain(v) for k, v in data.items()}
    return data


def _label(item: Any) -> str:
    if not isinstance(item, dict):
        return str(item)[:120]
    primary = item.get("title") or item.get("name") or item.get("id") or item.get("airing_ref")
    extra = item.get("episode_title") or item.get("start_at") or item.get("kind") or ""
    ident = item.get("id") or item.get("airing_ref")
    parts = [str(primary) if primary is not None else "(unnamed)"]
    if extra and extra != primary:
        parts.append(str(extra))
    if ident and ident != primary:
        parts.append(f"[{ident}]")
    return " - ".join(parts)[:200]


def render_text(tool: str, data: Any, meta: Meta | None) -> str:
    """Short human-readable rendering generated from the same structured object."""
    plain = _plain(data)
    lines: list[str] = []
    if isinstance(plain, dict) and isinstance(plain.get("items"), list):
        items = plain["items"]
        more = " (more available: pass next_cursor)" if plain.get("next_cursor") else ""
        lines.append(f"{tool}: {len(items)} item(s){more}")
        lines.extend(f"- {_label(i)}" for i in items[:MAX_TEXT_LINES])
        if len(items) > MAX_TEXT_LINES:
            lines.append(f"... {len(items) - MAX_TEXT_LINES} more in structured content")
    elif isinstance(plain, dict):
        lines.append(f"{tool}:")
        for key, value in list(plain.items())[:12]:
            if isinstance(value, str | int | float | bool) or value is None:
                lines.append(f"  {key}: {value}")
            elif isinstance(value, list):
                lines.append(f"  {key}: {len(value)} item(s)")
            else:
                lines.append(f"  {key}: (object)")
    else:
        lines.append(f"{tool}: {plain}")
    if meta is not None:
        if not meta.complete:
            lines.append("NOTE: results may be incomplete (see meta.warnings).")
        for warning in meta.warnings[:5]:
            lines.append(f"warning: {warning}")
    return "\n".join(lines)[:MAX_TEXT_CHARS]


def success_result(tool: str, request_id: str, data: Any, meta: Meta) -> ToolResult:
    envelope = {
        "schema_version": SCHEMA_VERSION,
        "request_id": request_id,
        "data": _plain(data),
        "meta": meta.model_dump(mode="json"),
    }
    return ToolResult(
        content=[TextContent(type="text", text=render_text(tool, data, meta))],
        structured_content=envelope,
    )


def error_result(request_id: str, error: ChannelsError) -> ToolResult:
    body = ErrorBody(**error.to_dict()).model_dump(mode="json")
    envelope = {"schema_version": SCHEMA_VERSION, "request_id": request_id, "error": body}
    hint = ""
    retry_after = error.details.get("retry_after_seconds")
    if retry_after:
        hint = f" Retry after {retry_after}s."
    text = f"Error {error.code.value}: {error.message}{hint} (request {request_id})"
    return ToolResult(
        content=[TextContent(type="text", text=text)],
        structured_content=envelope,
        is_error=True,
    )
