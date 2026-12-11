# Deployment (NAS / Docker)

Run the server here when the chat client cannot launch a program on your computer. That is the ChatGPT website, phone apps, and any other remote client. The server stays up on the NAS while that computer is off. Channels DVR continues to own media and scheduling.

Target profile: Linux **amd64** container on a Synology DS918+ (or similar). This path is supported. Daily use has been fully tested with the local server on a Mac, so treat the first NAS install as something you check yourself.

## Prerequisites

- DSM with Container Manager / Docker and Compose support
- Free memory for a ~256 MiB capped container (DVR transcoding has priority)
- Local folder for `state/` owned for UID/GID **10001**
- TLS reverse proxy terminating HTTPS to `127.0.0.1:8101`
- OIDC provider issuing tokens with audience `channels-dvr-mcp` (or your configured audience) and scopes `channels:read` (and `channels:write` only if needed)

## Compose

1. Copy `compose.yaml` and create `config.toml` + `state/`.
2. Set `dvr_url` to the **NAS LAN address** of Channels DVR (not container localhost).
3. Set `allowed_dvr_ips` accordingly.
4. Complete HTTP/OIDC settings (`public_url`, issuer, audience, hosts/origins).
5. Keep writes disabled until verification.
6. `docker build -t channels-dvr-mcp:local .`, then `docker compose up -d` (or Container Manager equivalent). `compose.yaml` uses that local tag. No GHCR image has been published, so do not point Compose at `ghcr.io/artfreshice/channels-dvr-mcp` until a release publishes one and you pin its digest.

Healthcheck uses `channels-dvr-mcp healthcheck --local` → `/healthz` so a down DVR does not restart-loop the container.

## Network

- Publish MCP only on loopback or an isolated bridge behind the proxy.
- Do **not** use host networking by default.
- Do **not** publish or port-forward DVR `:8089` as part of this setup.
- Apply DSM firewall rules for both services.

## Backup and restore

- Back up `config.toml` and the state volume via NAS tools.
- After restore: treat pending plans/approvals as invalid; keep operation history for reconciliation.
- Upgrades: pin image digests, disable writes, verify reads, re-run `channels_setup` if the DVR build changed, then re-enable writes deliberately.
- Never downgrade the SQLite schema blindly — restore a matching image + state pair.

## Release checklist (maintainers)

- [ ] CI green on tag
- [ ] Wheel/sdist + amd64 image published (`ghcr.io/.../channels-dvr-mcp:vX.Y.Z`, no `:latest`)
- [ ] SBOM (`dist/sbom.cdx.json`) + SHA256SUMS + image provenance attached
- [ ] PyPI publish succeeded (release job fails closed if it does not)
- [ ] Clean install smoke from published artifacts
- [ ] Native DS918+ smoke (operator hardware)
- [ ] Compatibility matrix updated honestly
- [ ] Compose template digest/tag updated to the published release

## Rollback

Roll back the image tag/digest and a compatible state backup together. If the database `user_version` is newer than the rolled-back binary supports, restore the older state backup instead of forcing open.
