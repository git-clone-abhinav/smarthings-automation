# smarthings-automation

Detect when a Samsung AC turns on, auto-correct its defaults (100% power /
24°C) to something sane (~40% power equivalent / 28°C) via the SmartThings
cloud API.

This README documents the whole journey end-to-end: research findings,
working code, the dead-ends, and the fallback that ships today.

---

## TL;DR

1. **What works**: list devices, read AC capabilities, send any documented
   command, poll for off→on transitions, drive a Flask web dashboard, sweep
   power modes while logging watts.
2. **What does NOT work**: Samsung Convertible 5-step cooling (40/60/80/100/120%)
   is **invisible to the public SmartThings REST API** on this AC firmware.
   Confirmed by: capability registry scan, device profile dump, OCF probe,
   snapshot diff across remote toggles.
3. **What ships**: API-substitute combo (`mode=cool, setpoint=28, fanMode=low,
   acOptionalMode=quiet`) wired into `smoke_test.py --watch --set`. Closes the
   actual goal (less power, comfortable) without needing the real 5-step knob.
4. **Future work**: reverse-engineer Samsung's mobile-app plugin (apk-mitm +
   HTTP Toolkit + Frida) to find the private payload Samsung sends; replay via
   the same PAT.

---

## Hardware / model

- Device: Samsung Room A/C `'Air conditioner'`
- SmartThings `deviceId`: redacted (set via `AC_DEVICE_ID` env var)
- Profile: `DA-AC-RAC-01011`
- Firmware: `02825A260401` (`TP1X_DA-AC-RAC-01011_0000`)
- OCF type: `oic.d.airconditioner`
- Plugin URI (from `presentation.json`):
  `plugin://com.samsung.android.plugin.airconditioner.rac.v3`
- IPC scheme: `wwst://com.samsung.da.plugin.rac` — Samsung's **private** bus,
  used by the mobile app for the 5-step UI

---

## Project layout

```
.
├── CLAUDE.md              # platform map: facts, gotchas, architecture notes
├── README.md              # this file
├── .env.example           # token + device-id template
├── .gitignore             # keeps secrets + snapshot dumps out of git
├── requirements.txt       # python deps: requests, flask, python-dotenv
├── pyproject.toml         # uv project metadata (alt to requirements.txt)
├── uv.lock                # uv lockfile
│
├── smoke_test.py          # CLI: list / discover / set / watch
├── explore.py             # CLI: inspect / sweep / probe execute OCF
├── app.py                 # Flask dashboard at http://127.0.0.1:5000
├── templates/             # Jinja templates for app.py
│   ├── index.html         # device list
│   └── device.html        # per-device controls + live status
│
├── snapshot_100pct.json   # captured AC state — see Investigation section
├── snapshot_40pct.json
├── snapshot_on_80.json
├── status_before.json     # smoke_test.py --discover output
├── status_after.json
└── presentation.json      # device UI plugin schema (dpInfo, dashboard, etc.)
```

---

## Setup

```bash
# 1. Python env
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# 2. Secrets
cp .env.example .env
# Edit .env:
#   SMARTTHINGS_TOKEN=<your PAT>
#   AC_DEVICE_ID=<optional; auto-detected if blank>
```

Get a PAT: <https://account.smartthings.com/tokens>. Scopes:
`l:devices`, `r:devices:*`, `x:devices:*`.

> **PAT expiry**: PATs issued on/after **2024-12-30** expire in **24 hours**.
> PATs before that may have multi-year lifetimes. For an always-on watcher
> you'll need to either regenerate daily or register an OAuth SmartApp.
> Smoke test is fine on a 24h PAT.

> **Security**: the existing `.env` was leaked in a chat transcript. Revoke +
> regenerate before any further use.

Both `smoke_test.py`, `explore.py`, and `app.py` auto-load `.env` via
`python-dotenv` — no manual `export` needed.

---

## Usage

### 1. `smoke_test.py` — CLI for the core flow

```bash
# read-only — list devices, find AC, dump capabilities
python smoke_test.py

# toggle-and-diff discovery (prompts you to change a mode in the app)
python smoke_test.py --discover
# → writes status_before.json + status_after.json, prints diff

# send commands (off by default; --set required)
python smoke_test.py --set --setpoint 28
python smoke_test.py --set --ac-mode cool --setpoint 28 --optional-mode quiet

# poll switch every 15s; log off->on transitions
python smoke_test.py --watch
# add --set to actually apply corrections on each transition
python smoke_test.py --watch --set --setpoint 28 --optional-mode quiet --ac-mode cool
```

Poll interval gated to **≥10 s** (SmartThings allows 12 reads/min/device).
Watcher tracks previous state, fires corrections only once per off→on (so it
doesn't fight manual adjustments).

### 2. `explore.py` — power-knob exploration

```bash
# dump every attribute, highlight power-relevant ones, show current watts
python explore.py --inspect

# sweep a capability through every supported value; record watts each step
python explore.py --sweep custom.airConditionerOptionalMode --dwell 120
python explore.py --sweep airConditionerFanMode --dwell 120
python explore.py --sweep airConditionerMode --dwell 90

# fire raw OCF execute(<resource>, {}) and print response
python explore.py --probe mode/vs/0
python explore.py --probe airconditioner-options/vs/0
```

Sweep restores the original value at the end. Run while AC is actually
drawing power (room temp > setpoint + deadband) — `power=0W` snapshots give
meaningless deltas.

### 3. `app.py` — Flask dashboard

```bash
python app.py
# open http://127.0.0.1:5000
```

- `/` — every device on your account.
- `/d/<deviceId>` — controls auto-generated from a capability→widget
  registry (`CONTROLS` dict in `app.py`). Disabled capabilities hidden.
  Read-only attributes (temperature, humidity) shown separately.
  Polls `/api/d/<id>/status` every 5 s.

JSON API:
```
GET  /api/devices
GET  /api/d/<id>
GET  /api/d/<id>/status
POST /api/d/<id>/cmd  body: {capability, command, arguments, component?}
```

Add a capability to the dashboard = one dict entry in `CONTROLS`.

---

## Research findings

### PAT / OAuth

- New PATs: 24h expiry (since 2024-12-30).
- Old PATs: grandfathered up to 50 years.
- Always-on watcher: register an OAuth SmartApp or accept daily regen.

### Rate limits

- **12 requests/min/device** for status + commands (combined).
- 15-second poll = 4/min — comfortable margin.
- `429` responses carry `X-RateLimit-Reset` (seconds); `smoke_test._request`
  honors it (capped at 30s sleep) and retries up to 3 times.

### Command syntax

`POST /v1/devices/{id}/commands`:
```json
{"commands":[
  {"component":"main","capability":"thermostatCoolingSetpoint",
   "command":"setCoolingSetpoint","arguments":[28]},
  {"component":"main","capability":"airConditionerMode",
   "command":"setAirConditionerMode","arguments":["cool"]},
  {"component":"main","capability":"custom.airConditionerOptionalMode",
   "command":"setAcOptionalMode","arguments":["quiet"]}
]}
```

### Capabilities ON this AC (from device profile)

Standard:
`switch`, `airConditionerMode`, `airConditionerFanMode`,
`thermostatCoolingSetpoint`, `temperatureMeasurement`,
`relativeHumidityMeasurement`, `audioVolume`, `powerConsumptionReport`,
`demandResponseLoadControl`, `fanOscillationMode`, `bypassable`,
`refresh`, `execute`, `audioNotification`, `ocf`,
`airQualitySensor`, `odorSensor`, `dustSensor`, `veryFineDustSensor`.

Custom:
`custom.airConditionerOptionalMode` (off / sleep / quiet / speed),
`custom.airConditionerTropicalNightMode`, `custom.autoCleaningMode`,
`custom.energyType`, `custom.thermostatSetpointControl`,
`custom.spiMode` (Super-Powerful-Inverter — **disabled** by Samsung on this
firmware), `custom.airConditionerOdorController`,
`custom.disabledCapabilities`, `custom.dustFilter`, plus several disabled
filter caps.

Samsung CE:
`samsungce.airConditionerAirFlowDirection`,
`samsungce.airConditionerBeep`, `samsungce.airConditionerLighting`,
`samsungce.quickControl` (marker only — `version` attr only),
`samsungce.welcomeCooling` (**disabled**),
`samsungce.powerSavingWhileAway` (**disabled**),
`samsungce.aiMotionWind` (**disabled**), and ID / version / update / etc.

### Power knobs ranked by directness

| Capability | Knob | Effect |
|---|---|---|
| `thermostatCoolingSetpoint` | setpoint °C | biggest lever |
| `airConditionerMode` | cool/dry/fan/auto | dry/fan ≪ cool |
| `airConditionerFanMode` | auto/low/medium/high/turbo | direct |
| `custom.airConditionerOptionalMode` | off/sleep/quiet/speed | quiet ≈ low draw, speed ≈ boost |
| `powerConsumptionReport` | **read-only** | ground truth watts |
| `execute` | raw OCF — no useful undocumented paths found | escape hatch |

### Convertible 5-in-1 (Pleasant 40/60/80/100/120%) — DEAD END

This was the original target. Findings:

1. **Standard registry (332 caps)** scanned via `GET /capabilities` — no
   `convertible`, `5step`, `coolingCapacity`, `powerLevel`.
2. **26 guessed `samsungce.*` / `custom.*` IDs** probed — all 403 (caps may
   not exist OR exist but aren't on your devices; Samsung conflates).
   `custom.spiMode` returned 200 — it exists, on this AC, but is **disabled**.
3. **Device profile dump** (`GET /deviceprofiles/<id>`) — listed every
   capability the firmware can ever expose. **Zero hidden surface.**
4. **OCF probes** (`execute(<path>, {})`):
   - `mode/vs/0` accepted (returned COMPLETED but no data — Samsung's execute
     pattern requires event-subscription to capture response).
   - All other guessed paths (`airconditioner-options/vs/0`,
     `energy-saving/vs/0`, `samsung.com.airconditioner.options/vs/0`, etc.) →
     `422 NOT_FOUND`.
5. **Snapshot diff** across physical-remote toggles:
   - `snapshot_100pct.json` ↔ `snapshot_40pct.json`: only switch state +
     sensor noise changed.
   - `snapshot_40pct.json` ↔ `snapshot_on_80.json`: **zero** state changes
     except power-consumption timestamps. Toggling 40↔80 on the remote
     produced **no API-visible delta**.
6. **`presentation.json`** revealed the 5-step UI is rendered by a private
   mobile-app plugin (`com.samsung.android.plugin.airconditioner.rac.v3`)
   talking over Samsung's `wwst://` IPC — **bypassing the SmartThings cloud
   REST API entirely** for that knob.

**Conclusion**: Convertible state lives inside the AC firmware below the
cloud's visibility. Samsung's mobile app reaches it through a private
plugin/IPC. The public REST API never sees it. **No PAT, no scope, no
hidden capability, no OCF path will unlock it on this firmware.**

Community confirmation (SmartThings Community thread on extended
capabilities): "commands that come from the API are not processed as
expected by the physical device" + "capability values may be empty in the
API even when populated in the app." — exactly the behavior we observed.

---

## Substitute combo (what ships)

Closest API-reachable approximation of "Pleasant 40%":

```
airConditionerMode             = cool
thermostatCoolingSetpoint      = 28
airConditionerFanMode          = low
custom.airConditionerOptionalMode = quiet
```

Wire into the watcher:
```bash
python smoke_test.py --watch --set \
  --ac-mode cool --setpoint 28 --optional-mode quiet
```

Not the real 5-step knob, but achieves the *actual* goal: cooler defaults
than 24°C/100% and less wattage. Validate empirically with
`python explore.py --sweep airConditionerFanMode --dwell 120` when the AC
is actually drawing power.

---

## Future research: reverse-engineer the mobile plugin

The Samsung mobile app DOES drive the 5-step knob — just via private
channels. Captured payload could be replayed via our PAT. Setup notes
below; everything documented for the next attempt.

### What we tried

- HTTP Toolkit + Android (Pixel-class device).
- ADB-based intercept connected. Proxy traffic visible on phone
  (`127.0.0.1:8000` in `netstat`).
- Outcome: **SmartThings app's AC detail view refuses to load with the
  proxy active**. App pins certs hard on the AC plugin specifically;
  fails closed rather than degrading.

### Recommended next attempt

Two paths in order of effort:

**Path A: `apk-mitm` (no root needed, ~20 min)**

```bash
brew install openjdk node
npm install -g apk-mitm

adb shell pm path com.samsung.android.oneconnect
# pull each base.apk / split_*.apk to a folder

# patch — rewrites network_security_config, strips common pin libs
apk-mitm SmartThings.apk

adb uninstall com.samsung.android.oneconnect
adb install SmartThings-patched.apk
```

- Open patched app, login w/ Samsung account, open AC view through proxy.
- Toggle Convertible — HTTP Toolkit View tab will show full POST body to
  `api.smartthings.com/v1/devices/<id>/commands` w/ the exact payload.
- Risk: Samsung Knox / signature verification sometimes refuses login on
  tampered builds (~50/50).

**Path B: Frida + Android emulator (~2 hr)**

If Path A login fails:
```bash
# Android Studio AVD → Pixel 7 → API 33 Google APIs image (NOT Play Store)
pip install frida-tools
# install frida-server on emulator
frida -U -l frida-multiple-unpinning.js -f com.samsung.android.oneconnect
```

Use the canonical Frida pin-bypass:
<https://codeshare.frida.re/@akabe1/frida-multiple-unpinning/>

Risk: Samsung accounts sometimes flag emulator logins.

### Verifying the channel

Before either path, sanity-check that traffic is cloud-bound (not local):
```bash
adb shell "while true; do date; ss -tn 2>/dev/null | grep -v -E '127\.0\.0\.1|::1|LISTEN'; echo ---; sleep 2; done"
```
Toggle in app. If you see only `192.168.x.x` IPs, the app drives the AC
locally over LAN — mitmproxy won't help; you'd need Wireshark on the LAN.
On this rig, the persistent connections seen were Google FCM + Facebook
MQTT (unrelated) and the link-local IP was HTTP Toolkit's VPN tunnel — so
the SmartThings traffic IS being proxied; only pinning blocks visibility.

### HTTP Toolkit CA cleanup

When done, remove the trust + proxy:
```
Phone:
  Settings → Security & privacy → More security settings → Encryption
    & credentials → User credentials → HTTP Toolkit CA → Remove
  Settings → Network & internet → Internet → ⚙ Wi-Fi → edit → Advanced
    → Proxy → None → Save
  Settings → Network & internet → VPN → HTTP Toolkit → Forget VPN
  Settings → System → Developer options → USB debugging OFF

Mac:
  killall "HTTP Toolkit"
  brew uninstall --cask http-toolkit   # if you want to remove entirely

Verify:
  adb shell settings get global http_proxy           # → :0 / null
  adb shell settings get global global_http_proxy_host   # → empty
```

---

## Alternative paths (not pursued)

- **OAuth SmartApp** — same public API surface as PAT. Doesn't unlock new
  attrs. Only fixes the 24h token expiry problem.
- **Enterprise API** — partner-tier access. Adds tenant/bulk-mgmt features,
  not device-side surface. Won't reveal 5-step.
- **Direct Connected Device cert** — only Samsung itself can register new
  OCF resources on their own devices.
- **IR blaster (Broadlink RM4 / Bond)** — mirror the physical remote. Most
  reliable if you really need 5-step. ~$30 hardware. Has its own
  SmartThings/HA integrations.
- **Local OCF / BLE** — Samsung devices speak OCF locally. Could pair as
  controller; large protocol implementation.

---

## Rate-limit + safety guarantees in code

- All writes gated behind `--set` (CLI) or POST `/api/d/<id>/cmd`
  (dashboard).
- Watcher fires corrections only on `off → on` transitions; tracks previous
  state across polls, won't re-fire while on.
- Poll interval gated `≥ 10s` (rate-limit safety).
- 429 retries respect `X-RateLimit-Reset` header (capped at 30s).
- Discovery dumps + snapshots gitignored (`.env`, `status_*.json`,
  `snapshot_*.json`).
- No commands sent when only `--watch` (without `--set`).

---

## Useful one-liners

```bash
# full status to file
.venv/bin/python -c "import json,os; from dotenv import load_dotenv; load_dotenv()
import smoke_test as st
s = st.session(os.environ['SMARTTHINGS_TOKEN'])
print(json.dumps(st.get_status(s, os.environ['AC_DEVICE_ID']), indent=2))" > status.json

# enumerate every capability schema your AC declares
.venv/bin/python -c "import os; from dotenv import load_dotenv; load_dotenv()
import smoke_test as st
s = st.session(os.environ['SMARTTHINGS_TOKEN'])
d = st.get_device(s, os.environ['AC_DEVICE_ID'])
for comp in d['components']:
    for cap in comp['capabilities']: print(comp['id'], cap['id'])"

# diff two snapshots
.venv/bin/python -c "import json,sys; import smoke_test as st
a, b = json.load(open(sys.argv[1])), json.load(open(sys.argv[2]))
for k,bv,av in st.diff_status(a,b): print(k); print('  -', bv); print('  +', av)" \
  snapshot_40pct.json snapshot_on_80.json
```

---

## References

- SmartThings Developer Docs: <https://developer.smartthings.com/docs/>
- Capabilities Reference:
  <https://developer.smartthings.com/docs/devices/capabilities/capabilities-reference>
- Custom Capabilities:
  <https://developer.smartthings.com/docs/devices/capabilities/custom-capabilities>
- Architecture overview:
  <https://developer.smartthings.com/docs/getting-started/architecture-of-smartthings/>
- Community note on API discrepancy:
  <https://community.smartthings.com/t/extended-capabilites-list/292122>
- PAT change announcement (24h expiry, Dec 2024):
  <https://community.smartthings.com/t/old-personal-access-token-stopped-working-after-the-expiration-change/293450>
- `airConditionerMode` API thread:
  <https://community.smartthings.com/t/airconditionermode-api-command/244378>
- HTTP Toolkit Android intercept docs:
  <https://httptoolkit.com/docs/guides/android/>
- apk-mitm: <https://github.com/shroudedcode/apk-mitm>
- Frida multi-unpinning:
  <https://codeshare.frida.re/@akabe1/frida-multiple-unpinning/>
