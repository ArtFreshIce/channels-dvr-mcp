# Installation

A new install is the prompt in the [README](../README.md#get-started): paste it into Cursor, ChatGPT, Claude, or Gemini. The steps on this page are the same work, done by hand. Per-app settings: [clients.md](clients.md).

## Requirements

- Python **3.12** or **3.13** (3.12 is the baseline)
- [uv](https://docs.astral.sh/uv/) recommended for installs and the lockfile
- Network reachability to your Channels DVR (typically `http://<nas-ip>:8089`) **or** the bundled fake DVR for demos
- For HTTP/NAS mode: an OIDC provider, TLS termination, and a local state volume

## Install from a clone (recommended while pre-1.0)

```bash
git clone https://github.com/ArtFreshIce/channels-dvr-mcp.git
cd channels-dvr-mcp
uv sync --frozen
uv run channels-dvr-mcp --version
```

## Install from PyPI (when published)

```bash
uv tool install channels-dvr-mcp
# or: pip install channels-dvr-mcp
```

Until the first PyPI release, use the clone workflow above.

## Quick verification with the fake DVR

```bash
uv run channels-dvr-mcp fake-dvr --fake-port 18089
# elsewhere:
uv run channels-dvr-mcp --config config.example.toml check-config
uv run channels-dvr-mcp --config config.example.toml --transport stdio
```

## Pointing at a real Channels DVR

1. Copy `config.example.toml` to `config.local.toml` (gitignored).
2. Set `dvr_url`, `allowed_dvr_ips`, `private_api_profile`, and an absolute `state_dir` as in [clients.md](clients.md).
3. Run `uv run channels-dvr-mcp --config config.local.toml check-config`.
4. Launch with `--transport stdio` from your MCP host.

Do **not** forward DVR port 8089 to the public internet.

## Docker

Build locally:

```bash
docker build -t channels-dvr-mcp:local .
```

Or use the Compose template in `compose.yaml` after replacing the image tag and mounting your config. Full NAS steps: [deployment.md](deployment.md).

## MCP host wiring

The server speaks **stdio** by default. Local apps launch:

```text
uv --directory /path/to/channels-dvr-mcp run channels-dvr-mcp --config /path/to/config.toml --transport stdio
```

Paste-in steps for Cursor, the ChatGPT desktop app, Claude Desktop, and Gemini CLI: [clients.md](clients.md).

No banners are written to stdout. Logs go to stderr. ChatGPT on the web needs [HTTP mode](deployment.md) instead of this command.
