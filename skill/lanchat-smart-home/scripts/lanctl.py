#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""lanctl — tiny CLI for LANChat smart devices (ESP32 sockets + presence radars).

Zero third-party dependencies, Python 3.9+. Output is plain text by default;
add --json for machine-readable output. Talks to devices on the local network
only.

Usage:
  python lanctl.py scan   [--timeout 3] [--hosts 192.168.1.50,192.168.1.51] [--json]
  python lanctl.py list   [--timeout 1.2] [--json]
  python lanctl.py status "<device>" [--json]
  python lanctl.py switch "<device>" on|off|toggle [--json]
  python lanctl.py radar  ["<device>"] [--json]
  python lanctl.py wol    <mac> [--ip 192.168.1.50] [--port 9] [--json]

Environment:
  LANCHAT_URL               Desktop LANChat service, e.g. http://192.168.1.117:8090
  LANCHAT_SMART_UDP_PORT    Discovery UDP port (default 52347)
  LANCHAT_UDP_SHARE=1       Bind UDP with SO_REUSEADDR even if the port is busy
"""
from __future__ import annotations

import argparse
import json
import os
import re
import socket
import sys
import time
import urllib.parse
import urllib.request

VERSION = "1.0.0"
SMART_PROTO = "lanchat.smart"
DEFAULT_UDP_PORT = 52347
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


# --------------------------------------------------------------------------- #
def env(name: str, default: str = "") -> str:
    return str(os.environ.get(name) or default).strip()


def udp_port() -> int:
    try:
        p = int(env("LANCHAT_SMART_UDP_PORT", str(DEFAULT_UDP_PORT)))
        return p if 1 <= p <= 65535 else DEFAULT_UDP_PORT
    except ValueError:
        return DEFAULT_UDP_PORT


def http_json(base: str, path: str, timeout: float = 1.5) -> dict:
    base = base.rstrip("/")
    if not base.startswith("http"):
        base = "http://" + base
    req = urllib.request.Request(base + path, headers={
        "X-Lanchat": "1", "Accept": "application/json",
        "User-Agent": f"lanctl/{VERSION}"})
    with _OPENER.open(req, timeout=timeout) as r:
        data = json.loads(r.read(262144).decode("utf-8", "replace"))
    if not isinstance(data, dict):
        raise ValueError("response is not a JSON object")
    return data


def new_device(id_, name, ip, port=80, caps=None, ver="", online=True):
    return {"id": str(id_ or "").strip(), "name": str(name or "").strip(), "ip": str(ip or "").strip(),
            "port": int(port or 80), "capabilities": list(caps or ["switch"]),
            "version": str(ver or ""), "online": bool(online)}


def apply_status(dev: dict, st: dict) -> dict:
    if not isinstance(st, dict) or st.get("ok") is False:
        return dev
    if st.get("name") and not dev.get("name"):
        dev["name"] = str(st["name"])
    if st.get("ver"):
        dev["version"] = str(st["ver"])
    if isinstance(st.get("caps"), (list, tuple)) and st["caps"]:
        dev["capabilities"] = [str(x) for x in st["caps"]]
    if isinstance(st.get("actual"), bool):
        dev["actual_on"] = st["actual"]
    elif isinstance(st.get("on"), bool):
        dev["actual_on"] = st["on"]
    elif isinstance(st.get("state"), bool) and "presence" not in st:
        dev["actual_on"] = st["state"]
    if isinstance(st.get("cmd"), bool):
        dev["commanded_on"] = st["cmd"]
    for k in ("stuck", "miss", "relay_ok"):
        if k in st:
            dev[k] = bool(st[k])
    if "fb" in st:
        dev["feedback_installed"] = bool(st["fb"])
    if isinstance(st.get("presence"), bool):
        dev["presence"] = st["presence"]
    if "radar" in st:
        dev["radar_active"] = bool(st["radar"])
    if isinstance(st.get("csi"), bool):
        dev["csi_enabled"] = st["csi"]
    for src, dst in (("dist", "distance_cm"), ("moving", "moving_cm"), ("static", "static_cm"),
                     ("frames", "frames"), ("target", "target_state")):
        v = st.get(src)
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            dev[dst] = int(v)
    return dev


def summarize(d: dict) -> str:
    name = d.get("name") or d.get("ip") or "device"
    parts = [f"{name} ({d.get('ip') or '?'})"]
    if "actual_on" in d:
        parts.append("power=" + ("ON" if d["actual_on"] else "OFF"))
    else:
        parts.append("power=unknown")
    if "commanded_on" in d and "actual_on" in d and d["commanded_on"] != d["actual_on"]:
        parts.append("commanded=" + ("ON" if d["commanded_on"] else "OFF"))
    if d.get("stuck"):
        parts.append("WARNING: stuck (still powered after OFF)")
    if d.get("miss"):
        parts.append("WARNING: miss (no power after ON)")
    if d.get("presence") is True:
        dist = d.get("distance_cm")
        parts.append("presence=someone" + (f"~{dist}cm" if dist else ""))
    elif d.get("presence") is False:
        parts.append("presence=nobody")
    return " · ".join(parts)


def public(d: dict) -> dict:
    out = {"id": d.get("id") or "", "name": d.get("name") or "", "ip": d.get("ip") or "",
           "port": int(d.get("port") or 80), "online": bool(d.get("online", True)),
           "version": d.get("version") or "", "capabilities": d.get("capabilities") or []}
    for k in ("actual_on", "commanded_on", "feedback_installed", "stuck", "miss", "relay_ok",
              "presence", "radar_active", "csi_enabled", "distance_cm", "moving_cm",
              "static_cm", "frames", "target_state"):
        if k in d:
            out[k] = d[k]
    warns = []
    if d.get("stuck"):
        warns.append("stuck: command is OFF but the load still has power (welded relay or load wired around it)")
    if d.get("miss"):
        warns.append("miss: command is ON but no power was detected at the load")
    if d.get("relay_ok") is False:
        warns.append("relay_ok=false: relay pin is not driving as expected")
    if warns:
        out["warnings"] = warns
    out["summary"] = summarize(d)
    return out


# --------------------------------------------------------------------------- #
def listen_udp(port: int, timeout: float):
    deadline = time.time() + timeout
    share = env("LANCHAT_UDP_SHARE") == "1"
    sock = None
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        if share:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("", port))
        sock.settimeout(0.2)
    except OSError:
        if sock:
            sock.close()
        return {}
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
            dev = new_device(info.get("id") or "", info.get("name") or "", addr[0] or info.get("ip") or "",
                             int(info.get("ctrl") or 80), info.get("caps"), info.get("ver") or "")
            apply_status(dev, info)
            dev["_announced"] = True
            found[dev["id"] or dev["ip"]] = dev
    finally:
        sock.close()
    return found


def local_ip() -> str:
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


def probe(ip: str, port: int = 80, timeout: float = 0.6):
    try:
        st = http_json(f"http://{ip}:{port}", "/api/status", timeout=timeout)
        if isinstance(st, dict) and st.get("ok") is not False and "me" not in st and "peers" not in st \
                and any(k in st for k in ("on", "state", "ver", "presence", "csi")):
            return st
    except Exception:
        pass
    return None


def name_of(ip: str, port: int = 80, timeout: float = 0.6) -> str:
    try:
        return str(http_json(f"http://{ip}:{port}", "/api/name", timeout=timeout).get("name") or "").strip()[:40]
    except Exception:
        return ""


def probe_hosts(hosts, timeout=0.55, workers=64):
    from concurrent.futures import ThreadPoolExecutor

    def one(ip):
        st = probe(ip, 80, timeout)
        if not st:
            return None
        dev = new_device("ip-" + ip.replace(".", "-"), "", ip, 80, st.get("caps"), st.get("ver") or "")
        apply_status(dev, st)
        if not dev.get("name"):
            dev["name"] = name_of(ip, 80, timeout)
        return dev

    out = {}
    with ThreadPoolExecutor(max_workers=workers) as ex:
        for d in ex.map(one, list(hosts)):
            if d:
                out[d["ip"]] = d
    return out


def bridge(timeout=1.5):
    base = env("LANCHAT_URL")
    if not base:
        return {}
    try:
        data = http_json(base, "/api/smart/list", timeout=timeout)
    except Exception as e:  # noqa: BLE001
        print(f"warning: LANCHAT_URL {base} unreachable: {str(e)[:100]}", file=sys.stderr)
        return {}
    out = {}
    for it in (data.get("list") or []):
        if not isinstance(it, dict) or not it.get("ip"):
            continue
        dev = new_device(it.get("id") or "", it.get("name") or "", it.get("ip"), int(it.get("ctrl") or 80),
                         it.get("caps"), it.get("ver") or "", online=bool(it.get("online", True)))
        m = dict(it)
        if "state" in it and "on" not in it:
            m["on"] = it["state"]
        apply_status(dev, m)
        if not dev.get("name"):
            dev["name"] = str(it.get("name") or it.get("id") or it["ip"])
        out[dev["id"] or dev["ip"]] = dev
    return out


def discover(timeout=2.5, hosts=None, sweep=True):
    devices = {}
    devices.update(bridge(min(1.5, max(0.8, timeout))))
    announced = listen_udp(udp_port(), timeout if not hosts else min(timeout, 1.0))
    devices.update(announced)
    if hosts:
        devices.update(probe_hosts(hosts, timeout=0.8))
    elif sweep and not announced and not bridge():
        ip = local_ip()
        if ip.count(".") == 3:
            prefix = ip.rsplit(".", 1)[0]
            devices.update(probe_hosts([f"{prefix}.{n}" for n in range(1, 255) if f"{prefix}.{n}" != ip],
                                       timeout=0.55, workers=80))

    by_endpoint = {}
    for d in devices.values():
        ip = d.get("ip") or ""
        if not ip:
            continue
        key = (ip, int(d.get("port") or 80))
        old = by_endpoint.get(key)
        if old is None or (d.get("_announced") and not old.get("_announced")):
            by_endpoint[key] = d

    for d in by_endpoint.values():
        if "actual_on" not in d or not d.get("_announced"):
            st = probe(d["ip"], d.get("port") or 80, 0.9)
            if st:
                apply_status(d, st)
                if not d.get("name"):
                    d["name"] = name_of(d["ip"], d.get("port") or 80, 0.8)
                d["online"] = True
    result = sorted(by_endpoint.values(), key=lambda x: (not x.get("online"), x.get("name") or "", x.get("ip") or "", x.get("port") or 80))
    return result


def find(query: str, devices=None):
    query = str(query or "").strip()
    if not query:
        raise SystemExit("error: device name, id or IP is required")
    devices = devices if devices is not None else discover()
    if not devices:
        raise SystemExit("error: no smart devices found on the LAN (try scan --hosts <ip> or a longer --timeout)")
    q = query.casefold()
    hits = [d for d in devices if q in {(d.get("name") or "").casefold(), (d.get("id") or "").casefold(),
                                         (d.get("ip") or "").casefold()}]
    if len(hits) == 1:
        return hits[0]
    if len(hits) > 1:
        raise SystemExit("error: ambiguous device %r: " % query +
                         ", ".join(f"{d.get('name')} [{d.get('ip')}]" for d in hits))
    part = [d for d in devices if q in (d.get("name") or "").casefold() or q in (d.get("id") or "").casefold()]
    if len(part) == 1:
        return part[0]
    if len(part) > 1:
        raise SystemExit("error: ambiguous device %r: " % query +
                         ", ".join(f"{d.get('name')} [{d.get('ip')}]" for d in part))
    raise SystemExit("error: device %r not found. Available: " % query +
                     ", ".join(f"{d.get('name') or '?'} [{d.get('ip')}]" for d in devices))


def fetch_status(dev: dict) -> dict:
    st = http_json(f"http://{dev['ip']}:{dev.get('port') or 80}", "/api/status", timeout=1.5)
    if not isinstance(st, dict) or st.get("ok") is False:
        raise SystemExit("error: device refused /api/status: %s" % st)
    return st


# --------------------------------------------------------------------------- #
def cmd_scan(a):
    hosts = [x.strip() for x in (a.hosts or "").split(",") if x.strip()] or None
    devs = discover(timeout=a.timeout, hosts=hosts, sweep=True)
    if a.json:
        print(json.dumps({"ok": True, "count": len(devs), "devices": [public(d) for d in devs]},
                         ensure_ascii=False, indent=2))
    else:
        if not devs:
            print("No smart devices found. Check that the board is powered and on the same Wi-Fi, "
                  "or pass --hosts 192.168.1.50.")
        for d in devs:
            print("- " + summarize(d))
    return 0 if devs else 2


def cmd_status(a):
    dev = find(a.device)
    if not dev.get("online", True):
        raise SystemExit("error: %s is offline" % (dev.get("name") or dev.get("ip")))
    st = fetch_status(dev)
    apply_status(dev, st)
    if a.json:
        out = public(dev)
        out["raw"] = st
        print(json.dumps({"ok": True, "device": out}, ensure_ascii=False, indent=2))
    else:
        print(summarize(dev))
        for w in public(dev).get("warnings", []):
            print("  !", w)
    return 0


def cmd_switch(a):
    dev = find(a.device)
    if not dev.get("online", True):
        raise SystemExit("error: %s is offline" % (dev.get("name") or dev.get("ip")))
    r = http_json(f"http://{dev['ip']}:{dev.get('port') or 80}",
                  "/api/cmd?action=" + urllib.parse.quote(a.action), timeout=3.0)
    if r.get("ok") is False:
        raise SystemExit("error: device refused %s: %s" % (a.action, r.get("msg")))
    apply_status(dev, r)
    if a.json:
        pub = public(dev)
        print(json.dumps({"ok": True, "action": a.action, "device": pub, "message": r.get("msg") or ""},
                         ensure_ascii=False, indent=2))
    else:
        print(summarize(dev))
        if r.get("msg"):
            print("  device says:", r["msg"])
        for w in public(dev).get("warnings", []):
            print("  !", w)
    return 0


def cmd_radar(a):
    devs = discover()
    if a.device:
        dev = find(a.device, devs)
        targets = [dev]
    else:
        targets = [d for d in devs if any(c in (d.get("capabilities") or []) for c in ("presence", "csi"))
                   or d.get("radar_active") or d.get("presence") is True]
    if not targets:
        raise SystemExit("error: no radar-capable devices found (expected caps containing 'presence' or 'csi')")
    out = []
    for dev in targets:
        if not dev.get("online", True):
            continue
        st = fetch_status(dev)
        apply_status(dev, st)
        dev["radar_active"] = bool(st.get("radar") or (st.get("frames") or 0) > 0)
        out.append(dev)
    if a.json:
        print(json.dumps({"ok": True, "devices": [public(d) for d in out]}, ensure_ascii=False, indent=2))
    else:
        for d in out:
            print(summarize(d) + (" · radar=" + ("active" if d.get("radar_active") else "idle/no frames")))
    return 0


def cmd_wol(a):
    mac = a.mac.strip().replace("-", ":").replace(".", ":")
    if not re.fullmatch(r"([0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}", mac):
        raise SystemExit("error: invalid MAC address (expected AA:BB:CC:DD:EE:FF)")
    packet = b"\xff" * 6 + bytes.fromhex(mac.replace(":", "")) * 16
    targets = ["255.255.255.255"]
    if a.ip:
        targets.append(a.ip.rsplit(".", 1)[0] + ".255")
    sent = []
    for t in targets:
        for p in (a.port, 7):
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
        raise SystemExit("error: no usable network interface to send the magic packet")
    if a.json:
        print(json.dumps({"ok": True, "mac": mac.upper(), "sent_to": sent}, ensure_ascii=False, indent=2))
    else:
        print(f"Wake-on-LAN sent for {mac.upper()} to {', '.join(sent)} (PC usually boots in 15-40 s)")
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="lanctl", description="Control LANChat smart devices on your LAN.")
    sub = p.add_subparsers(dest="cmd", required=True)

    def add_json(sp):
        sp.add_argument("--json", action="store_true", help="print JSON instead of text")

    sp = sub.add_parser("scan", help="discover devices on the LAN")
    sp.add_argument("--timeout", type=float, default=2.5)
    sp.add_argument("--hosts", default="", help="comma-separated IPs to probe directly")
    add_json(sp); sp.set_defaults(fn=cmd_scan)

    sp = sub.add_parser("list", help="list devices (shorter listen window)")
    sp.add_argument("--timeout", type=float, default=1.2)
    add_json(sp); sp.set_defaults(fn=cmd_scan)

    sp = sub.add_parser("status", help="full status of one device")
    sp.add_argument("device")
    add_json(sp); sp.set_defaults(fn=cmd_status)

    sp = sub.add_parser("switch", help="turn a device on/off/toggle")
    sp.add_argument("device")
    sp.add_argument("action", choices=["on", "off", "toggle"])
    add_json(sp); sp.set_defaults(fn=cmd_switch)

    sp = sub.add_parser("radar", help="read presence radar data")
    sp.add_argument("device", nargs="?")
    add_json(sp); sp.set_defaults(fn=cmd_radar)

    sp = sub.add_parser("wol", help="send a Wake-on-LAN magic packet")
    sp.add_argument("mac")
    sp.add_argument("--ip", default="")
    sp.add_argument("--port", type=int, default=9)
    add_json(sp); sp.set_defaults(fn=cmd_wol)

    a = p.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
