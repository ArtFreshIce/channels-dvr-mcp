# Connect a local AI app

Local apps start this server themselves and talk to it over **stdio**. Use that for Cursor, the ChatGPT desktop app, Claude Desktop, and Gemini CLI. ChatGPT on the web cannot start a program on your computer; that path is [authenticated HTTP](deployment.md).

## 1. Install

Requires Python 3.12+ and [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/ArtFreshIce/channels-dvr-mcp.git
cd channels-dvr-mcp
uv sync --frozen
uv run channels-dvr-mcp --version
```

## 2. Point it at a DVR

**Real DVR.** Copy the example config to a private file (both names below are gitignored):

```bash
cp config.example.toml config.local.toml
```

Edit `config.local.toml`:

```toml
dvr_url = "http://192.168.x.y:8089"
allowed_dvr_ips = ["192.168.x.y"]
transport = "stdio"

# Absolute path. A relative state_dir follows the app's working directory.
# state_dir = "/absolute/path/to/channels-dvr-mcp/.state"
enable_writes = false
```

```bash
uv run channels-dvr-mcp --config config.local.toml check-config
```

Leave writes off until a search works. Enabling them is covered in the [user guide](user-guide.md).

**No DVR yet.** In one terminal, `uv run channels-dvr-mcp fake-dvr --fake-port 18089`. Point the client at `config.example.toml` instead of `config.local.toml`. The fake DVR must stay running.

## 3. Command every app should run

GUI apps often do not see your shell `PATH`. Use the absolute `uv` from `which uv` (Windows: `where uv`).

| Piece | Value |
| --- | --- |
| Command | `/absolute/path/to/uv` |
| Working directory | `/absolute/path/to/channels-dvr-mcp` |
| Arguments | `--directory`, `<repo>`, `run`, `channels-dvr-mcp`, `--config`, `<repo>/config.local.toml`, `--transport`, `stdio` |

`<repo>` is the clone path. Each argument is a separate entry. Paths may contain spaces; do not add extra quotes inside a single argument.

No environment variables are required. The config file holds the DVR address. Logs go to stderr. The process stays quiet on stdout until the app sends MCP messages.

After the app connects, ask: “Call channels_capabilities, then channels_health.” A healthy read-only server can list shows and recordings. Empty guide results never prove a program will not air; see the [user guide](user-guide.md).

## Cursor

Cursor Settings → **MCP** → add a server, or edit a config file:

- Every project: `~/.cursor/mcp.json`
- This project only: `.cursor/mcp.json` inside the clone (do not commit a config that contains a LAN address you consider private)

```json
{
  "mcpServers": {
    "channels-dvr": {
      "type": "stdio",
      "command": "/absolute/path/to/uv",
      "args": [
        "--directory",
        "/absolute/path/to/channels-dvr-mcp",
        "run",
        "channels-dvr-mcp",
        "--config",
        "/absolute/path/to/channels-dvr-mcp/config.local.toml",
        "--transport",
        "stdio"
      ]
    }
  }
}
```

Save, then enable **channels-dvr** in the MCP server list. In chat, ask for `channels_health`.

## ChatGPT (desktop app)

The Mac and Windows apps can launch a local server. Web and phone chats use a [remote HTTPS plugin](deployment.md) instead, and they do not read this desktop configuration.

1. Open **Settings → MCP servers → Add server**.
2. Fill in the form:

| Field | Value |
| --- | --- |
| Name | `Channels DVR` |
| Type | **STDIO** |
| Command to launch | `/absolute/path/to/uv` |
| Arguments | one per row: `--directory`, `<repo>`, `run`, `channels-dvr-mcp`, `--config`, `<repo>/config.local.toml`, `--transport`, `stdio` |
| Environment variables | leave empty |
| Environment variable passthrough | leave empty |
| Working directory | `<repo>` (required when `state_dir` in the config is relative) |

3. Save, then **Restart** if the dialog offers it.
4. In the composer, type `/mcp` and confirm **Channels DVR** is connected.

The same settings live in `~/.codex/config.toml` and are shared with the Codex CLI:

```toml
[mcp_servers.channels-dvr]
command = "/absolute/path/to/uv"
args = [
  "--directory", "/absolute/path/to/channels-dvr-mcp",
  "run", "channels-dvr-mcp",
  "--config", "/absolute/path/to/channels-dvr-mcp/config.local.toml",
  "--transport", "stdio",
]
cwd = "/absolute/path/to/channels-dvr-mcp"
startup_timeout_sec = 30
```

## Claude Desktop

Claude menu → **Settings → Developer → Edit Config**. That opens:

| OS | File |
| --- | --- |
| macOS | `~/Library/Application Support/Claude/claude_desktop_config.json` |
| Windows | `%APPDATA%\Claude\claude_desktop_config.json` |
| Linux | `~/.config/Claude/claude_desktop_config.json` |

Add the server beside any existing `mcpServers` entries (keep valid JSON):

```json
{
  "mcpServers": {
    "channels-dvr": {
      "command": "/absolute/path/to/uv",
      "args": [
        "--directory",
        "/absolute/path/to/channels-dvr-mcp",
        "run",
        "channels-dvr-mcp",
        "--config",
        "/absolute/path/to/channels-dvr-mcp/config.local.toml",
        "--transport",
        "stdio"
      ]
    }
  }
}
```

Quit Claude completely and reopen it. The server appears under the prompt’s tools menu. Ask for `channels_health`.

Claude Code uses the same command. From a shell:

```bash
claude mcp add --scope user --transport stdio channels-dvr -- \
  /absolute/path/to/uv \
  --directory /absolute/path/to/channels-dvr-mcp \
  run channels-dvr-mcp \
  --config /absolute/path/to/channels-dvr-mcp/config.local.toml \
  --transport stdio
```

## Gemini CLI

The Gemini CLI launches local stdio servers. The Gemini web app does not.

User-wide config is `~/.gemini/settings.json`. Project config is `.gemini/settings.json` in the directory where you run `gemini`. Add:

```json
{
  "mcpServers": {
    "channels-dvr": {
      "command": "/absolute/path/to/uv",
      "args": [
        "--directory",
        "/absolute/path/to/channels-dvr-mcp",
        "run",
        "channels-dvr-mcp",
        "--config",
        "/absolute/path/to/channels-dvr-mcp/config.local.toml",
        "--transport",
        "stdio"
      ],
      "cwd": "/absolute/path/to/channels-dvr-mcp",
      "timeout": 30000
    }
  }
}
```

Or, from a trusted project directory:

```bash
gemini mcp add --scope user channels-dvr /absolute/path/to/uv -- \
  --directory /absolute/path/to/channels-dvr-mcp \
  run channels-dvr-mcp \
  --config /absolute/path/to/channels-dvr-mcp/config.local.toml \
  --transport stdio
```

Start `gemini`, then ask it to call `channels_health`. Leave `trust` unset so tool calls still ask for confirmation. Server reference: [Gemini CLI MCP](https://geminicli.com/docs/tools/mcp-server/).

## If it does not connect

- `command not found` or the server never starts: the app cannot see `uv`. Replace the command with the absolute path from `which uv`.
- `check-config` fails: fix `dvr_url` and `allowed_dvr_ips` before blaming the app. See [troubleshooting](troubleshooting.md).
- Tools are missing: fully quit and reopen the app. A reload of one window is not always enough.
- Writes say approval is required: that is the default. Approve on a terminal with the same `--config`, or set `require_cli_approval = false` only for a trusted local stdio config. See [security](security.md).
