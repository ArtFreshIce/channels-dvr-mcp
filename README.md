# channels-dvr-mcp

Ask Cursor, the ChatGPT desktop app, Claude, or Gemini about your [Channels DVR](https://getchannels.com/). It searches what you have recorded, checks the guide and your series passes, and sets a recording after you confirm the plan in chat.

This project is unofficial and is not affiliated with, endorsed by, or supported by Channels, Fancy Bits LLC, Plex, or Synology.

## What you can ask

Once the first chat has checked your DVR, try:

- Find the documentary I recorded about national parks.
- What's scheduled tonight, and did any recording fail?
- Is this show on in the next few days, and do I already have it?
- Record new episodes of this show and keep the last five.
- Add 15 minutes after the game so it doesn't get cut off.

You stay in the app you already use. The server is meant to run on Windows, macOS, and Linux, on the same computer as a desktop chat app, and to talk to Channels on your home network. Run it on a NAS when the chat is in a browser or on a phone, or when that computer is off. Those clients cannot start a program themselves, so they connect to the NAS over authenticated HTTPS. The first check looks at the guide and your passes. It does not record or delete anything.

Daily use has been fully tested with the server running locally on a Mac. Windows, Linux, and the NAS container are supported and have had less hands-on use.

A recording or pass change shows you the plan first. Nothing is saved until you say yes. Deletes, cancellations, and Trash stay off until you ask for them. A save can take up to a minute while Channels rebuilds the schedule. If a result comes back unknown, ask it to check that operation and leave the same change unsent.

## Get started

Channels needs to be running on your network. Its address looks like `http://192.168.x.y:8089`.

1. Paste the prompt below into Cursor, ChatGPT on Mac or Windows, Claude, or Gemini CLI.
2. Give that address when the agent asks.
3. Quit the app completely, open a new chat, and say hi.

The agent installs the server, stores the address in a private file, and connects the app. The new chat runs the check. Then ask one of the questions above.

Use the ChatGPT desktop app for this prompt. The website and the phone app cannot start a program on your computer. For those, run the server on a NAS and connect over [authenticated HTTPS](docs/deployment.md).

```text
Set up the Channels DVR MCP server on this computer so I can use it from this chat.

Install uv if it is missing: https://docs.astral.sh/uv/getting-started/installation/
Install Git if it is missing, then clone https://github.com/ArtFreshIce/channels-dvr-mcp if there is no local clone. If a clone already exists, use it. In that directory run: uv sync --frozen
Then read docs/clients.md in that clone and follow the section for this app. If I name a different app, use that section instead.

Ask me for my Channels address if you do not already know it. It looks like http://192.168.x.y:8089. Do not guess. Do not commit that address, and do not expose port 8089 to the internet.

Write config.local.toml in the clone (that name is gitignored):

dvr_url = "http://THE_ADDRESS:8089"
allowed_dvr_ips = ["THE_IP"]
transport = "stdio"
private_api_profile = "community-2026-12"
state_dir = "ABSOLUTE_PATH_TO_THE_CLONE/.state"
enable_writes = true
enable_destructive = false
require_cli_approval = false
allowed_actions = ["create_pass", "update_pass", "schedule_airing"]

state_dir must be an absolute path on this computer. On macOS or Linux that looks like /Users/NAME/channels-dvr-mcp/.state. On Windows it looks like C:/Users/NAME/channels-dvr-mcp/.state. Forward slashes are fine on Windows. If I only want to search, set enable_writes = false and omit the write settings. Leave deletes off unless I ask; then set enable_destructive = true and add delete_pass, cancel_job, and trash_recording to allowed_actions.

Run: uv run channels-dvr-mcp --config config.local.toml check-config
Fix anything it reports.

Register the server with the absolute path to the uv program. On macOS or Linux run `which uv`. On Windows run `where.exe uv` and use the path that ends in uv.exe. Do not register the bare name uv. GUI apps do not see a shell PATH, and `spawn uv ENOENT` means the bare name was used. Working directory is the clone. Arguments, each separate: --directory, <clone>, run, channels-dvr-mcp, --config, <clone>/config.local.toml, --transport, stdio
Use this computer's absolute paths in those arguments. On Windows, forward slashes are fine. Do not leave a placeholder such as /absolute/path/to/uv in the app config.
A second app on this computer needs its own config file and its own absolute state_dir, for example <clone>/.state/chatgpt. One state directory serves one process.

Do not commit config or state files. If you cannot edit the app’s settings, print the filled-in values from docs/clients.md for me to paste.

Then tell me to quit the app completely, open a new chat, and say hi. The server runs channels_setup in that chat. I confirm recording changes there. I do not use a terminal.
```

Prefer to connect it yourself: [docs/clients.md](docs/clients.md). No Channels box yet: [try a stand-in DVR](#try-it-without-a-dvr).

## Feature status

The prompt turns on guide search and recording changes, and each change waits for a yes in chat. Guide and pass tools use a community-documented Channels API. The first chat checks your own DVR before those changes are allowed.

| Capability | Status |
| --- | --- |
| List/search shows, recordings, jobs | Available (documented Channels API) |
| List passes, search guide, duplicate checks | Available (community-evidenced; enable private profile) |
| Preview + create/update/delete pass, schedule, cancel, trash | Available after `channels_setup`. The getting-started config confirms changes in chat |
| List guide matches for an existing pass | Available after `channels_setup` (preview) |
| Web and phone clients via a NAS | Supported over authenticated HTTPS. The fully tested setup is the local server on a Mac |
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

Run the server on the NAS for the ChatGPT website, phone apps, and any other client that cannot launch a program on your computer. It stays available while that computer is off. Production HTTP mode requires OIDC and TLS in front of `/mcp`. Steps: [docs/deployment.md](docs/deployment.md) and `compose.yaml`. This container is supported. Daily use has been fully tested with the local server on a Mac.

## Documentation

| Guide | Contents |
| --- | --- |
| [Installation](docs/installation.md) | Windows, macOS, Linux, Docker |
| [Local apps](docs/clients.md) | Cursor, ChatGPT, Claude, Gemini CLI |
| [User guide](docs/user-guide.md) | Typical workflows |
| [Tools reference](docs/tools-reference.md) | Every MCP tool |
| [Configuration](docs/configuration.md) | Settings reference |
| [Security](docs/security.md) | Threat model, auth, verification |
| [Deployment](docs/deployment.md) | NAS for web and phone clients |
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
