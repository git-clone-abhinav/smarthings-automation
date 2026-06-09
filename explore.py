#!/usr/bin/env python3
"""Power-knob exploration for SmartThings AC.

Three modes:

  --inspect
      Dump every attribute on the device, grouped by capability.
      Highlights power-control knobs and current watts.

  --sweep <capability>
      Cycle through every supported value of <capability>, dwell N seconds,
      record watts after each. Prints a table.

      Useful with:  custom.airConditionerOptionalMode  (off/sleep/quiet/speed)
                    airConditionerFanMode
                    airConditionerMode

  --probe <resource>
      Send execute(<resource>, {}) and print the raw OCF response.
      Use to poke samsungce.* paths the dashboard doesn't expose.

      Common Samsung OCF paths to try:
          mode/vs/0         modes / options
          temperature/0     setpoint info
          airFlow/0         airflow direction
          airFlowMode/vs/0  fan mode

Examples:
  python explore.py --inspect
  python explore.py --sweep custom.airConditionerOptionalMode --dwell 60
  python explore.py --probe mode/vs/0
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from typing import Any

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

import smoke_test as st

POWER_CAPS = {
    "switch", "airConditionerMode", "airConditionerFanMode",
    "thermostatCoolingSetpoint", "custom.airConditionerOptionalMode",
    "custom.airConditionerTropicalNightMode", "samsungce.quickControl",
    "samsungce.airConditionerAirFlowDirection", "demandResponseLoadControl",
    "powerConsumptionReport", "execute",
}

# capability -> (command, options_attr, current_attr)
SWEEPABLE = {
    "airConditionerMode": (
        "setAirConditionerMode", "supportedAcModes", "airConditionerMode"),
    "airConditionerFanMode": (
        "setFanMode", "supportedAcFanModes", "fanMode"),
    "custom.airConditionerOptionalMode": (
        "setAcOptionalMode", "supportedAcOptionalMode", "acOptionalMode"),
}


def _session() -> Any:
    token = os.environ.get("SMARTTHINGS_TOKEN", "").strip()
    if not token:
        sys.exit("SMARTTHINGS_TOKEN env var required")
    return st.session(token)


def _device_id(s: Any) -> str:
    dev_id = os.environ.get("AC_DEVICE_ID", "").strip()
    if dev_id:
        return dev_id
    devices = st.list_devices(s)
    ac = st.find_ac(devices)
    if not ac:
        sys.exit("no AC device found; set AC_DEVICE_ID")
    return ac["deviceId"]


def _watts(status: dict) -> int | None:
    pc = st.extract_attr(status, "main", "powerConsumptionReport",
                         "powerConsumption")
    if isinstance(pc, dict):
        return pc.get("power")
    return None


def _disabled(status: dict) -> set[str]:
    val = st.extract_attr(status, "main", "custom.disabledCapabilities",
                          "disabledCapabilities")
    return set(val or [])


def inspect(s: Any, dev_id: str) -> None:
    device = st.get_device(s, dev_id)
    status = st.get_status(s, dev_id)
    disabled = _disabled(status)

    print(f"\n=== {device.get('label')!r} ({dev_id}) ===")

    watts = _watts(status)
    print(f"\ncurrent draw: {watts} W" if watts is not None
          else "\npower draw: (not reported)")

    print("\n=== power knobs ===")
    comps = status.get("components", {})
    for comp_id, caps in comps.items():
        for cap_id, attrs in caps.items():
            if cap_id not in POWER_CAPS:
                continue
            marker = " [DISABLED]" if cap_id in disabled else ""
            print(f"\n[{comp_id}.{cap_id}]{marker}")
            for attr, payload in attrs.items():
                val = payload.get("value") if isinstance(payload, dict) else payload
                unit = payload.get("unit") if isinstance(payload, dict) else None
                u = f" {unit}" if unit else ""
                print(f"  {attr}: {val!r}{u}")

    print("\n=== other attributes (compact) ===")
    for comp_id, caps in comps.items():
        for cap_id, attrs in caps.items():
            if cap_id in POWER_CAPS:
                continue
            vals = {}
            for attr, payload in attrs.items():
                val = payload.get("value") if isinstance(payload, dict) else payload
                if val is None:
                    continue
                vals[attr] = val
            if vals:
                marker = " [DISABLED]" if cap_id in disabled else ""
                print(f"  {comp_id}.{cap_id}{marker}: {vals}")


def sweep(s: Any, dev_id: str, cap: str, dwell: int) -> None:
    if cap not in SWEEPABLE:
        sys.exit(f"unknown sweep capability: {cap}\n"
                 f"options: {', '.join(SWEEPABLE)}")
    command, options_attr, attr_name = SWEEPABLE[cap]

    status = st.get_status(s, dev_id)
    options = st.extract_attr(status, "main", cap, options_attr)
    if not options:
        sys.exit(f"no {options_attr} reported for {cap}")
    sw = st.extract_attr(status, "main", "switch", "switch")
    if sw != "on":
        print(f"WARN: switch={sw!r}; AC must be on to draw measurable power.")
        if input("continue anyway? [y/N] ").strip().lower() != "y":
            return

    original = st.extract_attr(status, "main", cap, attr_name)

    print(f"\nsweeping {cap}: {options}")
    print(f"dwell: {dwell}s per value")
    print(f"baseline {attr_name}={original!r}  watts={_watts(status)}")
    print()

    results = []
    for val in options:
        print(f"-> setting {cap} = {val!r}")
        st.send_commands(s, dev_id, [{
            "component": "main",
            "capability": cap,
            "command": command,
            "arguments": [val],
        }])
        print(f"   sleeping {dwell}s...")
        time.sleep(dwell)
        post = st.get_status(s, dev_id)
        w = _watts(post)
        confirmed = st.extract_attr(post, "main", cap, attr_name)
        results.append((val, confirmed, w))
        print(f"   {cap}={confirmed!r}  watts={w}")

    if original is not None:
        print(f"\nrestoring {cap} = {original!r}")
        st.send_commands(s, dev_id, [{
            "component": "main",
            "capability": cap,
            "command": command,
            "arguments": [original],
        }])

    print("\n=== sweep results ===")
    print(f"{'value':<20} {'confirmed':<20} {'watts':>8}")
    print("-" * 50)
    for val, confirmed, w in results:
        print(f"{str(val):<20} {str(confirmed):<20} {str(w):>8}")


def probe(s: Any, dev_id: str, resource: str, body: str | None) -> None:
    payload: Any = {}
    if body:
        try:
            payload = json.loads(body)
        except json.JSONDecodeError as e:
            sys.exit(f"--body must be valid JSON: {e}")
    print(f"sending execute({resource!r}, {payload})")
    resp = st.send_commands(s, dev_id, [{
        "component": "main",
        "capability": "execute",
        "command": "execute",
        "arguments": [resource, payload],
    }])
    print("\nresponse:")
    print(json.dumps(resp, indent=2))

    print("\nre-reading execute attribute...")
    time.sleep(1)
    status = st.get_status(s, dev_id)
    ex = status.get("components", {}).get("main", {}).get("execute", {})
    print(json.dumps(ex, indent=2))


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--inspect", action="store_true",
                   help="dump all attributes")
    g.add_argument("--sweep", metavar="CAPABILITY",
                   help=f"sweep a capability ({'|'.join(SWEEPABLE)})")
    g.add_argument("--probe", metavar="RESOURCE",
                   help="send execute(<resource>) and print response")
    p.add_argument("--dwell", type=int, default=60,
                   help="seconds to wait between sweep steps (default 60)")
    p.add_argument("--body", default=None,
                   help="JSON body for --probe (default: {})")
    return p.parse_args()


def main() -> None:
    args = parse_args()
    s = _session()
    dev_id = _device_id(s)
    if args.inspect:
        inspect(s, dev_id)
    elif args.sweep:
        sweep(s, dev_id, args.sweep, args.dwell)
    elif args.probe:
        probe(s, dev_id, args.probe, args.body)


if __name__ == "__main__":
    main()
