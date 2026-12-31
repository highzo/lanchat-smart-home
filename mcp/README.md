# LANChat Smart Home — MCP server

`server.py` is a standalone [Model Context Protocol](https://modelcontextprotocol.io/)
server over stdio. It needs **Python 3.9+ and nothing else** (standard library only).

```bash
python server.py        # speaks JSON-RPC 2.0 on stdin/stdout; logs go to stderr
```

## Configure a client

Claude Desktop (`claude_desktop_config.json`):

```json
{
  "mcpServers": {
    "lanchat-smart-home": {
      "command": "python",
      "args": ["/absolute/path/to/mcp/server.py"],
      "env": { "LANCHAT_URL": "http://192.168.1.117:8090" }
    }
  }
}
```

Claude Code:

```bash
claude mcp add lanchat-smart-home -- python /absolute/path/to/mcp/server.py
```

Cursor: put the same `mcpServers` object in `.cursor/mcp.json`. Cline / other clients:
choose stdio transport with command `python` and the script path.

## Tools

| Tool | Access | Arguments | Returns |
|---|---|---|---|
| `lan_scan` | read | `timeout?` (0.3–10 s, default 2.5), `hosts?` (IP list) | `{ok, count, devices[], notes?}` |
| `lan_list` | read | `timeout?` (default 1.2) | same as `lan_scan` |
| `lan_status` | read | `device` (name / id / IP), `timeout?` | `{ok, device{..., raw}}` |
| `lan_radar` | read | `device?`, `timeout?` | `{ok, count, devices[]}` |
| `lan_switch` | write | `device`, `action: on\|off\|toggle`, `timeout?` | `{ok, actual_on, commanded_on, warnings[], message, summary}` |
| `lan_wol` | write | `mac`, `ip?`, `port?` | `{ok, mac, sent_to[], note}` |
| `lan_server_info` | read | — | LANChat desktop info, or a hint to set `LANCHAT_URL` |

Device matching accepts an exact name, id or IP, or a unique substring of the name/id.
Ambiguous or unknown names return a tool error that lists the candidates.

## Environment variables

| Variable | Default | Description |
|---|---|---|
| `LANCHAT_URL` | — | Desktop LANChat base URL (`/api/smart/list`, `/api/system`). Optional. |
| `LANCHAT_SMART_UDP_PORT` | `52347` | UDP port for `lanchat.smart` announcements. |
| `LANCHAT_TIMEOUT` | `2.5` | Default scan listen window in seconds. |
| `LANCHAT_UDP_SHARE` | — | `1` = bind UDP with `SO_REUSEADDR` even if the port is busy. |

## Behaviour notes

- **Discovery order**: desktop bridge (if `LANCHAT_URL`) → UDP announcements → explicit
  `hosts` or an HTTP `/24` sweep → `/api/status` probe of each candidate.
- **Polite UDP bind**: if another process (e.g. the LANChat desktop app) already owns
  UDP 52347, the server does not bind and falls back to HTTP probing.
- **Proxy-proof**: HTTP calls use an opener with proxies disabled, so system proxy
  settings never intercept LAN requests.
- **Real state only**: switching returns the board's measured state and `stuck` / `miss`
  warnings; the server never reports success without reading the board's reply.
- **No wiring endpoints**: configuration endpoints such as `/api/relay` or `/api/probe`
  are intentionally not exposed.

## Test

```bash
python tests/test_mcp.py
```

The test starts four simulated boards (normal, radar, stuck, miss) via
`tests/fake_esp32.py`, drives the server over stdio and checks 34 behaviours, including
the optional desktop bridge mode.
