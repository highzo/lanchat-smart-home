# -*- coding: utf-8 -*-
"""Tests for skill/lanchat-smart-home/scripts/lanctl.py (subprocess CLI).

Run: python tests/test_lanctl.py
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fake_esp32 import FakeDevice  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
CLI = ROOT / "skill" / "lanchat-smart-home" / "scripts" / "lanctl.py"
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
            p = s.getsockname()[1]
        finally:
            s.close()
        if 40000 < p < 60000:
            return p


def run(args, udp, timeout=30):
    env = os.environ.copy()
    env.pop("LANCHAT_URL", None)
    env["LANCHAT_SMART_UDP_PORT"] = str(udp)
    env["PYTHONIOENCODING"] = "utf-8"
    p = subprocess.run([sys.executable, str(CLI)] + args, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", env=env, timeout=timeout)
    return p.returncode, p.stdout, p.stderr


def main():
    udp = free_udp_port()
    devs = [
        FakeDevice("客厅插座", "normal", 0, udp),
        FakeDevice("书房雷达", "normal", 0, udp, radar=True, presence=True, dist=150),
        FakeDevice("爸爸台灯", "stuck", 0, udp),
    ]
    for d in devs:
        d.start()
    print(f"fake devices on UDP {udp}: " + ", ".join(f"{d.name}:{d.port}" for d in devs))
    try:
        rc, out, err = run(["scan", "--timeout", "1.2", "--json"], udp)
        data = json.loads(out)
        check(rc == 0 and data["count"] == 3, "scan --json finds 3", out[:200] + err)
        names = {d["name"] for d in data["devices"]}
        check(names == {"客厅插座", "书房雷达", "爸爸台灯"}, "names", str(names))

        rc, out, err = run(["scan", "--timeout", "1.0"], udp)
        check(rc == 0 and "客厅插座" in out and "stuck" in out.lower(), "scan text output mentions stuck", out)

        rc, out, err = run(["status", "客厅插座", "--json"], udp)
        data = json.loads(out)
        check(rc == 0 and data["device"]["actual_on"] is False, "status off", out[:200])

        rc, out, err = run(["switch", "客厅插座", "on", "--json"], udp)
        data = json.loads(out)
        check(rc == 0 and data["device"]["actual_on"] is True and data["action"] == "on", "switch on", out[:200])

        rc, out, err = run(["switch", "客厅", "off"], udp)
        check(rc == 0 and "OFF" in out, "fuzzy switch off text", out)

        rc, out, err = run(["switch", "爸爸台灯", "off", "--json"], udp)
        data = json.loads(out)
        check(rc == 0 and data["device"]["stuck"] is True
              and any("stuck" in w for w in data["device"]["warnings"]), "stuck warning", out[:300])

        rc, out, err = run(["radar", "--json"], udp)
        data = json.loads(out)
        check(rc == 0 and len(data["devices"]) == 1 and data["devices"][0]["presence"] is True
              and data["devices"][0]["distance_cm"] == 150, "radar only lists radar device", out[:300])

        rc, out, err = run(["status", "没有这个设备", "--json"], udp)
        check(rc != 0 and "not found" in (err + out), "unknown device error", out + err)

        rc, out, err = run(["wol", "not-a-mac"], udp)
        check(rc != 0 and "invalid MAC" in (err + out), "invalid MAC", out + err)

        rc, out, err = run(["wol", "AA:BB:CC:DD:EE:FF", "--json"], udp)
        data = json.loads(out)
        check(rc == 0 and data["ok"] and data["sent_to"], "wol ok", out)
    finally:
        for d in devs:
            d.stop()
    print(f"\nALL PASSED ({PASSED} checks)")


if __name__ == "__main__":
    main()
