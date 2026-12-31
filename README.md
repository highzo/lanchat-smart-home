# LANChat Smart Home — Agent Skill + MCP server

**Let AI agents discover and control smart-home devices on your local network — safely, with no cloud in the loop.**

[![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-0e8a6e)](https://www.python.org/)
[![Dependencies](https://img.shields.io/badge/dependencies-none-0e8a6e)](#requirements)
[![License: MIT](https://img.shields.io/badge/license-MIT-0e8a6e)](LICENSE)
[![Website](https://img.shields.io/badge/website-jyw.ouraiw.com-0e8a6e)](https://jyw.ouraiw.com/)

This repository is the open-source companion to **LANChat（局域网聊天）** — a no-cloud,
no-signup LAN messaging, AI device-management and remote-control suite for Windows,
Android, iOS and ESP32. It provides:

- **`mcp/server.py`** — a single-file, zero-dependency [Model Context Protocol](https://modelcontextprotocol.io/)
  stdio server. Any MCP client (Claude Desktop, Cursor, Cline, ...) can scan, inspect,
  switch and wake devices on your LAN.
- **`skill/lanchat-smart-home/`** — an Agent Skill with a small CLI (`scripts/lanctl.py`)
  for agents that run shell commands instead of MCP.
- **`tests/`** — end-to-end tests against simulated ESP32 boards, plus a fake device you
  can run without hardware.

---

## 中文说明

### 这是什么

配套 **局域网聊天（LANChat）** 的开源智能体能力包：让 AI 通过本地协议管理 ESP32 继电器插座、人体雷达和局域网电脑。

- **MCP 服务器**（`mcp/server.py`）：单文件、零第三方依赖、Python 3.9+，JSON-RPC 2.0 over stdio。
- **Agent Skill**（`skill/lanchat-smart-home/SKILL.md` + `scripts/lanctl.py`）：给只能执行命令的智能体使用。
- 全程只访问局域网：UDP 52347 广播发现 + 设备本地 HTTP 接口（`/api/status`、`/api/cmd`、`/api/name`），**不经任何云端**。

### 能做什么

| 工具 / 命令 | 作用 | 权限 |
|---|---|---|
| `lan_scan` / `lanctl.py scan` | 发现并探测局域网内的 ESP32 智能设备 | 只读 |
| `lan_list` / `lanctl.py list` | 列出设备与当前状态（含实际通断电） | 只读 |
| `lan_status` / `lanctl.py status "<设备>"` | 单台设备完整状态、告警与原始数据 | 只读 |
| `lan_radar` / `lanctl.py radar` | 人体雷达：有人/没人、距离、移动/静止、帧数 | 只读 |
| `lan_switch` / `lanctl.py switch "<设备>" on\|off\|toggle` | 开 / 关 / 切换继电器，返回实际状态与告警 | 写入 |
| `lan_wol` / `lanctl.py wol <MAC> [--ip IP]` | 发送 Wake-on-LAN 魔术包唤醒局域网电脑 | 写入 |
| `lan_server_info` | 查询电脑端 LANChat 服务信息（可选，需 `LANCHAT_URL`） | 只读 |

**安全要点（写进工具行为里）**

- 只走局域网，没有公网中继；不要把这套接口暴露到互联网。
- 命令结果以板子返回的**实际状态**为准：`actual_on`、`stuck`（命令关但负载仍带电，可能是触点粘连或负载绕过继电器）、`miss`（命令开但没检测到电）。出现告警时，工具会明确返回 `warnings` 与说明，不做“假装成功”。
- 继电器输出侧可能为 220V：本工具不提供接线/调试接口（`/api/relay`、`/api/probe` 等），也不建议非专业人员改动强电。
- 不确定是哪个设备时，工具会报错并列出候选，不会瞎猜乱切。

### MCP 快速接入

```json
{
  "mcpServers": {
    "lanchat-smart-home": {
      "command": "python",
      "args": ["/path/to/lanchat-smart-home/mcp/server.py"],
      "env": {
        "LANCHAT_URL": "http://192.168.1.117:8090"
      }
    }
  }
}
```

- `LANCHAT_URL` 可选：填了就用电脑端 LANChat 服务的设备表与诊断；不填则直接与设备通信。
- 端口被电脑端 LANChat 占用时，MCP 服务器会自动退回 HTTP 探测，不抢广播端口。
- 详细配置（Claude Desktop / Claude Code / Cursor / Cline）见 [`skill/lanchat-smart-home/references/mcp-setup.md`](skill/lanchat-smart-home/references/mcp-setup.md)。

### Skill 快速使用

把 `skill/lanchat-smart-home` 放进你的 skills 目录即可；也可以直接运行 CLI：

```bash
python skill/lanchat-smart-home/scripts/lanctl.py scan --timeout 3
python skill/lanchat-smart-home/scripts/lanctl.py status "客厅插座"
python skill/lanchat-smart-home/scripts/lanctl.py switch "客厅插座" on
python skill/lanchat-smart-home/scripts/lanctl.py radar
python skill/lanchat-smart-home/scripts/lanctl.py wol AA:BB:CC:DD:EE:FF --ip 192.168.1.50
```

加 `--json` 输出机器可读 JSON。环境变量：`LANCHAT_URL`、`LANCHAT_SMART_UDP_PORT`（默认 52347）、`LANCHAT_UDP_SHARE=1`。

### 没有硬件也能试

```bash
# 终端 1：模拟一块带反馈脚的插座（UDP 广播到 52347，HTTP 在 18081）
python tests/fake_esp32.py --name "living-room" --port 18081 --udp-port 52347

# 终端 2：扫描 / 查询 / 开关
python skill/lanchat-smart-home/scripts/lanctl.py status "living-room"
python skill/lanchat-smart-home/scripts/lanctl.py switch "living-room" on
```

模拟器支持 `--mode normal|stuck|miss`、`--radar --presence --dist 120`，可复现“命令关但仍有电”“命令开但没电”等现场。

### 运行测试

```bash
python tests/test_mcp.py      # 34 项：握手、工具列表、扫描、开关、告警、雷达、WOL、桥接模式
python tests/test_lanctl.py   # 11 项：CLI 子进程端到端
```

### 协议摘要

```text
UDP 52347（每 3 秒）: {"proto":"lanchat.smart","id":"esp32-<mac>","name":"…","ctrl":80,
  "caps":["switch","presence"],"state":true,"cmd":true,"fb":true,"stuck":false,
  "miss":false,"presence":false,"radar":true,"dist":0,"frames":120,"ip":"…","ver":"3.8"}

HTTP（设备 80 端口）:
  GET /api/cmd?action=on|off|toggle|status
  GET /api/status
  GET /api/name            （?set=新名字 可改名，工具不会主动调用）
```

字段与调试接口详见 [`skill/lanchat-smart-home/references/protocol.md`](skill/lanchat-smart-home/references/protocol.md)。

### 环境要求

Python 3.9+，无第三方依赖（只用标准库）。Windows / macOS / Linux 均可。

### 相关链接

- 官网与安全架构说明：<https://jyw.ouraiw.com/>
- 软件下载（Windows / Android）：<https://www.ouraiw.com/app#/pages/detail/detail?id=6ae9ce16383a59a0a7d4f6c7>
- 联系方式：<mark@highzo.com>

---

## English

### What this is

Open-source agent tooling for **LANChat**, a no-cloud LAN messaging, AI device-management
and remote-control suite. It lets AI agents manage ESP32 relay sockets, mmWave presence
radars and LAN PCs through LANChat's local protocol.

- **MCP server** (`mcp/server.py`): single file, zero third-party dependencies,
  Python 3.9+, JSON-RPC 2.0 over stdio.
- **Agent Skill** (`skill/lanchat-smart-home/`): `SKILL.md` plus a standalone CLI.
- **LAN only**: UDP 52347 discovery + local HTTP (`/api/status`, `/api/cmd`, `/api/name`).
  No cloud, no accounts.

### Tools

| Tool / command | Purpose | Access |
|---|---|---|
| `lan_scan` / `lanctl.py scan` | Discover and probe ESP32 smart devices on the LAN | read |
| `lan_list` / `lanctl.py list` | List devices with current state (real power state included) | read |
| `lan_status` / `lanctl.py status "<device>"` | Full status, warnings and raw payload for one device | read |
| `lan_radar` / `lanctl.py radar` | Radar presence, distance, moving/static, frame count | read |
| `lan_switch` / `lanctl.py switch "<device>" on\|off\|toggle` | Switch the relay; returns actual state + warnings | write |
| `lan_wol` / `lanctl.py wol <MAC> [--ip IP]` | Wake a LAN PC with a Wake-on-LAN magic packet | write |
| `lan_server_info` | Optional desktop LANChat service info (`LANCHAT_URL`) | read |

### Safety by design

- **LAN only** — no public relay; never expose device endpoints to the internet.
- **Trust the board, not the command** — every switch returns `actual_on`, `stuck`
  ("commanded OFF but the load still has power": welded relay or load wired around it)
  and `miss` ("commanded ON but no power detected"). Warnings are surfaced explicitly.
- **No wiring/debug endpoints** are exposed by the tools (`/api/relay`, `/api/probe`, ...).
  Relay outputs may switch 220 V; leave mains work to a qualified person.
- **No guessing** — ambiguous or unknown device names produce an error listing the
  candidates instead of toggling the wrong thing.

### MCP configuration

```json
{
  "mcpServers": {
    "lanchat-smart-home": {
      "command": "python",
      "args": ["/path/to/lanchat-smart-home/mcp/server.py"],
      "env": { "LANCHAT_URL": "http://192.168.1.117:8090" }
    }
  }
}
```

`LANCHAT_URL` is optional (it reuses the desktop app's device table and diagnostics).
See [`skill/lanchat-smart-home/references/mcp-setup.md`](skill/lanchat-smart-home/references/mcp-setup.md)
for Claude Desktop, Claude Code, Cursor and Cline. When the desktop app already owns
UDP 52347 the server backs off and uses HTTP probing instead of stealing announcements.

### Try it without hardware

```bash
python tests/fake_esp32.py --name "living-room" --port 18081 --udp-port 52347
python skill/lanchat-smart-home/scripts/lanctl.py status "living-room"
python skill/lanchat-smart-home/scripts/lanctl.py switch "living-room" on
```

The simulator supports `--mode normal|stuck|miss` and `--radar --presence --dist 120` to
reproduce real-world power faults.

### Tests

```bash
python tests/test_mcp.py      # 34 checks: handshake, tools, scan, switch, warnings, radar, WOL, bridge mode
python tests/test_lanctl.py   # 11 checks: CLI subprocess end-to-end
```

### Requirements

Python 3.9+, standard library only. Works on Windows, macOS and Linux.

---

## Repository layout

```text
mcp/server.py                         MCP stdio server (the only file an MCP client needs)
skill/lanchat-smart-home/SKILL.md     Agent Skill definition
skill/lanchat-smart-home/scripts/lanctl.py
skill/lanchat-smart-home/references/  protocol.md, mcp-setup.md
tests/fake_esp32.py                   simulated board + fake LANChat bridge
tests/test_mcp.py, test_lanctl.py     end-to-end tests
```

## Security

Please read the safety rules in [`SKILL.md`](skill/lanchat-smart-home/SKILL.md) before
wiring anything. This tooling is meant for trusted home / office LANs. Report issues via
GitHub issues; for security reports email <mark@highzo.com>.

## License

[MIT](LICENSE) © 2026 浙江嗨佐科技有限公司 (Zhejiang Haizuo Technology Co., Ltd.)
