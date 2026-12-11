# Compatibility matrix

Honest status as of **0.4.0**.

| Surface | Evidence | Synthetic fake DVR | Project-verified live build | Locally verifiable |
| --- | --- | --- | --- | --- |
| `/api/v1/shows|episodes|movies|jobs` | D (vendor docs) | Yes | No | Yes |
| `/dvr/rules`, `/dvr/programs` | C | Yes (fake shapes) | No | Yes (`channels_setup` or `verify`) |
| `/devices/ANY/guide` | C | Yes | No | Yes |
| `POST /dvr/rules/test` | C | Yes | No | Yes (non-mutation check / pass matches) |
| `POST /dvr/rules/new` | C | Yes | No | Yes (`channels_setup`; optional `--exercise-create`) |
| `PUT/DELETE /dvr/rules/{id}` | C | Yes | No | Yes (`channels_setup`) |
| `POST /dvr/jobs/new`, `DELETE /dvr/jobs/{id}` | C | Yes | No | Yes (`channels_setup`) |
| `DELETE /dvr/files/{id}` (trash) | C | Yes | No | Yes (`channels_setup`; refuse locked) |
| `GET /status` build string | H | Optional | No | Best-effort only |

## How to read this

- **Synthetic**: CI and the bundled `fake-dvr` exercise adapters with sanitized fixtures.
- **Project-verified**: a maintainer-committed manifest entry with build id, capture date, and fixture hash. **None yet.**
- **Locally verified**: `channels_setup` in chat, or the operator `verify` command, records a check for **your** DVR only. Chat setup does not create a pass.

A Channels DVR upgrade can invalidate that record when a build string is known and changes. Public reads continue when shapes still validate; private writes stay off until the next `channels_setup`.

## Where it runs

The server is meant to run locally on Windows, macOS, and Linux, and as a Linux amd64 container on a NAS. The NAS is how web and phone clients reach it, because those clients cannot start a program on your computer. Daily use has been fully tested with the local server on a Mac. Windows, Linux, and the NAS container are supported and have had less hands-on use.

## Client / protocol

- MCP over stdio and Streamable HTTP (`/mcp`), FastMCP 4.x, stateless HTTP mode.
- Authorization baseline recorded in HTTP integration tests; see `DESIGN.md` §9.2.
- Python 3.12 and 3.13.
