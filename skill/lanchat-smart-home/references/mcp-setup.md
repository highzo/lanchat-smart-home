# Connecting the MCP server

`mcp/server.py` is a zero-dependency MCP stdio server (Python 3.9+). It exposes the same
capabilities as the Skill as MCP tools:

| Tool | Access | Purpose |
|---|---|---|
| `lan_scan` | read | Discover/probe ESP32 smart devices (UDP 52347 + HTTP fallback). |
| `lan_list` | read | List devices and current state. |
| `lan_status` | read | Full status + warnings for one device. |
| `lan_radar` | read | Presence, distance, target state. |
| `lan_switch` | write | Relay on / off / toggle, returns actual state + warnings. |
| `lan_wol` | write | Send a Wake-on-LAN magic packet. |
| `lan_server_info` | read | Optional desktop LANChat service info (`LANCHAT_URL`). |

## Claude Desktop / Claude Code

`claude_desktop_config.json` (Windows: `%APPDATA%\Claude\claude_desktop_config.json`,
macOS: `~/Library/Application Support/Claude/claude_desktop_config.json`):

```json
{
  "mcpServers": {
    "lanchat-smart-home": {
      "command": "python",
      "args": ["C:/tools/lanchat-smart-home/mcp/server.py"],
      "env": {
        "LANCHAT_URL": "http://192.168.1.117:8090"
      }
    }
  }
}
```

- `LANCHAT_URL` is optional: set it to a running desktop LANChat service to reuse its
  device list and discovery diagnostics; omit it to talk to devices directly.
- On macOS/Linux use `python3` if `python` is not available.
- Claude Code: `claude mcp add lanchat-smart-home -- python /path/to/mcp/server.py`

## Cursor

`.cursor/mcp.json` (project) or `~/.cursor/mcp.json` (global):

```json
{
  "mcpServers": {
    "lanchat-smart-home": {
      "command": "python",
      "args": ["/absolute/path/to/lanchat-smart-home/mcp/server.py"]
    }
  }
}
```

## Cline / other MCP clients

Pick "stdio" transport, command `python`, argument = absolute path to `mcp/server.py`.
Environment variables (all optional):

| Variable | Default | Meaning |
|---|---|---|
| `LANCHAT_URL` | unset | Desktop LANChat base URL, e.g. `http://192.168.1.117:8090`. |
| `LANCHAT_SMART_UDP_PORT` | `52347` | UDP port for device announcements. |
| `LANCHAT_TIMEOUT` | `2.5` | Default `lan_scan` listen time in seconds. |
| `LANCHAT_UDP_SHARE` | unset | Set to `1` to add `SO_REUSEADDR` when the UDP port is busy. |

## Notes

- The server binds UDP 52347 only if it is free; when LANChat already owns the port it
  backs off and uses HTTP probing so it never steals the desktop app's announcements.
- HTTP requests ignore system proxy variables, so corporate proxies do not break LAN calls.
- If devices are on a different subnet or broadcasts are blocked, call `lan_scan` with
  `"hosts": ["192.168.1.50", "192.168.1.51"]`.
