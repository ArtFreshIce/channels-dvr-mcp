# Compatibility matrix

Honest status as of **0.1.0**.

| Surface | Evidence | Synthetic fake DVR | Project-verified live build | Locally verifiable |
| --- | --- | --- | --- | --- |
| `/api/v1/shows|episodes|movies|jobs` | D (vendor docs) | Yes | No | Yes |
| `/dvr/rules`, `/dvr/programs` | C | Yes (fake shapes) | No | Yes (`verify`) |
| `/devices/ANY/guide` | C | Yes | No | Yes |
| `POST /dvr/rules/test` | C | Yes | No | Yes (non-mutation check) |
| `POST /dvr/rules/new` | C | Yes | No | Yes (`--exercise-create`) |
| Pass update/delete, cancel, trash, schedule-one | H / unverified | N/A | No | No — unregistered |
| `GET /status` build string | H | Optional | No | Best-effort only |

## How to read this

- **Synthetic**: CI and the bundled `fake-dvr` exercise adapters with sanitized fixtures.
- **Project-verified**: a maintainer-committed manifest entry with build id, capture date, and fixture hash. **None yet.**
- **Locally verified**: your operator `verify` record unlocks writes for **your** DVR fingerprint only.

A Channels DVR upgrade can invalidate local verification when a build string is known and changes. Public reads continue when shapes still validate; private writes stay off until you re-verify.

## Client / protocol

- MCP over stdio and Streamable HTTP (`/mcp`), FastMCP 4.x, stateless HTTP mode.
- Authorization baseline recorded in HTTP integration tests; see `DESIGN.md` §9.2.
- Python 3.12 and 3.13.
