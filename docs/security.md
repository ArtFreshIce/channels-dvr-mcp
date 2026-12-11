# Security

Full threat model: `DESIGN.md` §8–§9. This page is the operator-facing summary.

## Trust boundaries

1. **MCP host / model → this server** — tool calls; free-text DVR metadata is untrusted.
2. **TLS gateway → HTTP transport** — bearer JWT every request; Host/Origin checks.
3. **This server → Channels DVR** — fixed URL, IP allowlist, route allowlist; DVR has no auth on LAN.
4. **Operator → state DB** — CLI approval; OS/admin access is outside the model boundary.

## Hardening checklist

- [ ] DVR port 8089 reachable only from the MCP host / trusted LAN clients
- [ ] MCP HTTP behind TLS; `public_url` matches the external resource
- [ ] OIDC issuer/audience/algorithms configured; no wildcard Host/Origin
- [ ] `enable_writes` false unless needed; `allowed_actions` explicit
- [ ] State volume local (not SMB/NFS). On macOS and Linux the directory is 0700 and the database is 0600. On Windows the directory and database ACL grants only the current user.
- [ ] Container: non-root, read-only root, dropped capabilities, no Docker socket
- [ ] Logs do not include titles, tokens, or paths by default

## Operator verification (`verify`)

Private writes need a **local verification record**, not a config flag. In chat, the model runs `channels_setup`. That checks the guide and passes, records the result, and does not create or delete a pass. The CLI below is the optional terminal form of the same check.

```bash
channels-dvr-mcp --config config.toml verify --series-id <GUIDE_SERIES_ID>
# optional, interactive, disposable create on a TEST DVR only:
channels-dvr-mcp --config config.toml verify --series-id <ID> --exercise-create
```

Checks include read shape validation and a rule-test non-mutation snapshot. Create exercise never
auto-deletes the disposable pass (the harness avoids delete during verify) — remove it in the
Channels UI or with a separate approved `delete_pass` plan.

Capabilities report `verification: "local"` when gated by your record. Project-level
`verified_builds` in the manifest remains empty until maintainers commit sanitized evidence.

## Approval

Default (`require_cli_approval = true`):

```bash
channels-dvr-mcp --config /path/to/same-config.toml plans
channels-dvr-mcp --config /path/to/same-config.toml show <plan_id>
channels-dvr-mcp --config /path/to/same-config.toml approve <plan_id>   # interactive TTY
channels-dvr-mcp --config /path/to/same-config.toml reject <plan_id>
```

Use the **same** config (especially `state_dir` and `dvr_url`) as the running MCP server.
Models cannot approve. Destructive CLI approval requires typing `DELETE <kind> <id>`,
`DELETE pass <id>`, or `CANCEL job <id>` as prompted.

Trusted local stdio may set `require_cli_approval = false` so execute follows an explicit chat
confirmation instead of Terminal approve. That mode is refused for HTTP transport.

## Reporting vulnerabilities

See [SECURITY.md](../SECURITY.md).
