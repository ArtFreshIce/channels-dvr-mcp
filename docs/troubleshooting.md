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
- Writes need local `verify` plus flags/allowlist.
- Unregistered actions (trash, cancel, …) always return this until implemented.

## `WRITE_DISABLED` / `FORBIDDEN` / `APPROVAL_REQUIRED`

- Writes default off.
- HTTP tokens need intersecting scopes (`channels:write`, etc.).
- Execute requires a consumed-once CLI approval on a non-expired plan.

## `CURSOR_EXPIRED`

Cursors are per-process (HMAC key not persisted) and TTL ~5 minutes. Restart the query without a cursor.

## `OUTCOME_UNKNOWN`

A write was dispatched but the outcome was not proven. **Do not** create again. Inspect `channels_get_operation` and the Channels UI; operator may `resolve` after confirmation.

## Container unhealthy / restart loop

Healthcheck must hit `/healthz` (Compose template does). Do not healthcheck `/readyz` if you want restarts independent of DVR availability.

## MCP client shows no tools / auth failures

- Stdio: ensure the host launches this process and does not wrap stdout.
- HTTP: check bearer token `iss`/`aud`/`exp`/`sub`, Host/Origin allowlists, and that the path is `/mcp`.
