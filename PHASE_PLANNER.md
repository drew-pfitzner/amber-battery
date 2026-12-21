# Per-phase planner (plan 3)

_Drafted 2026-12-17. Supersedes the pooled planner in `PLANNER.md` and REBALANCE._

## Why

**Assume no net metering.** Each phase is billed on its own: a kWh bought on
phase 1 is never cancelled by a kWh sold on phase 2. So each plant + its phase is
its own system: own pack, own load, own solar.

The pooled planner treats both as one 49 kWh pack. Two costs come from that:

- **Stranded energy.** Plant 1 hits its 10% floor overnight while plant 2 still
  holds energy the plan counted on (16→17 Dec: ~2.2 kWh bought at ~27c).
- **Rebalancing.** Moving energy between packs is a phase-1 buy at ~27c plus a
  phase-2 sale at ~10c. It cost $0.30–2.20/day while on (10–14 Dec) and is ~$0.10/day off.

## The two phases are different (14-day averages)

| | Plant 1 (.82) | Plant 2 (.79) |
|---|---|---|
| Daily load | 39 kWh | 32 kWh |
| Share of overnight load | ~65% | ~35% |
| Solar | 59 kWh, **comes on late, hangs on late** (89% of site PV at 19:00) | 59 kWh, **comes on early, drops off early** (93% at 06:00) |
| Notable | evening 19:00–23:00 load ~2× plant 2 | ~5.6 kW load at 11:00 |

So plant 1 needs more stored energy for the night, and it starts refilling later in
the morning. Plant 2 can sell harder in the evening and refills first.

## Design

Run the existing `planner.solve()` **once per plant**, with shared prices and
everything else per plant. The solver itself barely changes.

| Input | Per plant |
|---|---|
| Pack | 24.5 kWh, its own SOC, its own backup reserve |
| Load | its own learned half-hour profile (`consumed_power` of that plant) |
| Solar | Solcast site total × that plant's **learned share for each half-hour** (from 14 days of its `pv_power`). This captures the east/west timing without needing two Solcast sites |
| Limits | export ceiling, grid charge rate and charge/discharge rate split per plant (~7 kW export each) |
| Evening floor | its own learned evening load |

**Adaptive over time.** Both profiles learn continuously, never set by hand:

- Load and PV share are rolling, **recency-weighted** per-half-hour averages
  (recent days count more), updated at each day's rollover, so they track the
  seasons (sunrise/sunset drift, summer AC vs winter heating) and habit changes.
- PV share is learned only from half-hours with real sun, and ignores curtailed
  or export-limited periods (SOLAR_CURTAIL / zero export limit), so throttled
  output doesn't teach it a wrong share.
- Missing days (outages, restarts) are skipped, not zeroed.
- Visible: per-plant learned load and PV-share attributes, so drift can be checked.

Each plant then acts on **its own** plan: plant 2 can be EXPORT while plant 1 is
SELF. Gates (`sell_min`, `buy_max`) are per plant.

## Steps

1. **Learning.** Per-plant half-hour load profiles and per-plant PV-share profiles,
   with backfill from the recorder. Offline tests. No behaviour change.
2. **Planner.** Build slots per plant, run two solves (+ two cautious solves). Offline
   tests on real Dec forecasts: neither pack should plan an overnight import that
   the other pack's energy was supposed to cover. Shadow sensors per plant.
3. **Dispatch.** PLAN_EXPORT / PLAN_CHARGE write per plant (mode + limits). Retire
   REBALANCE and the SOC-equalising export split (`4235f85`). Fix the daily
   cost/energy sensors to sum **per-phase** import and export, not the net (the
   net flatters the bill by up to ~$2/day on cross-phase days).
4. **Deploy in shadow → turn on.** One shadow day comparing the two plans with what
   happened, then switch per-plant dispatch on. MORNING_EXPORT and GRID_CHARGE can
   go once trusted.

## Open

- The stated basis is "no net metering". If Amber's metering ever turns out to
  net the phases, this design still works (it's just conservative).
- ~~Solcast: one site or two?~~ **One** (`hill_end`, checked 2026-12-17), so the
  learned PV share is what splits it.

## Build status (branch `feature/phase-planner`)

- [x] **1. Learning** — `profiles.py` (pure) + `PlantLearner` in `learning.py`
  (Store `sentinel_plants_<entry_id>`). 21 days kept, weight 0.85^age. A day seen
  < 75% is skipped; a half-hour seen < 10 min is a gap (filled from neighbours).
  Share is learned only with ≥ 0.25 kWh of site PV in the half-hour and not
  when a full pack (≥ 97%) had its export capped (limit below 12 kW, or at the
  ~7 kW ceiling). `sentinel.backfill_learning` rebuilds it from the recorder.
  Sensor `Plant Profile Days` (attributes: `load_1`, `load_2`, `pv_share_1`).
  Tests `tests/test_profiles.py`; on 10 days of real data: 41.4 / 32.0 kWh/day,
  plant 1's share 0.29 at 08:00, 0.49 at noon, 0.78 at 18:00.
- [x] **2. Planner** — `planner.plan_plants`: per plant its own 24.5 kWh pack,
  SOC, backup/reserve, evening floor, load profile, PV = Solcast × learned share,
  half the site charge/export allowance (≤ 12 kW each), 1 % SOC steps. Predicted +
  cautious solve per plant, always run (shadow). Sensors `Plant 1 Plan`,
  `Plant 2 Plan` (state = this cycle's per-plant decision; attrs detail + `slots`)
  and `Per-phase Plan Expected Gain`. Replay `tests/test_phase_replay.py` (real
  15–17 Dec, gitignored fixture): per-plant never plans an overnight import the
  other pack was to cover; on the 16th plant 1 imported 4.7 kWh for real, the
  per-plant plan < 1 kWh. Per-plant ≥ pooled on money both nights ($20.23 vs
  $18.94, $19.24 vs $18.76).
- [x] **3. Dispatch** — switch `Per-phase planning` (option `phase_planning`,
  default off). On: PLAN_CHARGE / PLAN_EXPORT run while either plant's own
  decision says so, and `_async_apply_plant_plans` writes each plant its own
  mode + limits (limits before a command mode); a plant with nothing to do
  self-consumes (export 0 if Solar Curtail would be on). Each plant's sell_min /
  buy_max / floor gate its own decision. `Enable Planner Charging` / `Export`
  still gate each side. Off: the pooled path, now with an even export split.
  REBALANCE (mode, switch, numbers, binary sensor) and 4235f85's split are gone;
  the old rebalance options stay in the config flow, unused. Daily grid
  import/export = per-phase sums. Tests `tests/test_phase_dispatch.py`
  (stubbed HA, synthetic data).
- [x] **4. Shadow deploy** — 2026-12-17 21:19. Live files were identical to
  4235f85; backed up, copied, `__pycache__` cleared, HA restarted, backfill
  9 days. First learned plans at 21:25, SOC 36.6 / 32.4: plant 1 (≈ 1 kW
  overnight load) reaches its 10–11 % backup by ~02:00 and imports to morning;
  plant 2 coasts to 13 % with no import. Neither plan buys (overnight import
  ~21c is above both buy_max). Switch left OFF.

## Review 19 Dec (first night live)

Per-phase planning + cautious export gate went live 2026-12-18 15:18. Baseline to
beat, night 17→18 Dec (pooled planner):

| | S1 (.82) | S2 (.79) |
|---|---|---|
| Evening export 19:30–21:00 @ ~17c | ~5 kWh | ~3 kWh |
| Hit 10% floor | ~02:00 | ~02:00 |
| Overnight/morning import @ 22–31c | 7.0 kWh (to ~09:30) | 4.4 kWh (to ~07:00) |

Expected tonight (15:08 plans): S1 no evening export; S2 only the 21:30 slot.
Check: per-phase import 22:00–09:30, evening export per plant, any FAILSAFE or
mode chatter, and overnight load vs profile (S1 8.9 / S2 4.9 kWh 22–07; recent
nights swing −50…+118% per plant). Next idea: Solcast reads ~8% high.
Data: 5-min recorder statistics (`ha_get_history` source=statistics, period
5minute); plan `slots` are not recorded, so read the live plan sensors.
