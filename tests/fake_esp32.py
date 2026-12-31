# -*- coding: utf-8 -*-
"""Simulated ESP32 smart socket / radar board + optional fake LANChat bridge.

Used by the test-suite, and handy for trying the MCP server or Skill without
hardware:

    python tests/fake_esp32.py --name "living-room" --port 18081 --mode normal
"""
from __future__ import annotations

import argparse
import hashlib
import json
import socket
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class FakeDevice:
    def __init__(self, name, mode="normal", port=0, udp_port=52347, radar=False,
                 presence=False, dist=0, announce=True, feedback=True, ver="3.8"):
        self.name = name
        self.mode = mode  # normal | stuck | miss
        self.radar = radar
        self.presence = presence
        self.dist = dist if presence else 0
        self.frames = 120 if radar else 0
        self.feedback = feedback
        self.cmd_on = False
        self.ver = ver
        self.udp_port = udp_port
        self.announce_on = announce
        self.id = "esp32-" + hashlib.md5(name.encode("utf-8")).hexdigest()[:12]
        self.httpd = ThreadingHTTPServer(("127.0.0.1", port), self._handler())
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        self._stop = threading.Event()
        self._threads = []

    # -- state ----------------------------------------------------------- #
    def actual(self):
        if self.radar and not self.feedback:
            return self.cmd_on
        if self.mode == "stuck":
            return True
        if self.mode == "miss":
            return False
        return self.cmd_on

    def status(self):
        actual = self.actual()
        cmd = self.cmd_on
        return {
            "ok": True, "on": actual, "cmd": cmd, "actual": actual,
            "stuck": bool(self.feedback and not cmd and actual),
            "miss": bool(self.feedback and cmd and not actual),
            "relay_ok": True, "fb": self.feedback, "fb_pin": 1 if self.feedback else -1,
            "fb_low": False, "fb_lv": 1 if actual else 0,
            "state": 2 if self.presence else 0,
            "presence": self.presence if self.radar else False,
            "radar": self.radar, "dist": self.dist,
            "moving": self.dist if self.presence else 0, "static": 0,
            "frames": self.frames, "csi": False, "tgt": 1 if self.presence else 0,
            "ver": self.ver,
        }

    def announce(self):
        st = self.status()
        caps = ["switch"] + (["presence"] if self.radar else [])
        return {
            "proto": "lanchat.smart", "id": self.id, "name": self.name, "kind": "esp",
            "ctrl": self.port, "caps": caps, "state": st["actual"], "cmd": st["cmd"],
            "fb": st["fb"], "stuck": st["stuck"], "miss": st["miss"],
            "presence": st["presence"], "radar": st["radar"], "csi": False,
            "dist": st["dist"], "target": st["state"], "moving": st["moving"],
            "static": 0, "frames": st["frames"], "ip": "127.0.0.1", "ver": self.ver,
        }

    # -- HTTP ------------------------------------------------------------ #
    def _handler(self):
        dev = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):  # silence
                pass

            def _send(self, obj, code=200):
                body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                u = urllib.parse.urlparse(self.path)
                q = urllib.parse.parse_qs(u.query)
                if u.path in ("/api/status", "/api/hello"):
                    self._send(dev.status())
                elif u.path == "/api/name":
                    new = (q.get("set") or [""])[0].strip()
                    if new:
                        dev.name = new[:24]
                    self._send({"ok": True, "name": dev.name})
                elif u.path == "/api/cmd":
                    action = (q.get("action") or ["status"])[0].lower()
                    if action == "on":
                        dev.cmd_on = True
                    elif action == "off":
                        dev.cmd_on = False
                    elif action == "toggle":
                        dev.cmd_on = not dev.cmd_on
                    st = dev.status()
                    if st["stuck"]:
                        msg = f"{dev.name} 命令已关，但灯侧还有电（触点粘连或灯被直通）"
                    elif st["miss"]:
                        msg = f"{dev.name} 命令已开，但没检测到灯侧有电（灯没接好或没通电）"
                    else:
                        msg = f"{dev.name} {'已打开' if st['actual'] else '已关闭'}"
                    self._send({
                        "ok": True, "on": st["actual"], "cmd": st["cmd"], "actual": st["actual"],
                        "stuck": st["stuck"], "miss": st["miss"], "presence": st["presence"],
                        "name": dev.name, "msg": msg,
                    })
                else:
                    self._send({"error": "not found"}, 404)

        return Handler

    # -- lifecycle ------------------------------------------------------- #
    def start(self):
        t = threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
        t.start()
        self._threads.append(t)
        if self.announce_on and self.udp_port:
            a = threading.Thread(target=self._announce_loop, daemon=True)
            a.start()
            self._threads.append(a)
        return self

    def _announce_loop(self):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            while not self._stop.is_set():
                try:
                    msg = json.dumps(self.announce(), ensure_ascii=False).encode("utf-8")
                    s.sendto(msg, ("127.0.0.1", self.udp_port))
                except OSError:
                    pass
                self._stop.wait(0.25)
        finally:
            s.close()

    def stop(self):
        self._stop.set()
        try:
            self.httpd.shutdown()
            self.httpd.server_close()
        except Exception:
            pass


class FakeBridge:
    """Minimal stand-in for the desktop LANChat HTTP API."""

    def __init__(self, devices, port=0):
        self.devices = devices
        bridge = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _send(self, obj):
                body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                u = urllib.parse.urlparse(self.path)
                if u.path == "/api/smart/list":
                    lst = []
                    for d in bridge.devices:
                        it = {"id": d.id, "name": d.name, "ip": "127.0.0.1", "ctrl": d.port,
                              "kind": "esp", "caps": ["switch"] + (["presence"] if d.radar else []),
                              "ver": d.ver, "online": True}
                        st = d.status()
                        it.update({"state": st["actual"], "cmd": st["cmd"], "actual": st["actual"],
                                   "stuck": st["stuck"], "miss": st["miss"], "fb": st["fb"],
                                   "presence": st["presence"], "radar": st["radar"],
                                   "dist": st["dist"], "frames": st["frames"]})
                        lst.append(it)
                    self._send({"ok": True, "list": lst,
                                "diag": {"udp_bind": 1, "udp_err": "", "smart_udp": 9, "smart_http": 0}})
                elif u.path == "/api/system":
                    self._send({"version": "2.8.1", "platform": "win32", "port": 8090, "ip": "192.168.1.117",
                                "online": 7, "firewall": True,
                                "smart_diag": {"udp_bind": 1, "smart_udp": 9, "smart_http": 0}})
                else:
                    self._send({"error": "not found"})

        self.httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}"

    def start(self):
        threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True).start()
        return self

    def stop(self):
        try:
            self.httpd.shutdown()
            self.httpd.server_close()
        except Exception:
            pass


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Run a simulated ESP32 smart socket for local testing.")
    ap.add_argument("--name", default="living-room")
    ap.add_argument("--port", type=int, default=18081)
    ap.add_argument("--mode", choices=["normal", "stuck", "miss"], default="normal")
    ap.add_argument("--udp-port", type=int, default=52347)
    ap.add_argument("--radar", action="store_true")
    ap.add_argument("--presence", action="store_true")
    ap.add_argument("--dist", type=int, default=120)
    ap.add_argument("--no-announce", action="store_true")
    a = ap.parse_args()
    dev = FakeDevice(a.name, a.mode, a.port, a.udp_port, radar=a.radar, presence=a.presence,
                     dist=a.dist, announce=not a.no_announce).start()
    print(f"fake device '{a.name}' on http://127.0.0.1:{dev.port} (mode={a.mode}, udp={a.udp_port}). Ctrl+C to stop.")
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        dev.stop()
