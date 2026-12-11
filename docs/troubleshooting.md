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

## The first check didn't finish

`channels_setup` returns `needs_config` or `failed` with a `message`. That message is the reason: a missing config line, a DVR that did not answer, or a guide with no series. Searching recordings still works when the DVR is up. Nothing was recorded or deleted, and later checks are not blocked. Fix what the message names, quit the app completely if the config changed, and ask again in a new chat.

## `UNSUPPORTED_CAPABILITY`

- Private tools need `private_api_profile`.
- Writes and pass previews need `channels_setup` from chat, plus the write flags and allowlist. The optional CLI `verify --exercise-create` only captures default retention by creating a disposable pass.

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

A write was sent, and the server could not yet prove what Channels did. The model calls `channels_get_operation`. That re-read marks the change succeeded when it is visible and failed when it is absent, and later changes can proceed. Leave the same change unsent. A pass update can take up to 60 seconds while Channels rebuilds jobs; reads still time out at 15 seconds. The CLI `resolve` command is only for a re-read that cannot reach the DVR.

## Container unhealthy / restart loop

Healthcheck must hit `/healthz` (Compose template does). Do not healthcheck `/readyz` if you want restarts independent of DVR availability.

## MCP client shows no tools / auth failures

- Stdio: ensure the host launches this process and does not wrap stdout. GUI apps often lack your shell `PATH`; set the command to the absolute `uv` from `which uv` (Windows: `where.exe uv`). A host update can drop that PATH even when `uv` works in a terminal. `spawn uv ENOENT` means the command is the bare name `uv`. See [clients.md](clients.md).
- A relative `state_dir` (such as `.state`) is resolved from the app's working directory. Set that directory to the clone, or use an absolute `state_dir`.
- Startup says another Channels server is already using this state directory: a second app (for example ChatGPT while Cursor is connected) cannot share that folder. Quit the other app, or give this one its own absolute `state_dir`.
- HTTP: check bearer token `iss`/`aud`/`exp`/`sub`, Host/Origin allowlists, and that the path is `/mcp`.
