# Credits

## This project

Copyright (c) 2026 Art Thomas and contributors. MIT License.

## Architectural inspiration

A targeted review of the popular dedicated Plex MCP
[vladimir-tutin/plex-mcp-server](https://github.com/vladimir-tutin/plex-mcp-server)
at commit `c28e2610c6dcdfcd454efab5394248a1a275cc73` informed several design
choices (module separation, typed filters/paging, JWT test fixtures, MIT
licensing hygiene). Reviewed files included the entry point, `modules/library.py`,
`modules/auth.py`, `modules/media.py`, OAuth tests, and `LICENSE`.

**No source was copied.** See `DESIGN.md` §2 and `THIRD_PARTY_NOTICES.md`.

## Channels DVR

Channels DVR and its API are products of Fancy Bits LLC / getchannels.com.
Community forum posts cited in the manifest are attributed via their URLs.

## Dependencies

Runtime and tooling credits belong to their respective authors; see
`THIRD_PARTY_NOTICES.md` and `uv.lock`.
