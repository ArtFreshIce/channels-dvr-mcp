# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

Public MCP tool names and input schemas are API contracts. Additive optional
fields may appear in a minor release; renamed tools, changed IDs, newly required
parameters, or changed destructive semantics require a major release after 1.0.

## [Unreleased]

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
