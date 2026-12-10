# channels-dvr-mcp

Independent, **read-only by default** [Model Context Protocol](https://modelcontextprotocol.io/) server for [Channels DVR](https://getchannels.com/). Search recordings and the guide, inspect jobs and series passes, and plan writes (create/update/delete pass, schedule, cancel, trash) only after explicit operator approval.

This project is **unofficial** and not affiliated with, endorsed by, or supported by Channels, Fancy Bits LLC, Plex, or Synology.

## Get started

You need [uv](https://docs.astral.sh/uv/) and the LAN address of your Channels DVR (`http://192.168.x.y:8089`). Paste this into Cursor, the ChatGPT desktop app, Claude, or Gemini. That agent installs the server, writes a private config, and connects the app you are using.

```text
Set up the Channels DVR MCP server on this computer so I can use it from this chat.

Install uv if it is missing: https://docs.astral.sh/uv/getting-started/installation/
Clone https://github.com/ArtFreshIce/channels-dvr-mcp if there is no local clone. If a clone already exists, use it. In that directory run: uv sync --frozen
Then read docs/clients.md in that clone and follow the section for this app. If I name a different app, use that section instead.

Ask me for my Channels address if you do not already know it. It looks like http://192.168.x.y:8089. Do not guess. Do not commit that address, and do not expose port 8089 to the internet.

Write config.local.toml in the clone (that name is gitignored):

dvr_url = "http://THE_ADDRESS:8089"
allowed_dvr_ips = ["THE_IP"]
transport = "stdio"
private_api_profile = "community-2026-12"
state_dir = "/absolute/path/to/the/clone/.state"
enable_writes = true
enable_destructive = false
require_cli_approval = false
allowed_actions = ["create_pass", "update_pass", "schedule_airing"]

Use the absolute state_dir. If I only want to search, set enable_writes = false and omit the write settings. Leave deletes off unless I ask; then set enable_destructive = true and add delete_pass, cancel_job, and trash_recording to allowed_actions.

Run: uv run channels-dvr-mcp --config config.local.toml check-config
Fix anything it reports.

Register the server with the absolute path to uv. GUI apps do not see a shell PATH. Working directory is the clone. Arguments, each separate: --directory, <clone>, run, channels-dvr-mcp, --config, <clone>/config.local.toml, --transport, stdio
A second app on this computer needs its own config file and its own absolute state_dir, for example <clone>/.state/chatgpt. One state directory serves one process.

Do not commit config or state files. If you cannot edit the app’s settings, print the filled-in values from docs/clients.md for me to paste.

Then tell me to quit the app completely, open a new chat, and say hi. The server runs channels_setup in that chat. I confirm recording changes there. I do not use a terminal.
```

Recording changes wait in the chat for your yes. A save can take up to a minute while Channels rebuilds the schedule. If a result comes back unknown, ask the model to check that operation. Leave the same change unsent.

Manual steps and per-app settings are in [docs/clients.md](docs/clients.md). No Channels box yet: [try the fake DVR](#try-it-without-a-dvr).

## Feature status

| Capability | Status |
| --- | --- |
| List/search shows, recordings, jobs | Available (documented Channels API) |
| List passes, search guide, duplicate checks | Available (community-evidenced; enable private profile) |
| Preview + create/update/delete pass, schedule, cancel, trash | Available after `channels_setup`. The getting-started config confirms changes in chat |
| List guide matches for an existing pass | Available after `channels_setup` (preview) |
| Authenticated Streamable HTTP for NAS | Available |
| Project-verified live DVR builds | None yet — operators attest locally |

## Try it without a DVR

Requires Python 3.12+ and [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/ArtFreshIce/channels-dvr-mcp.git
cd channels-dvr-mcp
uv sync --frozen

# Terminal 1 — synthetic DVR
uv run channels-dvr-mcp fake-dvr --fake-port 18089

# Terminal 2 — MCP over stdio (point your MCP host at this command)
uv run channels-dvr-mcp --config config.example.toml --transport stdio
```

Ready-to-paste app configs: [docs/clients.md](docs/clients.md). Settings reference: [docs/configuration.md](docs/configuration.md).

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
| [Local apps](docs/clients.md) | Cursor, ChatGPT, Claude, Gemini CLI |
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
