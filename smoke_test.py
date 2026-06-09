#!/usr/bin/env python3
"""Samsung AC SmartThings smoke test.

Modes:
  (no flags)      Read-only: list devices, print AC capabilities + status snapshot.
  --discover      Toggle-and-diff to find the attribute behind the 40% Home Alone mode.
  --set           Send setCoolingSetpoint (and optional --optional-mode) once, verify.
  --watch         Poll switch every --interval seconds; on off->on transition, log it
                  (and apply corrections if --set is also passed).

All writes gated behind --set. Default is safe/read-only.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

import requests

API_BASE = "https://api.smartthings.com/v1"
DEFAULT_SETPOINT = 28
DEFAULT_AC_MODE = "cool"
DEFAULT_POLL_INTERVAL = 15  # seconds; per-device cmd limit = 12/min
MIN_POLL_INTERVAL = 10


def env(name: str, required: bool = True) -> str:
    val = os.environ.get(name, "").strip()
    if required and not val:
        sys.exit(f"missing env var: {name}")
    return val


def session(token: str) -> requests.Session:
    s = requests.Session()
    s.headers.update({
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
        "Content-Type": "application/json",
    })
    return s


def _request(s: requests.Session, method: str, path: str, **kw) -> Any:
    url = f"{API_BASE}{path}"
    for _ in range(3):
        r = s.request(method, url, timeout=15, **kw)
        if r.status_code == 429:
            reset = int(r.headers.get("X-RateLimit-Reset", "5"))
            print(f"[rate-limit] sleeping {reset}s", file=sys.stderr)
            time.sleep(min(reset, 30))
            continue
        if not r.ok:
            sys.exit(f"{method} {path} -> {r.status_code}: {r.text}")
        return r.json() if r.text else {}
    sys.exit(f"{method} {path}: gave up after 3 retries")


def list_devices(s: requests.Session) -> list[dict]:
    return _request(s, "GET", "/devices").get("items", [])


def get_device(s: requests.Session, dev_id: str) -> dict:
    return _request(s, "GET", f"/devices/{dev_id}")


def get_status(s: requests.Session, dev_id: str) -> dict:
    return _request(s, "GET", f"/devices/{dev_id}/status")


def send_commands(s: requests.Session, dev_id: str, commands: list[dict]) -> dict:
    return _request(
        s, "POST", f"/devices/{dev_id}/commands",
        data=json.dumps({"commands": commands}),
    )


def find_ac(devices: list[dict]) -> dict | None:
    for d in devices:
        for comp in d.get("components", []) or []:
            for cap in comp.get("capabilities", []) or []:
                if cap.get("id") == "airConditionerMode":
                    return d
    return None


def device_capability_summary(device: dict) -> list[tuple[str, list[str]]]:
    out = []
    for comp in device.get("components", []) or []:
        cap_ids = [c.get("id") for c in (comp.get("capabilities") or []) if c.get("id")]
        out.append((comp.get("id", "?"), cap_ids))
    return out


def extract_attr(status: dict, component: str, capability: str, attr: str) -> Any:
    return (
        status.get("components", {})
        .get(component, {})
        .get(capability, {})
        .get(attr, {})
        .get("value")
    )


def print_summary(device: dict, status: dict) -> None:
    print("\n=== device ===")
    print(f"id    : {device.get('deviceId')}")
    print(f"label : {device.get('label')}")
    print(f"name  : {device.get('name')}")
    print(f"type  : {device.get('type')}")

    print("\n=== components / capabilities ===")
    for comp_id, caps in device_capability_summary(device):
        print(f"[{comp_id}]")
        for cap in caps:
            print(f"  - {cap}")

    print("\n=== key attributes ===")
    for cap, attr in [
        ("switch", "switch"),
        ("airConditionerMode", "airConditionerMode"),
        ("airConditionerMode", "supportedAcModes"),
        ("thermostatCoolingSetpoint", "coolingSetpoint"),
        ("temperatureMeasurement", "temperature"),
        ("custom.airConditionerOptionalMode", "acOptionalMode"),
        ("custom.airConditionerOptionalMode", "supportedAcOptionalMode"),
        ("custom.disabledCapabilities", "disabledCapabilities"),
    ]:
        val = extract_attr(status, "main", cap, attr)
        if val is not None:
            print(f"  {cap}.{attr} = {val!r}")


def flatten(d: Any, prefix: str = "") -> dict[str, Any]:
    """Flatten nested dict to dotted keys; non-dicts kept as values."""
    out: dict[str, Any] = {}
    if isinstance(d, dict):
        for k, v in d.items():
            key = f"{prefix}.{k}" if prefix else k
            if isinstance(v, dict):
                out.update(flatten(v, key))
            else:
                out[key] = v
    else:
        out[prefix] = d
    return out


def diff_status(before: dict, after: dict) -> list[tuple[str, Any, Any]]:
    fb, fa = flatten(before), flatten(after)
    ignore_suffixes = (".timestamp",)
    changes = []
    for k in sorted(set(fb) | set(fa)):
        if k.endswith(ignore_suffixes):
            continue
        b, a = fb.get(k), fa.get(k)
        if b != a:
            changes.append((k, b, a))
    return changes


def discover(s: requests.Session, dev_id: str) -> None:
    print("\n=== discovery: capture status before ===")
    before = get_status(s, dev_id)
    before_path = Path("status_before.json")
    before_path.write_text(json.dumps(before, indent=2))
    print(f"wrote {before_path}")

    print(
        "\n>>> NOW: in the SmartThings app, toggle the AC into 40% / "
        "Home Alone / energy-saver mode (whatever your model calls it). "
        "Wait for it to settle. Press Enter when done."
    )
    try:
        input()
    except EOFError:
        pass

    print("\n=== discovery: capture status after ===")
    after = get_status(s, dev_id)
    after_path = Path("status_after.json")
    after_path.write_text(json.dumps(after, indent=2))
    print(f"wrote {after_path}")

    changes = diff_status(before, after)
    print(f"\n=== diff: {len(changes)} change(s) ===")
    for k, b, a in changes:
        print(f"  {k}")
        print(f"      before: {b!r}")
        print(f"      after : {a!r}")
    if not changes:
        print("  (no changes detected -- was the mode actually toggled?)")
    print(
        "\nLook for a *.acOptionalMode-style attribute. That value is your "
        "argument to setAcOptionalMode. If only an `execute` payload changed, "
        "the 40% mode needs the raw OCF execute path."
    )


def build_set_commands(setpoint: int | None, optional_mode: str | None,
                       ac_mode: str | None) -> list[dict]:
    cmds = []
    if ac_mode:
        cmds.append({
            "component": "main",
            "capability": "airConditionerMode",
            "command": "setAirConditionerMode",
            "arguments": [ac_mode],
        })
    if setpoint is not None:
        cmds.append({
            "component": "main",
            "capability": "thermostatCoolingSetpoint",
            "command": "setCoolingSetpoint",
            "arguments": [setpoint],
        })
    if optional_mode:
        cmds.append({
            "component": "main",
            "capability": "custom.airConditionerOptionalMode",
            "command": "setAcOptionalMode",
            "arguments": [optional_mode],
        })
    return cmds


def apply_set(s: requests.Session, dev_id: str, setpoint: int | None,
              optional_mode: str | None, ac_mode: str | None) -> None:
    cmds = build_set_commands(setpoint, optional_mode, ac_mode)
    if not cmds:
        print("no commands to send")
        return
    print(f"\n=== sending {len(cmds)} command(s) ===")
    for c in cmds:
        print(f"  {c['capability']}.{c['command']}({c['arguments']})")
    resp = send_commands(s, dev_id, cmds)
    print(f"response: {resp}")
    time.sleep(2)
    print("\n=== verify ===")
    after = get_status(s, dev_id)
    for cap, attr in [
        ("airConditionerMode", "airConditionerMode"),
        ("thermostatCoolingSetpoint", "coolingSetpoint"),
        ("custom.airConditionerOptionalMode", "acOptionalMode"),
    ]:
        val = extract_attr(after, "main", cap, attr)
        if val is not None:
            print(f"  {cap}.{attr} = {val!r}")


def watch(s: requests.Session, dev_id: str, interval: int,
          do_set: bool, setpoint: int | None, optional_mode: str | None,
          ac_mode: str | None) -> None:
    if interval < MIN_POLL_INTERVAL:
        sys.exit(f"--interval must be >= {MIN_POLL_INTERVAL} (rate-limit safety)")
    print(f"\n=== watching switch every {interval}s (Ctrl-C to stop) ===")
    print(f"action on off->on: "
          f"{'apply corrections' if do_set else 'log only (no --set)'}")
    prev: str | None = None
    while True:
        try:
            status = get_status(s, dev_id)
            sw = extract_attr(status, "main", "switch", "switch")
            now = datetime.now().strftime("%H:%M:%S")
            print(f"[{now}] switch={sw} prev={prev}")
            if prev == "off" and sw == "on":
                print(f"[{now}] *** off->on transition detected ***")
                if do_set:
                    apply_set(s, dev_id, setpoint, optional_mode, ac_mode)
                else:
                    print("(skipping correction: --set not provided)")
            prev = sw
            time.sleep(interval)
        except KeyboardInterrupt:
            print("\nstopped")
            return
        except requests.RequestException as e:
            print(f"[warn] request error: {e}; retrying in {interval}s",
                  file=sys.stderr)
            time.sleep(interval)


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("--device-id", help="override AC_DEVICE_ID env var")
    p.add_argument("--discover", action="store_true",
                   help="toggle-and-diff to find the 40 percent mode attribute")
    p.add_argument("--set", dest="do_set", action="store_true",
                   help="actually send commands (off by default)")
    p.add_argument("--setpoint", type=int, default=DEFAULT_SETPOINT,
                   help=f"cooling setpoint (default {DEFAULT_SETPOINT})")
    p.add_argument("--optional-mode", default=None,
                   help="value for custom.airConditionerOptionalMode "
                        "(e.g. windFree); discover yours with --discover")
    p.add_argument("--ac-mode", default=None,
                   help=f"airConditionerMode value (e.g. {DEFAULT_AC_MODE}); "
                        "omit to leave unchanged")
    p.add_argument("--watch", action="store_true",
                   help="poll switch and act on off->on transitions")
    p.add_argument("--interval", type=int, default=DEFAULT_POLL_INTERVAL,
                   help=f"poll interval seconds (default {DEFAULT_POLL_INTERVAL}, "
                        f"min {MIN_POLL_INTERVAL})")
    return p.parse_args()


def main() -> None:
    args = parse_args()
    token = env("SMARTTHINGS_TOKEN")
    s = session(token)

    dev_id = args.device_id or os.environ.get("AC_DEVICE_ID", "").strip()
    if not dev_id:
        print("AC_DEVICE_ID not set -- listing devices to find the AC...")
        devices = list_devices(s)
        print(f"found {len(devices)} device(s):")
        for d in devices:
            print(f"  - {d.get('deviceId')}  {d.get('label')!r}  ({d.get('name')})")
        ac = find_ac(devices)
        if not ac:
            sys.exit("no device with airConditionerMode capability found")
        dev_id = ac["deviceId"]
        print(f"\nusing AC: {dev_id} ({ac.get('label')!r})")
        print("tip: export AC_DEVICE_ID to skip this step next time")

    device = get_device(s, dev_id)
    status = get_status(s, dev_id)
    print_summary(device, status)

    if args.discover:
        discover(s, dev_id)
        return

    if args.watch:
        watch(s, dev_id, args.interval, args.do_set,
              args.setpoint, args.optional_mode, args.ac_mode)
        return

    if args.do_set:
        apply_set(s, dev_id, args.setpoint, args.optional_mode, args.ac_mode)
        return

    print("\n(read-only run. use --discover, --set, or --watch.)")


if __name__ == "__main__":
    main()
