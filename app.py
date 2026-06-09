#!/usr/bin/env python3
"""Flask dashboard for SmartThings devices.

Run:
  export SMARTTHINGS_TOKEN=...
  python app.py            # http://127.0.0.1:5000

Pages:
  /              device list
  /d/<id>        device controls + live status

JSON API:
  GET  /api/devices
  GET  /api/d/<id>            device + controls
  GET  /api/d/<id>/status     refresh payload (for polling)
  POST /api/d/<id>/cmd        body: {capability, command, arguments}
"""

from __future__ import annotations

import os
import sys
from typing import Any

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

from flask import Flask, abort, jsonify, render_template, request

import smoke_test as st

app = Flask(__name__)


# Capability -> writable control spec.
CONTROLS: dict[str, dict[str, Any]] = {
    "switch": {
        "label": "Power",
        "control": "buttons",
        "attr": "switch",
        "commands": {"On": "on", "Off": "off"},
    },
    "airConditionerMode": {
        "label": "Mode",
        "control": "select",
        "attr": "airConditionerMode",
        "options_attr": "supportedAcModes",
        "command": "setAirConditionerMode",
        "arg_type": "string",
    },
    "airConditionerFanMode": {
        "label": "Fan",
        "control": "select",
        "attr": "fanMode",
        "options_attr": "supportedAcFanModes",
        "command": "setFanMode",
        "arg_type": "string",
    },
    "thermostatCoolingSetpoint": {
        "label": "Cooling setpoint",
        "control": "number",
        "attr": "coolingSetpoint",
        "command": "setCoolingSetpoint",
        "arg_type": "number",
        "min": 16, "max": 30, "step": 1,
    },
    "custom.airConditionerOptionalMode": {
        "label": "Optional mode",
        "control": "select",
        "attr": "acOptionalMode",
        "options_attr": "supportedAcOptionalMode",
        "command": "setAcOptionalMode",
        "arg_type": "string",
    },
    "fanOscillationMode": {
        "label": "Oscillation",
        "control": "select",
        "attr": "fanOscillationMode",
        "options_attr": "supportedFanOscillationModes",
        "command": "setFanOscillationMode",
        "arg_type": "string",
    },
    "samsungce.airConditionerBeep": {
        "label": "Beep",
        "control": "select",
        "attr": "beep",
        "options_attr": "supportedBeepModes",
        "command": "setBeep",
        "arg_type": "string",
    },
    "samsungce.airConditionerLighting": {
        "label": "Display light",
        "control": "select",
        "attr": "lighting",
        "options_attr": "supportedLightingLevels",
        "command": "setLightingLevel",
        "arg_type": "string",
    },
    "custom.airConditionerTropicalNightMode": {
        "label": "Tropical night (hours)",
        "control": "number",
        "attr": "acTropicalNightModeLevel",
        "command": "setAcTropicalNightModeLevel",
        "arg_type": "number",
        "min": 0, "max": 12, "step": 1,
    },
    "custom.autoCleaningMode": {
        "label": "Auto cleaning",
        "control": "select",
        "attr": "autoCleaningMode",
        "options_attr": "supportedAutoCleaningModes",
        "command": "setAutoCleaningMode",
        "arg_type": "string",
    },
    "audioVolume": {
        "label": "Volume",
        "control": "number",
        "attr": "volume",
        "command": "setVolume",
        "arg_type": "number",
        "min": 0, "max": 100, "step": 1,
    },
}

READ_ONLY_ATTRS = [
    ("temperatureMeasurement", "temperature", "Room temperature"),
    ("relativeHumidityMeasurement", "humidity", "Humidity"),
    ("custom.energyType", "energyType", "Energy type"),
    ("custom.dustFilter", "dustFilterStatus", "Dust filter"),
]


def _session() -> Any:
    token = os.environ.get("SMARTTHINGS_TOKEN", "").strip()
    if not token:
        abort(500, "SMARTTHINGS_TOKEN env var not set")
    return st.session(token)


def _disabled_caps(status: dict) -> set[str]:
    val = st.extract_attr(
        status, "main", "custom.disabledCapabilities", "disabledCapabilities"
    )
    return set(val or [])


def _build_controls(device: dict, status: dict) -> list[dict]:
    disabled = _disabled_caps(status)
    out: list[dict] = []
    for comp in device.get("components", []) or []:
        comp_id = comp.get("id", "main")
        for cap in comp.get("capabilities") or []:
            cap_id = cap.get("id")
            if not cap_id or cap_id in disabled:
                continue
            spec = CONTROLS.get(cap_id)
            if not spec:
                continue
            current = st.extract_attr(status, comp_id, cap_id, spec["attr"])
            options = None
            if spec.get("options_attr"):
                options = st.extract_attr(
                    status, comp_id, cap_id, spec["options_attr"]
                )
            out.append({
                "component": comp_id,
                "capability": cap_id,
                "label": spec["label"],
                "control": spec["control"],
                "attr": spec["attr"],
                "current": current,
                "options": options,
                "commands": spec.get("commands"),
                "command": spec.get("command"),
                "arg_type": spec.get("arg_type"),
                "min": spec.get("min"),
                "max": spec.get("max"),
                "step": spec.get("step"),
            })
    return out


def _readonly_facts(status: dict) -> list[dict]:
    out = []
    for cap, attr, label in READ_ONLY_ATTRS:
        val = st.extract_attr(status, "main", cap, attr)
        if val is not None:
            out.append({"label": label, "capability": cap, "attr": attr, "value": val})
    return out


@app.get("/")
def index():
    s = _session()
    devices = st.list_devices(s)
    return render_template("index.html", devices=devices)


@app.get("/d/<dev_id>")
def device_page(dev_id: str):
    return render_template("device.html", device_id=dev_id)


@app.get("/api/devices")
def api_devices():
    s = _session()
    devices = st.list_devices(s)
    return jsonify([
        {
            "deviceId": d.get("deviceId"),
            "label": d.get("label"),
            "name": d.get("name"),
            "type": d.get("type"),
        }
        for d in devices
    ])


@app.get("/api/d/<dev_id>")
def api_device(dev_id: str):
    s = _session()
    device = st.get_device(s, dev_id)
    status = st.get_status(s, dev_id)
    return jsonify({
        "deviceId": device.get("deviceId"),
        "label": device.get("label"),
        "name": device.get("name"),
        "type": device.get("type"),
        "controls": _build_controls(device, status),
        "readonly": _readonly_facts(status),
        "all_capabilities": [
            {"component": c.get("id"), "capabilities":
                [cap.get("id") for cap in (c.get("capabilities") or [])]}
            for c in (device.get("components") or [])
        ],
        "disabled": sorted(_disabled_caps(status)),
    })


@app.get("/api/d/<dev_id>/status")
def api_status(dev_id: str):
    s = _session()
    device = st.get_device(s, dev_id)
    status = st.get_status(s, dev_id)
    return jsonify({
        "controls": _build_controls(device, status),
        "readonly": _readonly_facts(status),
    })


@app.post("/api/d/<dev_id>/cmd")
def api_cmd(dev_id: str):
    body = request.get_json(force=True, silent=True) or {}
    capability = body.get("capability")
    command = body.get("command")
    args = body.get("arguments", [])
    component = body.get("component", "main")
    if not capability or not command:
        abort(400, "capability and command required")
    s = _session()
    resp = st.send_commands(s, dev_id, [{
        "component": component,
        "capability": capability,
        "command": command,
        "arguments": args,
    }])
    return jsonify(resp)


if __name__ == "__main__":
    if not os.environ.get("SMARTTHINGS_TOKEN"):
        sys.exit("SMARTTHINGS_TOKEN env var required")
    app.run(host="127.0.0.1", port=5000, debug=True)
