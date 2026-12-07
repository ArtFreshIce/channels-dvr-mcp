# Third-party notices

This project is original work under the MIT License (see `LICENSE`).

## Architectural inspiration (no copied source)

Architectural ideas were informed by a review of
[vladimir-tutin/plex-mcp-server](https://github.com/vladimir-tutin/plex-mcp-server)
at commit `c28e2610c6dcdfcd454efab5394248a1a275cc73` (MIT License,
Copyright 2025–2026 Vladimir Tutin). Reviewed paths are listed in
`docs/credits.md`. **No source code was copied** from that repository into this
project. If any file is later adapted from third-party MIT-licensed source, its
copyright and notice will be retained here and in the affected files.

## Runtime and build dependencies

Exact versions are pinned in `uv.lock`. Major direct dependencies:

| Package | License (as commonly published) | Role |
| --- | --- | --- |
| fastmcp | Apache-2.0 | MCP server framework |
| mcp | MIT | MCP protocol types/SDK (transitive via fastmcp) |
| pydantic / pydantic-settings | MIT | Settings and schemas |
| httpx | BSD-3-Clause | Async HTTP client to Channels DVR |
| aiosqlite | MIT | Async SQLite state store |
| uvicorn / starlette | BSD-3-Clause | HTTP ASGI serving (via FastMCP) |
| tzdata | Apache-2.0 | IANA time zone data |

Dev/test tools (pytest, hypothesis, ruff, mypy, respx, pip-audit, etc.) are not
required at runtime. Regenerate a full SBOM from the lockfile in the release
workflow; do not treat this table as exhaustive legal advice.

## Trademarks

“Channels”, “Channels DVR”, “Plex”, “Synology”, and related names are trademarks
of their respective owners. Use here is for interoperability identification only
and does not imply endorsement.
