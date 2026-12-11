# Installation

A new install is the prompt in the [README](../README.md#get-started): paste it into Cursor, ChatGPT, Claude, or Gemini. The steps on this page are the same work, done by hand. Per-app settings: [clients.md](clients.md).

## Requirements

The server is meant to run on **Windows, macOS, and Linux**, with the chat app launching it on that same computer, and as a **Linux amd64** container on a NAS. The NAS path is for the ChatGPT website, phone apps, and other clients that cannot start a program on your computer. Daily use has been fully tested with the local server on a Mac. Windows, Linux, and the NAS container are supported and have had less hands-on use.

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

## PyPI

`channels-dvr-mcp` is not on PyPI. The 0.4.0 release job stopped before the publish step. Use the clone above.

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

`compose.yaml` expects the local tag `channels-dvr-mcp:local`. Full NAS steps: [deployment.md](deployment.md). No GHCR image has been published.

## MCP host wiring

The server speaks **stdio** by default. Local apps launch:

```text
uv --directory /path/to/channels-dvr-mcp run channels-dvr-mcp --config /path/to/config.toml --transport stdio
```

Paste-in steps for Cursor, the ChatGPT desktop app, Claude Desktop, and Gemini CLI: [clients.md](clients.md).

No banners are written to stdout. Logs go to stderr. ChatGPT on the web needs [HTTP mode](deployment.md) instead of this command.
