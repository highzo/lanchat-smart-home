# LANChat smart-device protocol (v3.8 firmware)

ESP32-C3 and ESP32-S3 boards share one firmware. They announce themselves on the LAN
and expose a small HTTP API. No cloud, no pairing.

## 1. Discovery — UDP 52347

Every 3 seconds each board broadcasts JSON (to `255.255.255.255:52347` and the subnet
broadcast) in this shape:

```json
{
  "proto": "lanchat.smart",
  "id": "esp32-a1b2c3d4e5f6",
  "name": "living-room",
  "kind": "esp",
  "ctrl": 80,
  "caps": ["switch", "presence"],
  "state": true,
  "cmd": true,
  "fb": true,
  "stuck": false,
  "miss": false,
  "presence": false,
  "radar": true,
  "csi": false,
  "dist": 0,
  "target": 0,
  "moving": 0,
  "static": 0,
  "frames": 120,
  "ip": "192.168.1.50",
  "ver": "3.8"
}
```

Field notes:

- `state` is the **actual** powered state (`on` in `/api/status`). `cmd` is the
  commanded state.
- `fb` is true when an optocoupler feedback pin is configured; only then can `stuck` /
  `miss` be true.
- `presence` is true when the mmWave radar (`radar: true`, `frames > 0`) or CSI reports
  someone. `dist` / `moving` / `static` are centimetres.
- `ctrl` is the HTTP port (always 80 on current firmware).

`id` is `esp32-` + the 12 lowercase hex digits of the Wi-Fi MAC address.

## 2. HTTP API (port 80, local network only)

All responses are UTF-8 JSON. Clients may send `X-Lanchat: 1` (LANChat does).

### `GET /api/cmd?action=on|off|toggle|status`

Switch the relay and return the resulting state. With a feedback pin the board waits up
to ~200 ms for the load side to settle before answering.

```json
{
  "ok": true,
  "on": true,
  "cmd": true,
  "actual": true,
  "stuck": false,
  "miss": false,
  "presence": false,
  "name": "living-room",
  "msg": "living-room 已打开（没人）"
}
```

`on` / `actual` are the real powered state. `stuck` = commanded off but the load still
has power (welded contact or load wired around the relay). `miss` = commanded on but no
power detected at the load.

### `GET /api/status`

Full state snapshot:

| Field | Meaning |
|---|---|
| `on`, `actual` | Real powered state. |
| `cmd` | Commanded relay state. |
| `stuck`, `miss` | Power mismatch flags (feedback installed only). |
| `relay_ok` | Relay GPIO drives as expected. |
| `fb`, `fb_pin`, `fb_low`, `fb_lv` | Feedback input configuration and raw level. |
| `presence`, `state` | Someone present (`target` state: 0 none, 1 moving, 2 still, 3 both). |
| `radar`, `frames`, `dist`, `moving`, `static` | Radar health and distances in cm. |
| `csi`, `csi_frames`, `csi_energy`, `csi_base`, `csi_score` | Wi-Fi CSI sensing data. |
| `tgt`, `tx`, `ty`, `tv` | LD2450 multi-target coordinates (mm) and speed. |
| `ver` | Firmware version, e.g. `3.8`. |

### `GET /api/name` and `GET /api/name?set=<new name>`

Read (or set) the device name (max 24 chars). A plain `GET /api/name` is read-only and
is useful for devices discovered by HTTP sweep rather than broadcast.

### Configuration endpoints

- `GET /api/relay?low=0|1`, `?uselast=1`, `?pin=N` — relay trigger polarity / pin.
- `GET /api/radar?rx=<pin>&tx=<pin>&b=<baud>` — radar UART pins and baud rate.
- `GET /api/csi?on=0|1&alone=0|1` — toggle CSI sensing.
- `GET /api/sens?k=1.4|2.2|3.2` — CSI sensitivity.
- `GET /api/probe?pin=N&ms=6000` — wiggle a pin to find the relay wiring.
- `POST /save` (form fields `s`, `p`) — Wi-Fi credentials in AP mode.

These are for manual wiring/debugging; the MCP server and Skill never call them.

## 3. Wake-on-LAN

Send 6 × `0xFF` followed by the target MAC repeated 16 times as a UDP broadcast to port
9 (7 also accepted). Routers deliver it to sleeping PCs on the same subnet. The target
PC needs Wake-on-LAN enabled in BIOS, ErP/EuP off, a wired NIC and Windows Fast Startup
off.

## 4. Reference implementation

- Firmware: `局域网聊天-ESP32S3-插座加感知` / C3 builds inside the LANChat project.
- MCP + CLI: this repository (`mcp/server.py`, `skill/lanchat-smart-home/scripts/lanctl.py`).
