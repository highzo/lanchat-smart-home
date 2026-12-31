---
name: lanchat-smart-home
description: Control smart-home devices on the local network through LANChat's open protocol — turn ESP32 relay sockets and lights on/off, verify the real powered state (stuck/miss diagnostics from an optocoupler feedback input), read mmWave radar presence/distance, and wake LAN PCs with Wake-on-LAN. Use when the user asks to switch a local socket, light, plug or relay, check whether a device is actually powered, ask if someone is in a room (radar sensor), or boot a computer on their LAN. Everything stays on the local network; no cloud account is involved.
---

# LANChat Smart Home (LAN devices)

Control ESP32 relay sockets, presence radars and LAN PCs locally through the LANChat
protocol: UDP 52347 announcements + `GET /api/cmd?action=on|off|toggle|status`.

No third-party dependencies. Python 3.9+.

## When to use this skill

- Turn a smart socket / light / relay on, off or toggle it (`switch`).
- Check whether a device is **really** powered (`status` → `actual_on`, `stuck`, `miss`).
- Ask whether a room is occupied and how far away someone is (`radar`).
- Wake a computer on the same LAN (`wol`).
- Discover which smart devices are on the LAN (`scan` / `list`).

Do **not** use it for internet-of-things cloud devices (Tuya, Mi Home) that are not
running the LANChat firmware, or for anything outside the local network.

## Quick start

Run the bundled CLI from this skill folder (replace `<device>` with the name, id or IP):

```bash
python scripts/lanctl.py scan                       # find devices on the LAN
python scripts/lanctl.py status "living-room"       # full state + warnings
python scripts/lanctl.py switch "living-room" on    # on | off | toggle
python scripts/lanctl.py radar                      # presence on all radar devices
python scripts/lanctl.py wol AA:BB:CC:DD:EE:FF --ip 192.168.1.50
```

Add `--json` to any command for machine-readable output. If `python` is not the right
interpreter, use `python3`.

Useful options / environment variables:

| Variable / flag | Meaning |
|---|---|
| `LANCHAT_URL` | Desktop LANChat service, e.g. `http://192.168.1.117:8090`. Reuses its device list and discovery diagnostics. |
| `LANCHAT_SMART_UDP_PORT` | Discovery UDP port (default `52347`). |
| `--hosts 192.168.1.50,192.168.1.51` | Probe specific IPs directly when broadcasts are blocked. |
| `LANCHAT_UDP_SHARE=1` | Add `SO_REUSEADDR` when binding the UDP port (only if no other listener owns it). |

## Safety rules (follow these)

1. **Local network only.** Never expose device endpoints to the internet; this skill talks
   to plain HTTP on the LAN by design.
2. **Verify, don't assume.** After `switch`, always read `actual_on` and `warnings`. Trust
   `stuck` ("commanded OFF but load still powered") and `miss` ("commanded ON but no
   power") over the command itself; if either is true, tell the user plainly what it means.
3. **Confirm before switching** when the target is ambiguous, when several devices share a
   similar name, or when the user did not clearly name the device. Switching lights or
   sockets the user explicitly asked for does not need extra confirmation.
4. **Never** suggest wiring changes, bypassing a relay, or touching mains. Relay outputs
   may switch 220 V. If a board reports `stuck`/`miss` or `relay_ok=false`, recommend an
   electrician or low-voltage testing — do not tell the user to "just rewire it".
5. **Prefer one clear action.** Do not batch random toggles; one request → one switch call
   → one verification.
6. If the user asks about people at home, answer from radar `presence`/`distance_cm` only;
   never infer occupancy from other data.

## Workflow

1. **Find the target.** Run `scan` (or `list`). Match by `name`, `id` or `ip`. If the
   request is fuzzy (e.g. "the light"), list matching online devices and ask which one.
2. **Read state first** (`status <device>`) if you need to know the current state or
   explain a problem.
3. **Act** with `switch <device> on|off|toggle`.
4. **Verify**: the command response already contains `actual_on`, `commanded_on` and
   `warnings`; include the outcome in your reply ("turned on, confirmed powered").
5. **Report anomalies** with their meaning:
   - `stuck` → relay contact may be welded, or the load is wired around the relay.
   - `miss` → load not connected / not powered / relay not switching.
   - `relay_ok=false` → relay pin is not driving as expected.

## Output fields you will see (JSON)

| Field | Meaning |
|---|---|
| `actual_on` | Real powered state reported by the board (feedback input if fitted, else relay pin). |
| `commanded_on` | The state the last command asked for (`cmd`). |
| `feedback_installed` | Whether the board has a 220 V optocoupler feedback input (`fb`). |
| `stuck` / `miss` | Power mismatch warnings (only possible with feedback). |
| `presence`, `distance_cm`, `moving_cm`, `static_cm`, `frames` | Radar data (LD2410 / LD2450). `radar_active` means the radar is producing frames. |
| `capabilities` | E.g. `["switch"]`, `["switch","presence"]`. |

## Troubleshooting

- **No devices found** — the board may be powered off, on another Wi-Fi, or UDP broadcast
  is blocked. Try `scan --hosts <ip>` with the device IP, or a longer `--timeout 6`.
- **`udp port busy` in stderr** — another LANChat instance already listens on 52347; the
  CLI falls back to HTTP probing, or set `LANCHAT_URL` to that instance.
- **Device offline** — check `scan`; if it is listed offline, ask the user to power-cycle
  it or check Wi-Fi.
- **Rules for AI permission** — the same device list/actions are exposed to MCP clients
  through `mcp/server.py` (see `references/mcp-setup.md`); behaviour and safety rules are
  identical.

## Files

- `scripts/lanctl.py` — the CLI (scan / list / status / switch / radar / wol).
- `references/protocol.md` — UDP announcement and HTTP API details.
- `references/mcp-setup.md` — MCP server configuration for Claude Desktop, Cursor, etc.
