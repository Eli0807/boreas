"""boreasd socket client and the boreasctl command line."""

from __future__ import annotations

import json
import re
import socket
import sys
import time

from .config import FAN_LED_VALUES
from .daemon import SOCKET
from .keylayout import LAYOUTS


class DaemonError(Exception):
    pass


def call(cmd: str, timeout: float = 30, *, _stop=None, **kw) -> dict:
    # wait_key uses timeout as the server's wait duration; leave time to send its answer.
    if cmd == "wait_key":
        kw["timeout"] = timeout
        timeout = min(timeout, 25) + 5
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(min(timeout, 0.2) if _stop is not None else timeout)
        try:
            s.connect(SOCKET)
        except OSError as e:
            raise DaemonError(f"Could not connect to boreasd ({e}). Is the service running?") from e
        try:
            s.sendall((json.dumps({"cmd": cmd, **kw}) + "\n").encode())
            buf = b""
            deadline = time.monotonic() + timeout
            if _stop is not None:
                s.settimeout(0.2)
            while not buf.endswith(b"\n"):
                if _stop is not None and _stop.is_set():
                    raise DaemonError("Request cancelled")
                try:
                    chunk = s.recv(65536)
                except socket.timeout:
                    if _stop is None or time.monotonic() >= deadline:
                        raise
                    continue
                if not chunk:
                    break
                buf += chunk
        except OSError as e:  # a timeout or a reset while the service is busy or restarting
            raise DaemonError(f"Could not connect to boreasd ({e}). Is the service running?") from e
    try:
        resp = json.loads(buf or b"{}")
    except ValueError as e:  # the service went away in the middle of its answer
        raise DaemonError(f"Could not connect to boreasd ({e}). Is the service running?") from e
    if not isinstance(resp, dict):
        raise DaemonError("unknown error")
    if not resp.pop("ok", False):
        raise DaemonError(resp.get("error", "unknown error"))
    return resp


USAGE = """usage: boreasctl COMMAND
  status                  status (JSON)
  mode silent|balanced|turbo|next|prev|<id>
  gpu eco|standard|optimized|ultimate|smart
  gpu-backend firmware|cardwire [--start-cardwired]
  charge 40..100          charge limit
  kbd 0..3                keyboard backlight
  aura keys               use saved per-key colors
  aura-key list           list valid key ids
  aura-key <id> <#rrggbb|off> [<id> <#rrggbb|off> ...]
  rog-key open|next|none  ROG key action
  fan-key next|none       fan key action
  fan-led mode|off        fan key color
  cputemp 75..95|default  CPU temperature target of the active mode
  cpufloor <W>|min        sustained power floor (SPL) of the active mode's target
  reapply [--boot]        re-apply all settings
"""

NAMES = {"sessiz": 2, "silent": 2, "quiet": 2, "dengeli": 0, "balanced": 0, "turbo": 1, "performance": 1}


def main(argv: list[str] | None = None) -> int:
    a = sys.argv[1:] if argv is None else argv
    try:
        if not a or a[0] in ("-h", "--help"):
            print(USAGE)
            return 0
        if a[0] == "status":
            print(json.dumps(call("status"), indent=2, ensure_ascii=False))
        elif a[0] in ("rog-key", "fan-key"):
            choices = ("open", "next", "none") if a[0] == "rog-key" else ("next", "none")
            if len(a) != 2 or a[1] not in choices:
                print(USAGE, file=sys.stderr)
                return 2
            call("set_" + a[0].replace("-", "_"), value="next_mode" if a[1] == "next" else a[1])
        elif a[0] == "fan-led" and len(a) == 2 and a[1] in FAN_LED_VALUES:
            call("set_fan_led", value=a[1])
        elif a[0] == "mode" and len(a) > 1:
            if a[1] in ("next", "prev"):
                r = call("cycle_mode", back=a[1] == "prev")
                print(r["mode"])
            else:
                call("set_mode", mode=NAMES.get(a[1].lower(), a[1]))
        elif a[0] == "gpu" and len(a) > 1:
            r = call("set_gpu", target=a[1], timeout=60)
            if r.get("reboot"):
                print("The GPU mode will take effect after a reboot.")
            if r.get("deferred"):
                print("dGPU in use: " + ", ".join(r["busy"]))
        elif a[0] == "gpu-backend" and len(a) > 1:
            backend, flags = a[1].lower(), {}
            if len(a) > 2:
                if a[2:] == ["--start-cardwired"] and backend == "cardwire":
                    flags["start_cardwired"] = True
                else:
                    print("error: invalid gpu-backend option", file=sys.stderr)
                    return 1
            r = call("set_gpu_backend", backend=backend, timeout=90, **flags)
            print(f"GPU backend: {r.get('backend')}")
        elif a[0] == "charge" and len(a) > 1:
            call("set_charge_limit", value=int(a[1]))
        elif a[0] == "kbd" and len(a) > 1:
            call("set_kbd", brightness=int(a[1]))
        elif a[0] == "aura" and a[1:] == ["keys"]:
            call("set_aura", mode="keys")
        elif a[0] == "aura-key":
            key_ids = LAYOUTS["strix17"]["leds"]
            if a[1:] == ["list"]:
                print("\n".join(key_ids))
                return 0
            requested = [key.lower() for key in a[1::2]]
            if any(key not in key_ids for key in requested):
                print("Valid key ids:\n" + "\n".join(key_ids), file=sys.stderr)
                return 2
            colors = {}
            valid = len(a) >= 3 and len(a) % 2 == 1
            for key, value in zip(requested, a[2::2]):
                if not (value == "off" or re.fullmatch(r"#[0-9a-fA-F]{6}", value)):
                    valid = False
                    break
                colors[key] = [0, 0, 0] if value == "off" else [int(value[i:i + 2], 16) for i in (1, 3, 5)]
            if not valid:
                print(USAGE, file=sys.stderr)
                return 2
            call("set_aura", mode="keys", keys=colors)
        elif a[0] == "cputemp" and len(a) > 1:
            mode = call("status")["mode"]
            temp = None if a[1] == "default" else int(a[1])
            call("update_mode", mode=mode, data={"cpu_temp": temp})
        elif a[0] == "cpufloor" and len(a) > 1:
            mode = call("status")["mode"]
            floor = None if a[1] == "min" else int(a[1])
            call("update_mode", mode=mode, data={"cpu_temp_floor_w": floor})
        elif a[0] == "reapply":
            call("reapply", boot="--boot" in a)
        else:
            print(USAGE, file=sys.stderr)
            return 2
    except DaemonError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    except ValueError:
        print(f"error: '{a[1]}' is not a number\n\n{USAGE}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
