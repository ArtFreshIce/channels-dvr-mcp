# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

Public MCP tool names and input schemas are API contracts. Additive optional
fields may appear in a minor release; renamed tools, changed IDs, newly required
parameters, or changed destructive semantics require a major release after 1.0.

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
