# Sentinel / Sigen — Known Issues & Investigation Log
_Last updated: 2026-12-16_
## TL;DR
Plant 1 (`192.168.1.82`) used to repeatedly drop off Home Assistant. Over one long
session we ruled out the network as the primary cause, fixed a self-inflicted
Sentinel write-storm, and reduced HA's polling. The remaining root cause was
`.82`'s WiFi comms module running at its connection limit — **now RESOLVED by a
Sigen battery firmware update** (owner-confirmed 2026-07-27): `.82` tolerates HA +
app + a HA restart without dropping, so the Ethernet workaround is no longer
required. See #3.

**If BOTH plants drop together and are IP-unreachable (not just Modbus): suspect
the shed circuit breaker — it powers the batteries and their WiFi AP (see #4).**

**If GRID_CHARGE only ever charges in one late block before the peak: check the
error log for `Failed to fetch Amber forecasts` — a renamed service argument
silently disabled all price-aware charging (see #5).**
---
## System topology & naming (the confusing part — read this first)
Two independent Sigenergy ESS plants, each with its own gateway/dongle on
**2.4 GHz WiFi** via UniFi FlexHD **"Fitz Farming Workshop AP"**. Router/DHCP is
**Google/Nest WiFi** (UniFi = APs/switches only; shows as "third-party gateway").
Both dongles on **static IP reservations**. Names are crossed between systems —
**always refer by IP**:
| IP | HA entities | HA config entry | UniFi client | Status |
|----|-------------|-----------------|--------------|--------|
| **192.168.1.79** | `sigen_plant_2_*` ("Sigen Plant 2") | "Sigen 2" `01KNP5RXRQ5GWEMM3PCQM22KAQ` | "Sigen 2" | **healthy** |
| **192.168.1.82** | `sigen_plant_*` / `sigen_inverter_*` (base) | "Sigen 1" `01KNP56N2KCYK6FDSESQD5NQDT` | "Sigen 1" | **problem child** |
- Sentinel integration config entry: `01KPX299CTBCVAZJCPQJ0HKNKS` (domain `sentinel`).
- Sigen Modbus: TCP port 502, unit/slave id 247.
---
## Root causes found (in order of discovery)
### 1. Two Sigen systems must not see each other on the LAN — FIXED
Sigenergy does not support two systems on the same network; they conflict when
they can discover each other. Symptom: `.82` half-joins WiFi then can't
communicate; flaps every ~15–20 min.
**Fix:** On the **"Fitz Farming IOT"** SSID, enable **both**:
- ✅ Client Device Isolation
- ✅ Multicast and Broadcast Blocker
Client isolation **alone is not enough** — it passes broadcast/mDNS, so the two
still discover each other. The broadcast blocker is what actually stopped it.
**Do NOT disable either** (turning isolation off made `.82` fully drop, app included).
### 2. Sentinel FAILSAFE write-storm — FIXED (took two passes)
When a plant's critical entities go unavailable, Sentinel enters FAILSAFE and
`_async_apply_failsafe()` re-writes limits/modes to **both** plants **every
cycle**. Against an offline `.82` those writes hammer its single-connection
Modbus interface and keep it wedged → self-sustaining feedback loop.
**Fix v1** (`coordinator.py`): added `WRITE_TOLERANCE` + guards in
`_call_service_set_mode` / `_call_service_set_limit` to skip a write when the
target entity is unavailable or already at the requested value.
**Fix v2** (the gotcha): the Sigen **number** entities (`grid_export/import_limitation`,
`ess_backup_state_of_charge`) keep reporting a **stale `0.0`** when their plant is
offline — they do **not** go `unavailable` like the sensors/select do. So limit
writes still leaked through. Added `_plant_is_reachable_for(entity_id)` which
gates every write on the plant's **SOC sensor** (which reliably goes unavailable),
keyed by whether the target is in the plant-2 config set.
Result: confirmed `.82` can drop and Sentinel issues **zero** writes to it.
### 3. `.82`'s WiFi comms module was marginal — **RESOLVED (Sigen firmware update, 2026-07-27)**
A Sigen battery firmware update fixed the connection-headroom problem: `.82` now
tolerates HA polling **plus** the mySigen app **plus** an HA restart without
dropping Modbus. Full HA restarts (needed to deploy Sentinel `.py` changes) are
therefore safe again, and the Ethernet migration is no longer needed. History
below kept for reference.

**Update 2026-12-16 — the dongles now self-recover.** When the Workshop FlexHD's
radios were restarted (channel change), both Sigens dropped off WiFi and were back
on `:502` within ~30 s, with no power-cycle; HA readings resumed on their own. Drew
confirms this is normal now. So after any network blip, **wait a minute before
power-cycling**. The "does not self-recover" line below is pre-firmware history.
UniFi AP firmware auto-update (3 am) is deliberately left on.

Before the fix, even with the network conflict fixed and the write-storm gone:
- `.82` holds WiFi association fine (30+ min), but its **Modbus/comms tips over
  whenever anything beyond a single throttled HA poll connects to it.**
- **Opening the mySigen app reproducibly drops `.82`** (confirmed by timing: dropped
the instant the app was opened; WiFi stayed associated, only Modbus died). The
app is a second client the module can’t spare.
- Restarting HA also drops the .82 battery

- Once wedged it **did not self-recover** — needed a **power-cycle**. (No longer true since the firmware fix — see the 2026-12-16 update above.)
- It was only ever rock-stable (36 min) with **zero** HA traffic (config entry disabled).
`.79` (identical hardware) handles the same polling + app + cloud fine, so `.82`'s
module specifically has ~one connection of headroom.
### 4. Shed circuit breaker trip kills BOTH batteries at once — CONFIRMED 2026-07-27
The batteries **and the WiFi AP they connect to** ("Fitz Farming Workshop AP",
"Fitz Farming IOT" SSID) are all fed from the **shed circuit**. If that shed
**circuit breaker trips**, both batteries lose power AND their AP goes down, so
**both plants vanish from HA simultaneously** — and because the AP is gone too,
they are **fully IP-unreachable**, not just Modbus-down.
**This is a distinct signature from #3.** Tell them apart first:
| Symptom | Cause | Action |
|---|---|---|
| **Both** plants down at once **AND** IP unreachable (`ping` fails, ARP `(incomplete)`, not listed as UniFi clients) | **Shed breaker tripped** (this issue) — power to batteries + AP cut | **Check/reset the shed circuit breaker.** |
| One (or both) down but the dongle **pings fine**, only `:502` is closed | `.82` comms module wedged / mySigen app / firmware (#3) | Wait ~1 min — they rejoin on their own now. Only if `:502` stays closed, power-cycle the affected gateway(s) |
Sentinel is not involved either way — during any outage it holds its safe
FAILSAFE path and issues no writes to the unreachable plant(s).
### 5. `amberelectric.get_forecasts` renamed its argument — FIXED 2026-08-09
**Symptom:** the pack met the morning peak short (86.5% vs a 90% target on
2026-08-09), having done all its charging in one last-minute block from 02:45,
while `sensor.…active_mode` chattered GRID_CHARGE↔SELF_CONSUMPTION **~40 times**
between 02:45 and 06:00.

**Root cause:** the service field is now **`config_entry_id`** and takes the
config **entry_id**, not the site title. Sentinel still passed
`{"config_entry": "Hill End"}`, so every call failed schema validation:
```
custom_components.sentinel.coordinator
Failed to fetch Amber forecasts: extra keys not allowed @ data['config_entry']
  count: 1231   first: 2026-08-08 20:18
```
With `forecasts=None` the whole price-aware half of GRID_CHARGE is dead:
- `_detect_peak_onset` falls back to the fixed 06:00 / 16:00 hours;
- `_select_cheapest_charge_window` is skipped entirely (`if not forecasts: return False`),
  so the **only** path that can ever charge is the last-minute forced one.

That also explains the chatter: the forced test (`hours_remaining < required × factor`)
was re-evaluated every 30 s, and as SOC climbed `required` shrank, so the
inequality flickered false → true → false for three hours.

**Fixes (coordinator.py):** call with `config_entry_id=entry.entry_id`, falling
back to the legacy key for older HA; throttle the failure warning; and **latch**
the forced charge to its deadline so it can't chatter. Verified against the live
service — the new signature returns 50 intervals.

**Watch for this:** a silent `_LOGGER.warning` in a 30 s loop is easy to miss.
If GRID_CHARGE only ever charges in one late block, check the error log for
`Failed to fetch Amber forecasts` first.

---
## Changes made this session
- **coordinator.py** (Sentinel): write guards + `_plant_is_reachable_for` (see #2).
- **Sigen scan_interval for `.82` lowered 5s → 30s** (`.79` left at 5s). The `sigen`
  integration has `DEFAULT_SCAN_INTERVAL = 5`, no UI option, no reconfigure support —
  changed by editing `/config/.storage/core.config_entries`
  (`data.plant_connection.scan_interval`) + restart. Reads are the steady load;
  Sentinel control **writes are separate Modbus transactions on top**, but now rare
  (only fire on a genuine setpoint change, never to an offline plant).
- **Deleted 3 legacy `battery_rebalancing_*` automations** (superseded by Sentinel's
  REBALANCE mode; were a second controller fighting over the same Sigen limits).
  ⚠️ Their **5 `input_*` helpers are YAML-defined orphans** (now `unavailable`) —
  still need removal from the YAML config; the API can't delete YAML helpers.

---
## Still OPEN — pick up here next time
1. ~~`.82` drops whenever a 2nd client touches it~~ — **RESOLVED** by the Sigen
   firmware update (see #3). Ethernet migration no longer needed.

2. **Sentinel FAILSAFE halts BOTH plants when either is unavailable.** So one `.82`
   blip freezes `.79`'s arbitrage too (max self-consumption, no grid charge / morning
   floor). **Proposed: per-plant failsafe** — isolate the dead plant, keep managing
   the live one. NOT yet built. High value regardless of Ethernet; makes overnight
   runs productive even when `.82` drops.

3. **Remove the 5 orphaned `input_*` rebalancing helpers** from YAML config.
---
## How to check status quickly
- **BOTH plants down at the same time? Check reachability BEFORE blaming Modbus/Sentinel.**
  `ping 192.168.1.82` and `ping 192.168.1.79` (and check UniFi clients on the router, `.1`):
  - **Both IP-unreachable** (no ping / ARP `(incomplete)` / absent from UniFi clients)
    → **shed circuit breaker tripped** — it powers the batteries *and* their AP. Reset it (#4).
  - **Ping OK but `:502` closed** → give it a minute (they self-recover now); only if it
    stays closed, power-cycle the gateway (#3).
- `sensor.sigen_plant_grid_connection_status` / `sensor.sigen_plant_battery_state_of_charge`
  — `.82` health (unknown/unavailable = down).
- `binary_sensor.failsafe_active` — ON means a plant is unavailable and BOTH are frozen.
- Error log filter `192.168.1.82`: `Failed to write …` = write-storm (should be gone);
  `Modbus error reading …` / `Failed to connect` = `.82` unreachable for reads.
- UniFi WiFi association: controller `https://192.168.1.1` (Dream Router 7 since 2026-12-15), Integration API with
  `X-API-KEY` (key in `UNIFY.md`), site `88f7af54-98f8-306a-a1c7-c9349722b1f6`,
  endpoint `/proxy/network/integrations/v1/sites/<site>/clients`. A changing
  `connectedAt` = WiFi re-association (flapping); steady = WiFi is fine (problem is
  higher up, at Modbus/comms).

## Deploy notes (no auto-sync!)
Repo is **source only**. Live HA `custom_components` reached via Samba:
Finder ⌘K `smb://homeassistant.local` → mount `config` share →
`/Volumes/config/custom_components/sentinel/`. Copy the changed file, clear
`__pycache__/*.pyc`, then restart HA (integration `.py` changes need a full restart;
automations/helpers are editable live via the HA API).