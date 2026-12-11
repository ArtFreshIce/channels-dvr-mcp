# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

Public MCP tool names and input schemas are API contracts. Additive optional
fields may appear in a minor release; renamed tools, changed IDs, newly required
parameters, or changed destructive semantics require a major release after 1.0.

## [Unreleased]

### Added

- The local server runs on Windows, macOS, and Linux. On Windows the state directory gets an owner-only ACL, and the process lock uses LockFileEx.
- Docs state that Windows, macOS, Linux, and a NAS are supported, that the NAS is for web and phone clients, and that daily use has been fully tested on local macOS.

### Changed

- Compose builds a local image. No GHCR image or PyPI package exists for 0.4.0, and the docs say so.
- The container installs dependencies from `uv.lock` with hashes, then the wheel with `--no-deps`.
- Release workflow actions that publish artifacts are pinned to commit SHAs.

## [0.4.0] — 2026-12-10

### Changed

- An unknown write no longer blocks later changes until a terminal `resolve`. The next read or
  change re-checks the DVR, marks the earlier write succeeded or failed, and continues.
- Writes wait up to 60 seconds for Channels to reply. Reads stay at 15 seconds. A pass update
  can reschedule jobs before the HTTP response is sent.
- Setup, health, and write errors say what failed, what still works, and that a later change is
  not blocked. A missing plan for an unknown save is closed as failed instead of freezing updates.
- The published wheel and container image include the `state` package. A `state/` ignore rule had
  been matching that Python package and leaving `channels-dvr-mcp` unable to start.
- Upgrading from 0.3.0 changes the adapter version. Run `channels_setup` again in chat. The
  previous check does not carry over.

### Added

- `channels_setup`: the model welcomes the user and runs the guide/pass check in chat. No terminal
  command and no disposable pass. Write tools still ask how many episodes to keep when the DVR's
  default retention was not observed.
- Client setup guide (`docs/clients.md`) for Cursor, the ChatGPT desktop app, Claude Desktop, and Gemini CLI.
- A copy-paste prompt in the README. An agent installs the server, writes a private config, and registers the local app. Recording changes are confirmed in chat.
- `require_cli_approval` (default `true`). Set `false` with `transport=stdio` to allow execute
  after chat confirmation without a Terminal `approve` step (trusted local operator only).
- Image-on-update helper: `update_pass` with only `patch.image_url` returns
  `status: image_requires_recreate` and a `recreate_suggestion` (delete + create payloads).
  Mixed patches apply non-image fields, ignore artwork on PUT, and attach the same suggestion.

### Changed

- Fake DVR PUT `/dvr/rules/{id}` preserves prior `Image` (create-only artwork, matching live
  Channels behavior).
- Pass `match` patches merge operators instead of replacing the whole criteria block.
- Docs and Cursor agent rules describe chat vs CLI approval and create-only artwork.

## [0.3.0] — 2026-12-10

### Added

- Write actions: `update_pass`, `delete_pass`, `schedule_airing`, `cancel_job`, and
  `trash_recording` (prepare → CLI approve → execute), gated by verification and policy.
- Create-pass gaps: `match.gt` / `match.lt` operators and `image_url`.
- `channels_list_pass_matches` — guide matches for an existing pass via verified rule-test preview.

### Changed

- Adapter / package version `0.3.0` (re-run local `verify --exercise-create` after upgrade;
  create exercise now unlocks the full write capability set for this DVR fingerprint).
- `channels_prepare_change` description covers all implemented actions.

### Notes

- Trash refuses locked or unknown-lock recordings (movies have unknown lock and are refused).
- Verify harness still never deletes; operators remove disposable create-exercise passes in the UI.

## [0.2.0] — 2026-12-10

### Added

- Advanced `create_pass`: match operators `EQ`/`IN`/`NE`/`NI` (allowlisted fields including
  `Cast`, `Summary`, `Title`, `Channel`, `Genres`, `Time`) plus explicit retention/settings
  (`keep_num`, `keep_only`, `limit`, `rerecord`, `priority`, `duplicates`, `paused`).
- `channels_list_passes` surfaces match criteria and retention fields instead of treating
  them as unsupported.

### Changed

- Adapter / package version `0.2.0` (re-run local `verify --exercise-create` after upgrade).
- `series_id` on `create_pass` is optional when `match` is provided; `new_only` still requires
  `series_id`.

### Fixed

- Create-pass postcondition re-read failures no longer leave operations stuck in `executing`
  (which blocked all further writes until restart).
- Transient DNS failures during periodic re-resolve no longer poison the DVR client; only
  allowlist/rebinding violations fail closed.
- Connect failures force a DNS refresh on the next request.
- `trusted_proxies` rejects wildcards (same rule as Host/Origin allowlists).
- Verification `observed_defaults` exposed to MCP are allowlisted to retention-like keys and
  drop path/URL-shaped values.
- `finish_operation` is CAS-guarded so terminal outcomes are not overwritten.
- Approval command text includes `--config <same-config-as-server>` so operators hit the
  same state database as the server.
- Compose image tag aligned to git tags (`v0.1.0`); release workflow drops `:latest`, fails
  closed on PyPI, and attaches an SBOM.

## [0.1.0] — 2026-12-07

### Added

- Independent FastMCP server for Channels DVR (stdio and authenticated Streamable HTTP).
- Read tools: capabilities, health, shows, recordings, jobs, passes, guide search,
  duplicate checks, plan/operation status.
- Write workflow: `channels_prepare_change` / `channels_execute_change` for
  `create_pass`, gated by process flags, scopes, action allowlist, local
  verification records, and out-of-band operator CLI approval.
- Operator CLI: `serve`, `plans`, `show`, `approve`, `reject`, `operations`,
  `resolve`, `verify`, `healthcheck`, `check-config`, `fake-dvr`.
- Network policy: fixed DVR URL, IP allowlist/DNS pinning, route allowlist,
  size/depth limits, circuit breaker, bounded cache and HMAC cursors.
- HTTP auth: OIDC resource-server integration with `StrictJWTVerifier`, Host/Origin
  protection, stateless `/mcp`, `/healthz` and `/readyz`.
- Synthetic fake DVR, contract manifest, unit and integration tests, Docker image
  and Compose template, and user documentation.

### Notes

- Pass update/delete, schedule-one-airing, job cancel, and trash remain unregistered
  (evidence H / unverified).
- No project-verified live Channels DVR build is claimed; operators run
  `channels-dvr-mcp verify` against their own designated test DVR.
