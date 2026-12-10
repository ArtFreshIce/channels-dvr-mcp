# channels-dvr-mcp

Independent, **read-only by default** [Model Context Protocol](https://modelcontextprotocol.io/) server for [Channels DVR](https://getchannels.com/). Search recordings and the guide, inspect jobs and series passes, and plan writes (create/update/delete pass, schedule, cancel, trash) only after explicit operator approval.

This project is **unofficial** and not affiliated with, endorsed by, or supported by Channels, Fancy Bits LLC, Plex, or Synology.

## Feature status

| Capability | Status |
| --- | --- |
| List/search shows, recordings, jobs | Available (documented Channels API) |
| List passes, search guide, duplicate checks | Available (community-evidenced; enable private profile) |
| Preview + create/update/delete pass, schedule, cancel, trash | Available only after local `verify --exercise-create` + write flags + approval (CLI by default; optional chat confirm on trusted stdio) |
| List guide matches for an existing pass | Available after local `verify` (preview) |
| Authenticated Streamable HTTP for NAS | Available |
| Project-verified live DVR builds | None yet — operators attest locally |

## Five-minute local start (stdio + fake DVR)

Requires Python 3.12+ and [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/ArtFreshIce/channels-dvr-mcp.git
cd channels-dvr-mcp
uv sync --frozen

# Terminal 1 — synthetic DVR (no real Channels installation needed)
uv run channels-dvr-mcp fake-dvr --fake-port 18089

# Terminal 2 — MCP over stdio (point your MCP host at this command)
uv run channels-dvr-mcp --config config.example.toml --transport stdio
```

Example Cursor / Claude Desktop style config:

```json
{
  "mcpServers": {
    "channels-dvr": {
      "command": "uv",
      "args": [
        "--directory",
        "/absolute/path/to/channels-dvr-mcp",
        "run",
        "channels-dvr-mcp",
        "--config",
        "/absolute/path/to/channels-dvr-mcp/config.example.toml",
        "--transport",
        "stdio"
      ]
    }
  }
}
```

Against a real DVR, set `dvr_url` and (unless every resolved address is loopback) `allowed_dvr_ips`. See [docs/installation.md](docs/installation.md) and [docs/configuration.md](docs/configuration.md).

## Safety defaults

- Read-only unless `enable_writes` is explicitly true.
- Destructive actions require a separate flag and scope. Default deployments use CLI `approve`;
  trusted local stdio may set `require_cli_approval = false` and confirm in chat.
- Models **cannot** approve plans. With CLI approval, an operator runs
  `channels-dvr-mcp approve <plan_id>` on a TTY.
- Pass artwork (`image_url`) is create-only on Channels; updates explain and suggest recreate.
- Free-text titles/summaries/cast from the DVR are treated as untrusted data.
- Filesystem paths, image URLs, and media URLs from the DVR are never returned to MCP clients.
- The Channels DVR LAN API itself is unauthenticated; firewall port 8089.

## NAS / Docker

See [docs/deployment.md](docs/deployment.md) and `compose.yaml`. Production HTTP mode requires OIDC and TLS in front of `/mcp`.

## Documentation

| Guide | Contents |
| --- | --- |
| [Installation](docs/installation.md) | macOS, Linux, Docker |
| [User guide](docs/user-guide.md) | Typical workflows |
| [Tools reference](docs/tools-reference.md) | Every MCP tool |
| [Configuration](docs/configuration.md) | Settings reference |
| [Security](docs/security.md) | Threat model, auth, verification |
| [Deployment](docs/deployment.md) | Synology / Compose / backup |
| [Compatibility](docs/compatibility.md) | What is verified |
| [API evidence](docs/api-evidence.md) | Endpoint ledger |
| [Troubleshooting](docs/troubleshooting.md) | Common failures |
| [Development](docs/development.md) | Contributing locally |
| [DESIGN.md](DESIGN.md) | Full implementation design |

## License

MIT — see [LICENSE](LICENSE). Third-party notices and credits: [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md), [docs/credits.md](docs/credits.md).

## Known risks

- Community private endpoints may differ across Channels DVR builds.
- There is an unavoidable race with the Channels UI or other API clients during writes.
- Stolen MCP bearer tokens work until expiry/revocation.
- Read access reveals household viewing metadata — restrict who can call the server.

## Contact

Maintainer: [@ArtFreshIce](https://github.com/ArtFreshIce). Security reports: [SECURITY.md](SECURITY.md).
