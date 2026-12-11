# Connect a local AI app

Desktop and CLI apps on **Windows, macOS, and Linux** start this server themselves and talk to it over **stdio**. Use that for Cursor, the ChatGPT desktop app, Claude Desktop, and Gemini CLI. The ChatGPT website and phone apps cannot start a program on your computer. For those, run the server on a NAS and connect over [authenticated HTTPS](deployment.md). Daily use has been fully tested with the local server on a Mac. Windows, Linux, and the NAS container are supported and have had less hands-on use.

The shortest path is the prompt in the [README](../README.md#get-started). Paste it into the app you want to use. The steps below are what that prompt follows.

## 1. Install

Requires Python 3.12+ and [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/ArtFreshIce/channels-dvr-mcp.git
cd channels-dvr-mcp
uv sync --frozen
uv run channels-dvr-mcp --version
```

## 2. Point it at a DVR

**Real DVR.** Copy the example config to `config.local.toml` (gitignored):

```bash
cp config.example.toml config.local.toml
```

Edit `config.local.toml`. This turns on guide search and recording changes, and confirms those changes in chat. Deletes stay off.

```toml
dvr_url = "http://192.168.x.y:8089"
allowed_dvr_ips = ["192.168.x.y"]
transport = "stdio"
private_api_profile = "community-2026-12"
# Absolute path on this computer.
# macOS or Linux: /Users/NAME/channels-dvr-mcp/.state
# Windows: C:/Users/NAME/channels-dvr-mcp/.state
state_dir = "/absolute/path/to/channels-dvr-mcp/.state"
enable_writes = true
enable_destructive = false
require_cli_approval = false
allowed_actions = ["create_pass", "update_pass", "schedule_airing"]
```

`state_dir` must be absolute. A relative path follows the app's working directory, which GUI apps do not set the way a shell does. On Windows, `C:/Users/NAME/channels-dvr-mcp/.state` is a valid absolute path; forward slashes are fine in this file.

To search only, set `enable_writes = false` and remove `require_cli_approval`, `allowed_actions`, and `state_dir`. To allow delete, cancel, and trash later, set `enable_destructive = true` and add `delete_pass`, `cancel_job`, and `trash_recording` to `allowed_actions`.

```bash
uv run channels-dvr-mcp --config config.local.toml check-config
```

A second app needs its own file, for example `config.chatgpt.toml`, with `state_dir` set to a different absolute directory such as `<clone>/.state/chatgpt`. Point that app's `--config` argument at the copy. One state directory serves one process.

**No DVR yet.** In one terminal, `uv run channels-dvr-mcp fake-dvr --fake-port 18089`. Point the client at `config.example.toml` instead of `config.local.toml`. The fake DVR must stay running.

## 3. Command every app should run

GUI apps often do not see your shell `PATH`. Use the absolute `uv` for this computer: `which uv` on macOS or Linux, `where.exe uv` on Windows (that path ends in `uv.exe`). In PowerShell, `where` is not the path command. A bare command of `uv` can work until the app updates, then fail with `spawn uv ENOENT`.

| Piece | macOS and Linux | Windows |
| --- | --- | --- |
| Command | absolute path from `which uv` | absolute `uv.exe` from `where.exe uv` |
| Working directory | absolute clone path | absolute clone path, `C:/...` form is fine |
| Arguments | `--directory`, `<repo>`, `run`, `channels-dvr-mcp`, `--config`, `<repo>/config.local.toml`, `--transport`, `stdio` | the same arguments, with those Windows paths |

`<repo>` is the clone path. Each argument is a separate entry. Paths may contain spaces; do not add extra quotes inside a single argument. The JSON and TOML samples below use `/absolute/path/to/...` as a placeholder. Substitute the absolute path from this table. On Windows, forward slashes work in JSON and TOML.

No environment variables are required. The config file holds the DVR address. Logs go to stderr. The process stays quiet on stdout until the app sends MCP messages.

Quit the app completely and reopen it, then start a new chat and say hi. The model calls `channels_setup`. That check runs inside the chat. It does not record or delete anything. A healthy server can then list shows and recordings. Empty guide results never prove a program will not air; see the [user guide](user-guide.md).

A recording change can take up to a minute while Channels rebuilds the schedule. If the result is unknown, ask the model to check that operation. Leave the same change unsent.

## Cursor

Cursor Settings → **MCP** → add a server, or edit a config file:

- Every project: `~/.cursor/mcp.json` on macOS and Linux, `%USERPROFILE%\.cursor\mcp.json` on Windows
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
| Environment variables | leave empty when `--config` already points at this app's file |
| Environment variable passthrough | leave empty |
| Working directory | `<repo>` |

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

- `command not found` or the server never starts: the app cannot see `uv`. Replace the command with the absolute path from `which uv` (Windows: `where.exe uv`).
- `check-config` fails: fix `dvr_url` and `allowed_dvr_ips` before blaming the app. See [troubleshooting](troubleshooting.md).
- Startup says another Channels server is already using this state directory: quit the other app, or give this one a config whose `state_dir` is a different absolute path. One folder serves one process.
- Tools are missing: fully quit and reopen the app. A reload of one window is not always enough.
- Writes say approval is required: that is the default. Approve on a terminal with the same `--config`, or set `require_cli_approval = false` only for a trusted local stdio config. See [security](security.md).
