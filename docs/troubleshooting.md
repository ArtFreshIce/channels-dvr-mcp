# Troubleshooting

## `Configuration error: …`

- Unknown `CHANNELS_*` variable → typo; rename or remove it.
- `allowed_dvr_ips` required → add the DVR IP/CIDR (loopback-only targets are exempt).
- HTTP missing issuer/audience/`public_url` → complete OIDC settings or use stdio.

Run `channels-dvr-mcp check-config`.

## `UPSTREAM_UNAVAILABLE` / health shows DVR unreachable

- Confirm Channels DVR is running and reachable from this host.
- Confirm URL uses the NAS LAN IP from a container (not `127.0.0.1` inside the container unless DVR is sidecared).
- DNS answers must stay inside `allowed_dvr_ips`.

## `UNSUPPORTED_CAPABILITY`

- Private tools need `private_api_profile`.
- Writes need local `verify` plus flags/allowlist (`verify --exercise-create` unlocks the full write set).

## `WRITE_DISABLED` / `FORBIDDEN` / `APPROVAL_REQUIRED`

- Writes default off.
- HTTP tokens need intersecting scopes (`channels:write`, etc.).
- When `require_cli_approval` is true (default), execute needs a consumed-once CLI approval on a
  non-expired plan. When it is false (trusted stdio only), confirm the plan in chat instead.

## `image_requires_recreate` / artwork did not change after update

Channels does not persist pass `Image` on PUT. Use `create_pass` with `image_url`, or follow
`recreate_suggestion` from prepare (`delete_pass` then `create_pass`). Do not treat a 2xx update
as proof that artwork changed.

## `CURSOR_EXPIRED`

Cursors are per-process (HMAC key not persisted) and TTL ~5 minutes. Restart the query without a cursor.

## `OUTCOME_UNKNOWN`

A write was dispatched but the outcome was not proven. **Do not** create again. Inspect `channels_get_operation` and the Channels UI; operator may `resolve` after confirmation.

## Container unhealthy / restart loop

Healthcheck must hit `/healthz` (Compose template does). Do not healthcheck `/readyz` if you want restarts independent of DVR availability.

## MCP client shows no tools / auth failures

- Stdio: ensure the host launches this process and does not wrap stdout. GUI apps often lack your shell `PATH`; set the command to the absolute `uv` from `which uv`. See [clients.md](clients.md).
- A relative `state_dir` (such as `.state`) is resolved from the app's working directory. Set that directory to the clone, or use an absolute `state_dir`.
- HTTP: check bearer token `iss`/`aud`/`exp`/`sub`, Host/Origin allowlists, and that the path is `/mcp`.
