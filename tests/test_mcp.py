# -*- coding: utf-8 -*-
"""End-to-end tests for mcp/server.py against simulated ESP32 devices.

Run: python tests/test_mcp.py
"""
from __future__ import annotations

import json
import os
import queue
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fake_esp32 import FakeBridge, FakeDevice  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
SERVER = ROOT / "mcp" / "server.py"
PASSED = 0


def check(cond, label, extra=""):
    global PASSED
    if cond:
        PASSED += 1
        print(f"  ok  {label}")
    else:
        print(f"  FAIL {label} {extra}")
        raise AssertionError(f"{label} {extra}")


def free_udp_port():
    while True:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        finally:
            s.close()
        if 40000 < port < 60000:
            return port


class MCPClient:
    def __init__(self, env=None):
        e = os.environ.copy()
        e.pop("LANCHAT_URL", None)
        e["PYTHONIOENCODING"] = "utf-8"
        e.update(env or {})
        self.proc = subprocess.Popen(
            [sys.executable, "-u", str(SERVER)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, env=e, cwd=str(ROOT))
        self.q = queue.Queue()
        self.err = []
        self._id = 0
        threading.Thread(target=self._read_out, daemon=True).start()
        threading.Thread(target=self._read_err, daemon=True).start()

    def _read_out(self):
        for raw in iter(self.proc.stdout.readline, b""):
            line = raw.decode("utf-8", "replace").strip()
            if line:
                self.q.put(line)

    def _read_err(self):
        for raw in iter(self.proc.stderr.readline, b""):
            self.err.append(raw.decode("utf-8", "replace").rstrip())

    def send(self, obj):
        data = (json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8")
        self.proc.stdin.write(data)
        self.proc.stdin.flush()

    def request(self, method, params=None, timeout=20):
        self._id += 1
        rid = self._id
        msg = {"jsonrpc": "2.0", "id": rid, "method": method}
        if params is not None:
            msg["params"] = params
        self.send(msg)
        deadline = time.time() + timeout
        while True:
            left = deadline - time.time()
            if left <= 0:
                raise TimeoutError(f"no reply to {method}; stderr={self.err[-5:]}")
            try:
                line = self.q.get(timeout=left)
            except queue.Empty:
                continue
            data = json.loads(line)
            if data.get("id") == rid:
                return data

    def notify(self, method, params=None):
        msg = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        self.send(msg)

    def call(self, name, arguments=None, timeout=25):
        resp = self.request("tools/call", {"name": name, "arguments": arguments or {}}, timeout=timeout)
        if "error" in resp:
            return {"ok": False, "error": resp["error"]}, True
        result = resp["result"]
        payload = json.loads(result["content"][0]["text"])
        return payload, bool(result.get("isError"))

    def close(self):
        try:
            self.proc.stdin.close()
        except Exception:
            pass
        try:
            self.proc.wait(timeout=5)
        except Exception:
            self.proc.kill()


def main():
    udp = free_udp_port()
    devs = [
        FakeDevice("客厅插座", "normal", 0, udp),
        FakeDevice("书房雷达", "normal", 0, udp, radar=True, presence=True, dist=120),
        FakeDevice("爸爸台灯", "stuck", 0, udp),
        FakeDevice("车库插座", "miss", 0, udp),
    ]
    for d in devs:
        d.start()
    print(f"fake devices up on UDP {udp}: " + ", ".join(f"{d.name}:{d.port}" for d in devs))

    cli = MCPClient({"LANCHAT_SMART_UDP_PORT": str(udp)})
    try:
        r = cli.request("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                       "clientInfo": {"name": "tests", "version": "1"}})
        res = r["result"]
        check(res["protocolVersion"] == "2025-06-18", "initialize negotiates protocol")
        check(res["serverInfo"]["name"] == "lanchat-smart-home", "serverInfo.name")
        check("tools" in res["capabilities"], "tools capability advertised")
        cli.notify("notifications/initialized")

        assert cli.request("ping")["result"] == {}
        print("  ok  ping")

        tl = cli.request("tools/list")["result"]["tools"]
        names = [t["name"] for t in tl]
        check(set(names) == {"lan_scan", "lan_list", "lan_status", "lan_radar", "lan_switch",
                             "lan_wol", "lan_server_info"}, "tools/list returns 7 tools", str(names))
        for t in tl:
            check(t["inputSchema"]["type"] == "object" and t["description"], f"schema ok: {t['name']}")

        err = cli.request("no/such/method")
        check(err["error"]["code"] == -32601, "unknown method -> -32601")

        # --- discovery ---------------------------------------------------- #
        p, is_err = cli.call("lan_scan", {"timeout": 1.2})
        check(not is_err and p["ok"], "lan_scan ok", str(p)[:200])
        check(p["count"] == 4, "lan_scan finds 4 devices", f"count={p.get('count')} {p.get('notes')}")
        by_name = {d["name"]: d for d in p["devices"]}
        check(set(by_name) == {"客厅插座", "书房雷达", "爸爸台灯", "车库插座"}, "device names", str(list(by_name)))
        check(by_name["书房雷达"]["presence"] is True and by_name["书房雷达"]["distance_cm"] == 120,
              "radar presence + distance in scan")
        check(by_name["爸爸台灯"]["stuck"] is True and any("stuck" in w for w in by_name["爸爸台灯"].get("warnings", [])),
              "stuck reported in scan")

        # --- switching ---------------------------------------------------- #
        p, is_err = cli.call("lan_switch", {"device": "客厅插座", "action": "on", "timeout": 0.9})
        check(not is_err and p["actual_on"] is True and p["commanded_on"] is True, "switch on -> actual_on true", str(p))
        check("ON" in p["summary"], "summary mentions ON")

        p, is_err = cli.call("lan_switch", {"device": "客厅", "action": "off", "timeout": 0.9})
        check(not is_err and p["actual_on"] is False and p["warnings"] == [], "fuzzy name + switch off", str(p))

        p, is_err = cli.call("lan_switch", {"device": "客厅插座", "action": "toggle", "timeout": 0.9})
        check(not is_err and p["actual_on"] is True, "toggle -> on", str(p))

        # invalid action is reported as a tool error, not a crash
        p, is_err = cli.call("lan_switch", {"device": "客厅插座", "action": "explode", "timeout": 0.9})
        check(is_err and "action must be" in p["error"], "invalid action rejected", str(p))

        # --- status / warnings -------------------------------------------- #
        p, is_err = cli.call("lan_status", {"device": "书房雷达", "timeout": 0.9})
        check(not is_err and p["device"]["presence"] is True and p["device"]["distance_cm"] == 120,
              "lan_status radar", str(p)[:200])
        check(p["device"]["raw"]["ver"] == "3.8", "raw status passed through")

        p, is_err = cli.call("lan_status", {"device": "爸爸台灯", "timeout": 0.9})
        check(not is_err and p["device"]["stuck"] is True and p["device"]["actual_on"] is True
              and p["device"]["commanded_on"] is False, "stuck device: cmd off, actual on", str(p)[:300])

        p, is_err = cli.call("lan_switch", {"device": "车库插座", "action": "on", "timeout": 0.9})
        check(not is_err and p["actual_on"] is False and p["commanded_on"] is True
              and any("miss" in w for w in p["warnings"]) and "note" in p,
              "miss device: cmd on, actual off, note present", str(p))

        # --- radar list ---------------------------------------------------- #
        p, is_err = cli.call("lan_radar", {"timeout": 1.0})
        check(not is_err and p["count"] == 1 and p["devices"][0]["name"] == "书房雷达"
              and p["devices"][0]["radar_active"] is True, "lan_radar lists only radar device", str(p)[:240])

        # --- errors -------------------------------------------------------- #
        p, is_err = cli.call("lan_status", {"device": "不存在的设备", "timeout": 0.9})
        check(is_err and "Available:" in p["error"], "unknown device error lists available", str(p)[:200])

        p, is_err = cli.call("lan_wol", {"mac": "not-a-mac"})
        check(is_err and "invalid MAC" in p["error"], "bad MAC rejected")
        p, is_err = cli.call("lan_wol", {"mac": "AA:BB:CC:DD:EE:FF", "ip": "192.168.1.50"})
        check(not is_err and p["ok"] and p["sent_to"], "wol sent", str(p))

        p, is_err = cli.call("lan_server_info")
        check(not is_err and p["configured"] is False and "LANCHAT_URL" in p["hint"], "server_info unconfigured hint")
    finally:
        cli.close()

    # --- desktop bridge mode -------------------------------------------- #
    bridge = FakeBridge(devs).start()
    cli2 = MCPClient({"LANCHAT_SMART_UDP_PORT": str(free_udp_port()), "LANCHAT_URL": bridge.url})
    try:
        cli2.request("initialize", {"protocolVersion": "2025-03-26", "capabilities": {},
                                    "clientInfo": {"name": "tests", "version": "1"}})
        cli2.notify("notifications/initialized")
        p, is_err = cli2.call("lan_server_info")
        check(not is_err and p["configured"] is True and p["service"]["version"] == "2.8.1",
              "bridge lan_server_info", str(p))
        p, is_err = cli2.call("lan_list", {"timeout": 0.6})
        check(not is_err and p["count"] == 4, "bridge lan_list sees 4 devices", str(p)[:240])
        p, is_err = cli2.call("lan_switch", {"device": "客厅插座", "action": "off", "timeout": 0.6})
        check(not is_err and p["actual_on"] is False, "bridge switch off", str(p))
    finally:
        cli2.close()
        bridge.stop()
        for d in devs:
            d.stop()

    print(f"\nALL PASSED ({PASSED} checks)")


if __name__ == "__main__":
    main()
