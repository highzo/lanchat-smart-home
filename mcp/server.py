#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""LANChat smart-home MCP server (stdio, JSON-RPC 2.0, zero third-party deps).

Lets any MCP-capable client (Claude Desktop, Cursor, Cline, ...) discover and
control ESP32 relay sockets / presence radars on the local network, read the
real power state (when the board has an optocoupler feedback input), and wake
LAN PCs with Wake-on-LAN. Everything talks to devices on your LAN only.

Protocol: MCP 2025-06-18 over stdio (newline-delimited JSON).
Requires Python 3.9+.

Environment variables (all optional):
  LANCHAT_URL                Desktop LANChat service, e.g. http://192.168.1.117:8090
  LANCHAT_SMART_UDP_PORT     Discovery UDP port (default 52347)
  LANCHAT_TIMEOUT            Default scan listen time in seconds (default 2.5)
  LANCHAT_UDP_SHARE=1        Bind the UDP port with SO_REUSEADDR even if busy
"""
from __future__ import annotations

import ipaddress
import json
import os
import re
import socket
import sys
import time
import urllib.parse
import urllib.request

VERSION = "1.0.0"
SERVER_NAME = "lanchat-smart-home"
PROTOCOL_VERSION = "2025-06-18"
SMART_PROTO = "lanchat.smart"
DEFAULT_UDP_PORT = 52347

_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def _env(name: str, default: str = "") -> str:
    return str(os.environ.get(name) or default).strip()


def _lanchat_url() -> str:
    return _env("LANCHAT_URL").rstrip("/")


def _udp_port() -> int:
    try:
        p = int(_env("LANCHAT_SMART_UDP_PORT", str(DEFAULT_UDP_PORT)))
        return p if 1 <= p <= 65535 else DEFAULT_UDP_PORT
    except ValueError:
        return DEFAULT_UDP_PORT


def _default_timeout() -> float:
    try:
        t = float(_env("LANCHAT_TIMEOUT", "2.5"))
        return min(10.0, max(0.3, t))
    except ValueError:
        return 2.5


def log(*args) -> None:
    """Diagnostics go to stderr; stdout is reserved for JSON-RPC."""
    try:
        print("[lanchat-mcp]", *args, file=sys.stderr, flush=True)
    except Exception:
        pass


def http_json(base: str, path: str, timeout: float = 1.5):
    """GET a JSON document from a device or the desktop LANChat service."""
    base = base.rstrip("/")
    if not base.startswith("http://") and not base.startswith("https://"):
        base = "http://" + base
    url = base + path
    req = urllib.request.Request(url, headers={
        "X-Lanchat": "1",
        "Accept": "application/json",
        "User-Agent": f"lanchat-smart-home/{VERSION}",
    })
    with _OPENER.open(req, timeout=timeout) as resp:
        raw = resp.read(262144).decode("utf-8", "replace")
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("response is not a JSON object")
    return data


def _device_base(ip: str, port: int = 80) -> str:
    return f"http://{ip}:{int(port or 80)}"


# --------------------------------------------------------------------------- #
# Device model
# --------------------------------------------------------------------------- #
def _new_device(id_: str, name: str, ip: str, port: int = 80, caps=None, ver: str = "",
                online: bool = True) -> dict:
    return {
        "id": str(id_ or "").strip(),
        "name": str(name or "").strip(),
        "ip": str(ip or "").strip(),
        "port": int(port or 80),
        "capabilities": list(caps or ["switch"]),
        "version": str(ver or ""),
        "online": bool(online),
    }


def _apply_status(dev: dict, st: dict) -> dict:
    """Merge a /api/status (or bridge record) payload into a device dict."""
    if not isinstance(st, dict) or st.get("ok") is False:
        return dev
    if "name" in st and st["name"] and not dev.get("name"):
        dev["name"] = str(st["name"])
    if "ver" in st and st["ver"]:
        dev["version"] = str(st["ver"])
    if isinstance(st.get("caps"), (list, tuple)) and st["caps"]:
        dev["capabilities"] = [str(x) for x in st["caps"]]
    # actual power state: "actual" (3.8+) > "on" > "state"
    if isinstance(st.get("actual"), bool):
        dev["actual_on"] = st["actual"]
    elif isinstance(st.get("on"), bool):
        dev["actual_on"] = st["on"]
    elif isinstance(st.get("state"), bool) and "presence" not in st:
        dev["actual_on"] = st["state"]
    if isinstance(st.get("cmd"), bool):
        dev["commanded_on"] = st["cmd"]
    for key in ("stuck", "miss", "fb", "relay_ok"):
        if key in st:
            dev["feedback_installed" if key == "fb" else key] = bool(st[key])
    if "fb_pin" in st:
        dev["feedback_pin"] = st["fb_pin"]
    if isinstance(st.get("presence"), bool):
        dev["presence"] = st["presence"]
    if "radar" in st:
        dev["radar_active"] = bool(st["radar"])
    if isinstance(st.get("csi"), bool):
        dev["csi_enabled"] = st["csi"]
    for src, dst in (("dist", "distance_cm"), ("moving", "moving_cm"), ("static", "static_cm"),
                     ("frames", "frames"), ("target", "target_state")):
        if isinstance(st.get(src), (int, float)) and not isinstance(st.get(src), bool):
            dev[dst] = int(st[src])
    if "on" in st and "presence" in st and "radar_active" not in dev and dev.get("capabilities"):
        dev["radar_active"] = any(c in dev["capabilities"] for c in ("presence", "csi"))
    return dev


def _warnings(d: dict) -> list:
    w = []
    if d.get("stuck"):
        w.append("stuck: command is OFF but the load still has power "
                 "(welded relay contact, or the load is wired around the relay)")
    if d.get("miss"):
        w.append("miss: command is ON but no power was detected at the load "
                 "(load not connected or not powered)")
    if d.get("relay_ok") is False:
        w.append("relay_ok is false: the relay pin is not driving as expected")
    return w


def public_device(d: dict) -> dict:
    """Stable, LLM-friendly view of a device."""
    out = {
        "id": d.get("id") or "",
        "name": d.get("name") or d.get("ip") or "",
        "ip": d.get("ip") or "",
        "port": int(d.get("port") or 80),
        "online": bool(d.get("online", True)),
        "version": d.get("version") or "",
        "capabilities": d.get("capabilities") or [],
    }
    for key in ("actual_on", "commanded_on", "feedback_installed", "stuck", "miss",
                "relay_ok", "presence", "radar_active", "csi_enabled",
                "distance_cm", "moving_cm", "static_cm", "frames", "target_state"):
        if key in d:
            out[key] = d[key]
    w = _warnings(d)
    if w:
        out["warnings"] = w
    out["summary"] = summarize(d)
    return out


def summarize(d: dict) -> str:
    name = d.get("name") or d.get("ip") or "device"
    parts = [f"{name} ({d.get('ip') or '?'})"]
    if "actual_on" in d:
        parts.append("power: " + ("ON" if d["actual_on"] else "OFF"))
    else:
        parts.append("power: unknown")
    if "commanded_on" in d and "actual_on" in d and d["commanded_on"] != d["actual_on"]:
        parts.append("commanded: " + ("ON" if d["commanded_on"] else "OFF"))
    if d.get("stuck"):
        parts.append("WARNING stuck (still powered after OFF command)")
    if d.get("miss"):
        parts.append("WARNING miss (no power after ON command)")
    if d.get("presence") is True:
        dist = d.get("distance_cm")
        parts.append("presence: someone" + (f" ~{dist} cm" if dist else ""))
    elif d.get("presence") is False:
        parts.append("presence: nobody")
    return " · ".join(parts)


# --------------------------------------------------------------------------- #
# Discovery
# --------------------------------------------------------------------------- #
def listen_announcements(port: int, timeout: float):
    """Listen for UDP broadcasts. Returns ({id: device}, note).

    Binds WITHOUT SO_REUSEADDR first: if LANChat (or another listener) already
    owns the port we back off and let HTTP probing do the work, so we never
    steal announcements from the desktop app.
    """
    deadline = time.time() + max(0.2, timeout)
    sock = None
    note = ""
    share = _env("LANCHAT_UDP_SHARE") == "1"
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        if share:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("", port))
        sock.settimeout(0.2)
    except OSError as e:
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass
        note = f"udp port {port} busy ({e}); using HTTP probing instead"
        return {}, note

    found = {}
    try:
        while time.time() < deadline:
            try:
                data, addr = sock.recvfrom(8192)
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                info = json.loads(data.decode("utf-8", "replace"))
            except Exception:
                continue
            if not isinstance(info, dict) or info.get("proto") != SMART_PROTO:
                continue
            if info.get("id") == "lanchat-node":
                continue
            ip = addr[0] or str(info.get("ip") or "")
            dev = _new_device(info.get("id") or "", info.get("name") or "", ip,
                              int(info.get("ctrl") or 80), info.get("caps"), info.get("ver") or "")
            dev["_announced"] = True
            _apply_status(dev, info)
            found[dev["id"] or ip] = dev
    finally:
        try:
            sock.close()
        except OSError:
            pass
    return found, note


def _local_ipv4() -> str:
    for target in ("10.255.255.255", "192.168.1.1", "8.8.8.8"):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect((target, 1))
            ip = s.getsockname()[0]
            if ip and not ip.startswith("127."):
                return ip
        except OSError:
            pass
        finally:
            s.close()
    return ""


def _probe_status(ip: str, port: int = 80, timeout: float = 0.8):
    try:
        d = http_json(_device_base(ip, port), "/api/status", timeout=timeout)
        if isinstance(d, dict) and d.get("ok") is not False:
            return d
    except Exception:
        return None
    return None


def _probe_name(ip: str, port: int = 80, timeout: float = 0.8) -> str:
    try:
        d = http_json(_device_base(ip, port), "/api/name", timeout=timeout)
        n = str(d.get("name") or "").strip()
        return n[:40]
    except Exception:
        return ""


def _looks_like_smart_device(st: dict) -> bool:
    if not isinstance(st, dict):
        return False
    if "me" in st or "peers" in st:
        return False
    return any(k in st for k in ("on", "state", "ver", "presence", "csi"))


def probe_hosts(hosts, timeout: float = 0.6, workers: int = 48):
    """Probe explicit or swept hosts over HTTP in parallel."""
    from concurrent.futures import ThreadPoolExecutor

    def one(ip):
        st = _probe_status(ip, 80, timeout)
        if not st or not _looks_like_smart_device(st):
            return None
        dev = _new_device("ip-" + ip.replace(".", "-"), "", ip, 80, st.get("caps"), st.get("ver") or "")
        _apply_status(dev, st)
        if not dev.get("name"):
            name = _probe_name(ip, 80, timeout)
            if name:
                dev["name"] = name
        return dev

    out = {}
    with ThreadPoolExecutor(max_workers=workers) as ex:
        for dev in ex.map(one, list(hosts)):
            if dev:
                out[dev["ip"]] = dev
    return out


def sweep_subnet(timeout: float = 0.55):
    ip = _local_ipv4()
    if not ip or ip.count(".") != 3:
        return {}
    prefix = ip.rsplit(".", 1)[0]
    hosts = [f"{prefix}.{n}" for n in range(1, 255) if f"{prefix}.{n}" != ip]
    return probe_hosts(hosts, timeout=timeout, workers=80)


def bridge_devices(timeout: float = 1.5):
    """Devices known to a running desktop LANChat service (optional)."""
    base = _lanchat_url()
    if not base:
        return {}, ""
    try:
        data = http_json(base, "/api/smart/list", timeout=timeout)
    except Exception as e:  # noqa: BLE001
        return {}, f"LANCHAT_URL {base}: {str(e)[:100]}"
    out = {}
    for it in (data.get("list") or []):
        if not isinstance(it, dict) or not it.get("ip"):
            continue
        dev = _new_device(it.get("id") or "", it.get("name") or "", it.get("ip"),
                          int(it.get("ctrl") or 80), it.get("caps"), it.get("ver") or "",
                          online=bool(it.get("online", True)))
        mapped = dict(it)
        if "state" in it and "on" not in it:
            mapped["on"] = it["state"]
        if "dist" in it:
            mapped["dist"] = it["dist"]
        _apply_status(dev, mapped)
        if not dev.get("name"):
            dev["name"] = str(it.get("name") or it.get("id") or it["ip"])
        out[dev["id"] or dev["ip"]] = dev
    return out, ""


def discover(timeout: float = 2.0, hosts=None, sweep: bool = True, probe: bool = True):
    """Find smart devices on the LAN.

    Order: desktop bridge (if configured) -> UDP announcements -> explicit
    hosts / subnet sweep -> HTTP /api/status probe of every candidate.
    """
    devices = {}
    notes = []
    bridge, err = bridge_devices(timeout=min(1.5, max(0.8, timeout)))
    if err:
        notes.append(err)
    devices.update(bridge)

    announced, note = listen_announcements(_udp_port(), timeout if not hosts else min(timeout, 1.0))
    if note:
        notes.append(note)
    for key, dev in announced.items():
        devices[key] = dev

    if hosts:
        for dev in probe_hosts(hosts, timeout=0.8).values():
            devices[dev["ip"]] = dev
    elif sweep and not announced and not bridge:
        swept = sweep_subnet(0.55)
        devices.update(swept)
        if swept:
            notes.append(f"swept subnet, found {len(swept)} device(s)")

    # De-duplicate by ip: keep the announced record (has name/id) over sweep record.
    by_endpoint = {}
    for dev in devices.values():
        ip = dev.get("ip") or ""
        if not ip:
            continue
        key = (ip, int(dev.get("port") or 80))
        old = by_endpoint.get(key)
        if old is None or (dev.get("_announced") and not old.get("_announced")):
            by_endpoint[key] = dev

    result = []
    for dev in by_endpoint.values():
        if probe and ("actual_on" not in dev or not dev.get("_announced")):
            st = _probe_status(dev["ip"], dev.get("port") or 80, timeout=0.9)
            if st:
                _apply_status(dev, st)
                if not dev.get("name"):
                    name = _probe_name(dev["ip"], dev.get("port") or 80, timeout=0.8)
                    if name:
                        dev["name"] = name
                dev["online"] = True
            elif not dev.get("_announced") and not dev.get("_bridged"):
                dev["online"] = False
        result.append(dev)

    result.sort(key=lambda d: (not d.get("online"), d.get("name") or "", d.get("ip") or ""))
    return result, notes


def find_device(query: str, timeout: float = 2.0):
    """Resolve a device by name, id or IP. Raises ToolError when ambiguous/missing."""
    query = str(query or "").strip()
    if not query:
        raise ToolError("device parameter is required (name, id or IP address)")
    devices, notes = discover(timeout=timeout)
    if not devices:
        hint = " No smart devices found on the LAN."
        if notes:
            hint += " Notes: " + "; ".join(notes)
        raise ToolError(f"No LANChat smart device matched {query!r}.{hint} Try lan_scan with a longer timeout "
                        "or pass hosts=[...] explicitly.")

    q = query.casefold().rstrip("/")
    q_host = None
    if "://" in q or re.fullmatch(r"[0-9.]+:\d+", q):
        q_host = q.split("://")[-1].split("/")[0].rsplit(":", 1)[0]

    def exact(d):
        fields = {(d.get("name") or "").casefold(), (d.get("id") or "").casefold(),
                  (d.get("ip") or "").casefold()}
        if q_host:
            fields.add(q_host)
        return q in fields

    hits = [d for d in devices if exact(d)]
    if len(hits) == 1:
        return hits[0], devices
    if len(hits) > 1:
        raise ToolError(f"{query!r} matches {len(hits)} devices: {_describe(hits)}. Use an IP or id instead.")

    partial = [d for d in devices
               if q in (d.get("name") or "").casefold() or q in (d.get("id") or "").casefold()]
    if len(partial) == 1:
        return partial[0], devices
    if len(partial) > 1:
        raise ToolError(f"{query!r} matches several devices: {_describe(partial)}. "
                        "Please name one of them exactly.")
    raise ToolError(f"No device named {query!r}. Available: {_describe(devices)}.")


def _describe(devs):
    return ", ".join(f"{(d.get('name') or '?')} [{d.get('ip')}]" for d in devs)


class ToolError(Exception):
    pass


# --------------------------------------------------------------------------- #
# Actions
# --------------------------------------------------------------------------- #
def device_status(ip: str, port: int = 80, timeout: float = 1.5) -> dict:
    st = http_json(_device_base(ip, port), "/api/status", timeout=timeout)
    if not isinstance(st, dict):
        raise ToolError("unexpected response from device")
    if st.get("ok") is False:
        raise ToolError(str(st.get("msg") or "device refused the request"))
    st["ok"] = True
    return st


def send_command(ip: str, port: int, action: str, timeout: float = 3.0) -> dict:
    path = "/api/cmd?action=" + urllib.parse.quote(action)
    r = http_json(_device_base(ip, port), path, timeout=timeout)
    if not isinstance(r, dict):
        raise ToolError("unexpected response from device")
    return r


def wake_on_lan(mac: str, ip: str = "", port: int = 9):
    mac = str(mac or "").strip().replace("-", ":").replace(".", ":")
    if not re.fullmatch(r"([0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}", mac):
        raise ToolError("invalid MAC address; expected AA:BB:CC:DD:EE:FF")
    packet = b"\xff" * 6 + bytes.fromhex(mac.replace(":", "")) * 16
    targets = ["255.255.255.255"]
    if ip:
        try:
            ipaddress.ip_address(ip)
        except ValueError:
            raise ToolError(f"invalid IP address: {ip!r}")
        if ip.count(".") == 3:
            directed = ip.rsplit(".", 1)[0] + ".255"
            if directed not in targets:
                targets.append(directed)
    sent = []
    for t in targets:
        for p in (int(port or 9), 7):
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                s.sendto(packet, (t, p))
                if f"{t}:{p}" not in sent:
                    sent.append(f"{t}:{p}")
            except OSError:
                pass
            finally:
                s.close()
    if not sent:
        raise ToolError("could not send the magic packet (no usable network interface)")
    return {"ok": True, "mac": mac.upper(), "sent_to": sent,
            "note": "Wake-on-LAN packet sent; a PC usually boots within 15-40 seconds."}


# --------------------------------------------------------------------------- #
# Tools exposed over MCP
# --------------------------------------------------------------------------- #
TOOLS = [
    {
        "name": "lan_scan",
        "title": "Scan LAN for smart devices",
        "description": (
            "Discover ESP32 smart sockets / radar boards on the local network. Listens for LANChat "
            "UDP 52347 announcements, optionally probes explicit hosts, and falls back to an HTTP "
            "subnet sweep. Returns each device's id, name, IP, actual power state, radar presence "
            "and any power warnings. Read-only."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "timeout": {"type": "number", "minimum": 0.3, "maximum": 10, "default": 2.5,
                            "description": "Seconds to wait for UDP announcements."},
                "hosts": {"type": "array", "items": {"type": "string"},
                          "description": "Optional list of IPv4 addresses to probe directly over HTTP."},
            },
            "additionalProperties": False,
        },
        "annotations": {"title": "Scan LAN for smart devices", "readOnlyHint": True,
                        "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
    },
    {
        "name": "lan_list",
        "title": "List LAN smart devices",
        "description": (
            "List known smart devices on the LAN with their current state (including the real "
            "powered state when the board has a feedback input). Faster default listen window "
            "than lan_scan. Read-only."
        ),
        "inputSchema": {"type": "object", "properties": {
            "timeout": {"type": "number", "minimum": 0.3, "maximum": 10, "default": 1.2},
        }, "additionalProperties": False},
        "annotations": {"title": "List LAN smart devices", "readOnlyHint": True,
                        "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
    },
    {
        "name": "lan_status",
        "title": "Get one device's full status",
        "description": (
            "Get the full status of a single smart device identified by name, id or IP: commanded "
            "vs actual power, feedback diagnostics (stuck/miss), relay health, radar presence and "
            "distance. Read-only. Always call this after switching to verify the real outcome."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "device": {"type": "string", "description": "Device name (fuzzy), id, or IPv4 address."},
                "timeout": {"type": "number", "minimum": 0.3, "maximum": 10, "default": 2.0},
            },
            "required": ["device"],
            "additionalProperties": False,
        },
        "annotations": {"title": "Get device status", "readOnlyHint": True,
                        "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
    },
    {
        "name": "lan_radar",
        "title": "Read presence radar data",
        "description": (
            "Read mmWave radar presence data (someone present? distance in cm, moving/static "
            "distance, target state, frame count) from one radar device or all radar devices on "
            "the LAN. Read-only."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "device": {"type": "string", "description": "Optional device name, id or IP. Omit to check every radar device."},
                "timeout": {"type": "number", "minimum": 0.3, "maximum": 10, "default": 2.0},
            },
            "additionalProperties": False,
        },
        "annotations": {"title": "Read presence radar", "readOnlyHint": True,
                        "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
    },
    {
        "name": "lan_switch",
        "title": "Switch a smart socket on or off",
        "description": (
            "Turn a LAN smart device's relay on, off or toggle it. The board replies with its "
            "actual power state; if it has a feedback input, stuck/miss warnings are returned "
            "too. Confirm with the user before switching devices that control something "
            "important, and never use this for high-voltage wiring work."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "device": {"type": "string", "description": "Device name, id or IPv4 address."},
                "action": {"type": "string", "enum": ["on", "off", "toggle"],
                           "description": "on = power on, off = power off, toggle = invert."},
                "timeout": {"type": "number", "minimum": 0.5, "maximum": 10, "default": 2.0},
            },
            "required": ["device", "action"],
            "additionalProperties": False,
        },
        "annotations": {"title": "Switch smart device relay", "readOnlyHint": False,
                        "destructiveHint": False, "idempotentHint": False, "openWorldHint": False},
    },
    {
        "name": "lan_wol",
        "title": "Wake a PC on the LAN",
        "description": (
            "Send a Wake-on-LAN magic packet to wake a computer on the same LAN. Provide the "
            "target's MAC address and, optionally, its IP so a subnet-directed broadcast is sent "
            "as well. The PC must have Wake-on-LAN enabled in BIOS and a wired NIC."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "mac": {"type": "string", "description": "Target MAC address, e.g. AA:BB:CC:DD:EE:FF."},
                "ip": {"type": "string", "description": "Optional target IPv4 address to add a subnet-directed broadcast."},
                "port": {"type": "integer", "minimum": 1, "maximum": 65535, "default": 9},
            },
            "required": ["mac"],
            "additionalProperties": False,
        },
        "annotations": {"title": "Wake PC with Wake-on-LAN", "readOnlyHint": False,
                        "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
    },
    {
        "name": "lan_server_info",
        "title": "Desktop LANChat service info",
        "description": (
            "Query the desktop LANChat service configured through LANCHAT_URL: version, LAN IP, "
            "connected peers and smart-device discovery diagnostics. Returns a hint when "
            "LANCHAT_URL is not configured. Read-only."
        ),
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        "annotations": {"title": "LANChat service info", "readOnlyHint": True,
                        "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
    },
]


def _num(args, key, default, lo, hi):
    try:
        v = float(args.get(key, default))
    except (TypeError, ValueError):
        raise ToolError(f"{key} must be a number")
    return max(lo, min(hi, v))


def _str(args, key, default=""):
    v = args.get(key, default)
    if v is None:
        return default
    if not isinstance(v, str):
        raise ToolError(f"{key} must be a string")
    return v


def call_tool(name: str, args: dict) -> dict:
    if not isinstance(args, dict):
        raise ToolError("arguments must be an object")

    if name in ("lan_scan", "lan_list"):
        default = _default_timeout() if name == "lan_scan" else 1.2
        timeout = _num(args, "timeout", default, 0.3, 10.0)
        hosts = args.get("hosts")
        if hosts is not None:
            if isinstance(hosts, str):
                hosts = [hosts]
            if not isinstance(hosts, list) or not all(isinstance(x, str) and x.strip() for x in hosts):
                raise ToolError("hosts must be an array of IPv4 address strings")
            hosts = [x.strip() for x in hosts]
        devices, notes = discover(timeout=timeout, hosts=hosts)
        out = {"ok": True, "count": len(devices), "devices": [public_device(d) for d in devices]}
        if notes:
            out["notes"] = notes
        if not devices:
            out["hint"] = ("No devices answered. Check that the board is powered and on the same Wi-Fi; "
                           "try a longer timeout, or pass hosts=[\"192.168.1.50\"] to probe directly.")
        return out

    if name == "lan_status":
        dev, all_devs = find_device(_str(args, "device"), timeout=_num(args, "timeout", 2.0, 0.3, 10.0))
        if not dev.get("online", True):
            raise ToolError(f"{dev.get('name') or dev.get('ip')} is offline (no response at {dev.get('ip')}).")
        st = device_status(dev["ip"], dev.get("port") or 80, timeout=2.0)
        merged = dict(dev)
        merged["name"] = dev.get("name") or ""
        _apply_status(merged, st)
        merged["online"] = True
        pub = public_device(merged)
        pub["raw"] = st
        return {"ok": True, "device": pub}

    if name == "lan_radar":
        q = _str(args, "device").strip()
        if q:
            dev, _ = find_device(q, timeout=_num(args, "timeout", 2.0, 0.3, 10.0))
            targets = [dev]
        else:
            targets, notes = discover(timeout=_num(args, "timeout", 2.0, 0.3, 10.0))
        out_devs = []
        for dev in targets:
            if not dev.get("online", True):
                continue
            caps = dev.get("capabilities") or []
            wants_radar = (any(c in caps for c in ("presence", "csi")) or bool(dev.get("radar_active"))
                           or dev.get("presence") is True)
            if not q and not wants_radar:
                continue
            try:
                st = device_status(dev["ip"], dev.get("port") or 80, timeout=1.5)
            except Exception as e:  # noqa: BLE001
                out_devs.append({"name": dev.get("name") or dev.get("ip"), "ip": dev.get("ip"),
                                 "error": str(e)[:140]})
                continue
            merged = dict(dev)
            _apply_status(merged, st)
            item = public_device(merged)
            item["radar_active"] = bool(st.get("radar") or (st.get("frames") or 0) > 0)
            out_devs.append(item)
        if not out_devs:
            raise ToolError("No radar-capable device responded. Radar boards report caps including "
                            "'presence' (mmWave LD2410/LD2450) or 'csi'.")
        return {"ok": True, "count": len(out_devs), "devices": out_devs}

    if name == "lan_switch":
        action = _str(args, "action").lower().strip()
        if action not in ("on", "off", "toggle"):
            raise ToolError("action must be one of: on, off, toggle")
        dev, _ = find_device(_str(args, "device"), timeout=_num(args, "timeout", 2.0, 0.3, 10.0))
        if not dev.get("online", True):
            raise ToolError(f"{dev.get('name') or dev.get('ip')} is offline (no response at {dev.get('ip')}).")
        r = send_command(dev["ip"], dev.get("port") or 80, action, timeout=3.0)
        if r.get("ok") is False:
            raise ToolError(f"device refused '{action}': {r.get('msg') or r}")
        merged = dict(dev)
        _apply_status(merged, r)
        merged["online"] = True
        if not merged.get("name") and r.get("name"):
            merged["name"] = r["name"]
        pub = public_device(merged)
        out = {
            "ok": True,
            "device": {"id": pub["id"], "name": pub["name"], "ip": pub["ip"]},
            "action": action,
            "actual_on": pub.get("actual_on"),
            "commanded_on": pub.get("commanded_on"),
            "warnings": pub.get("warnings", []),
            "message": r.get("msg") or "",
            "summary": pub["summary"],
        }
        if out["warnings"]:
            out["note"] = ("The board reports a power mismatch. The device may be wired around the relay, "
                           "the relay contact may be welded, or the load may be unpowered.")
        return out

    if name == "lan_wol":
        return wake_on_lan(_str(args, "mac"), _str(args, "ip"), int(args.get("port") or 9))

    if name == "lan_server_info":
        base = _lanchat_url()
        if not base:
            return {"ok": True, "configured": False,
                    "hint": "Set the LANCHAT_URL environment variable (e.g. http://192.168.1.117:8090) "
                            "to reuse the desktop LANChat service's device list and diagnostics."}
        try:
            info = http_json(base, "/api/system", timeout=2.0)
        except Exception as e:  # noqa: BLE001
            raise ToolError(f"cannot reach LANChat at {base}: {str(e)[:140]}")
        keep = ("version", "platform", "port", "ip", "online", "firewall", "smart_diag", "data_dir")
        return {"ok": True, "configured": True, "url": base,
                "service": {k: info.get(k) for k in keep if k in info}}

    raise ToolError(f"unknown tool: {name}")


# --------------------------------------------------------------------------- #
# JSON-RPC / MCP plumbing
# --------------------------------------------------------------------------- #
def _send(obj: dict) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def _ok(id_, result: dict) -> None:
    _send({"jsonrpc": "2.0", "id": id_, "result": result})


def _error(id_, code: int, message: str, data=None) -> None:
    err = {"code": code, "message": message}
    if data is not None:
        err["data"] = data
    _send({"jsonrpc": "2.0", "id": id_, "error": err})


def _tool_result(id_, payload: dict, is_error: bool = False) -> None:
    _ok(id_, {"content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False, indent=2)}],
              "isError": bool(is_error)})


def handle_message(msg) -> None:
    if not isinstance(msg, dict):
        _error(None, -32600, "Invalid Request")
        return
    if "method" not in msg:
        return
    method = msg.get("method")
    id_ = msg.get("id")
    is_notification = id_ is None
    params = msg.get("params") or {}

    if method == "initialize":
        req_ver = params.get("protocolVersion") if isinstance(params, dict) else None
        supported = {"2025-06-18", "2025-03-26", "2024-11-05"}
        version = req_ver if req_ver in supported else PROTOCOL_VERSION
        _ok(id_, {
            "protocolVersion": version,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": SERVER_NAME, "title": "LANChat Smart Home", "version": VERSION},
            "instructions": (
                "Controls smart-home devices on the local network through LANChat's open protocol "
                "(ESP32 relay sockets, mmWave presence radars) and wakes LAN PCs with Wake-on-LAN. "
                "Everything stays on the LAN. Typical flow: lan_scan -> lan_status -> lan_switch -> "
                "verify actual_on / warnings. Remote control is local-only; never assume a device is "
                "powered just because a command was accepted — trust actual_on and stuck/miss."
            ),
        })
        return

    if is_notification:
        # notifications/initialized, notifications/cancelled, ... need no reply
        return

    if method == "ping":
        _ok(id_, {})
    elif method == "tools/list":
        _ok(id_, {"tools": TOOLS})
    elif method == "tools/call":
        if not isinstance(params, dict):
            _error(id_, -32602, "Invalid params")
            return
        name = params.get("name")
        args = params.get("arguments") or {}
        tool_names = {t["name"] for t in TOOLS}
        if name not in tool_names:
            _error(id_, -32602, f"Unknown tool: {name}")
            return
        try:
            payload = call_tool(name, args)
            _tool_result(id_, payload, is_error=False)
        except ToolError as e:
            _tool_result(id_, {"ok": False, "error": str(e)}, is_error=True)
        except Exception as e:  # noqa: BLE001
            log("tool error", name, repr(e))
            _tool_result(id_, {"ok": False, "error": f"{type(e).__name__}: {str(e)[:240]}"}, is_error=True)
    elif method == "resources/list":
        _ok(id_, {"resources": []})
    elif method == "prompts/list":
        _ok(id_, {"prompts": []})
    else:
        _error(id_, -32601, f"Method not found: {method}")


def main() -> None:
    for stream in (sys.stdin, sys.stdout):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except Exception:
            pass
    log(f"v{VERSION} ready (udp {_udp_port()}, LANCHAT_URL={_lanchat_url() or 'not set'})")
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except Exception:
            _error(None, -32700, "Parse error")
            continue
        try:
            handle_message(msg)
        except Exception as e:  # noqa: BLE001
            log("fatal handler error", repr(e))
            if isinstance(msg, dict) and msg.get("id") is not None:
                _error(msg.get("id"), -32603, f"Internal error: {str(e)[:160]}")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
