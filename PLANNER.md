# Sentinel — Forecast Planner (plan 2)

_Built and deployed in shadow 2026-12-14. Code: `custom_components/sentinel/planner.py`
(pure Python, no HA imports), wired in `coordinator.py` (`_async_update_plan`,
`_evaluate_plan`). Tests: `python3 tests/test_planner.py`._

## The goal

Make the most money each day: **money earned exporting − money paid importing**,
across the battery level, the house's use until the next refill, and the import and
export prices. A fixed "sell above 30c" rule can't do that. At 17:30 a 30c feed-in is a
bad sale when import is 60c; on a morning with 10c overnight import it's a good one.
**It's the gap between prices that matters.**

## The rule it follows

Each kWh in the pack goes to its best use: **sell it** at the best feed-in still ahead,
or **keep it** to avoid buying at a dear import price later. Round-trip loss (~10%)
and a wear cost (3c per kWh taken out) are charged on every move.

- **Sell now** if the feed-in beats the cost of putting that kWh back before it's needed.
- **Buy now** if import ÷ 0.95, plus wear, is less than what that kWh earns later.

## How it works

Every **5 minutes**, whether or not its modes are on:

1. **Inputs**
   - Amber import and feed-in forecasts (`get_forecasts`, both channels). Forecast
     intervals use Amber's `advanced_price_predicted`; the cautious plan uses
     `advanced_price_low` for feed-in.
   - Solcast `detailedForecast` for today and tomorrow, per half-hour.
   - The learned **half-hour load profile**: `LoadLearner.slot_profile`, 14-day
     average, filled from recorder history by `sentinel.backfill_learning`.
   - SOC and the plant limits.
   - The current half-hour uses the **live** PV, load and prices. A spike that has
     actually arrived gets sold into now, even if the forecast missed it.
2. **Search**: a step-by-step search over (half-hour, stored kWh in 0.5% steps).
   Each half-hour picks the next level. The cost is import − export, with feed-in
   never counted below $0, because SOLAR_CURTAIL blocks negative exports.
   - Limits:
     - the ESS backup reserve is the floor for ordinary use;
     - exports stop at the min reserve, or the evening floor;
     - grid charging stops at Max SOC (solar may fill to 100%);
     - grid import while charging ≤ the grid charge rate;
     - export ≤ the export ceiling (14 kW).
   - Energy left at the end is valued at the last 2 hours' import price. That way
     the plan doesn't empty the pack just because the forecast window ends.
   - Plain self-consumption is the default. Any other action must beat it by 1c, so
     the plan never changes mode for pennies.
3. **Two plans**:
   - **Predicted**, with feed-in at the predicted price. Used for **exports**.
   - **Cautious**, with feed-in at the low band. Used for **grid buying**, so it never
     buys for a spike that might not come.
4. **Labels**: each half-hour is compared with plain self-consumption from the same
   start. Higher → CHARGE, lower → EXPORT, same → SELF. Each half-hour also carries:
   - `sell_min`: live feed-in must reach this to export. It's the value of one more
     stored kWh, plus wear, divided by 0.95.
   - `buy_max`: live import must be at or under this to charge.

## What runs the batteries

| Mode | Priority | When | Writes |
|---|---|---|---|
| PLAN_CHARGE | 3 (replaces GRID_CHARGE while on) | Cautious plan says CHARGE now · live import ≤ `buy_max` · SOC < Max SOC · on grid | Command Charging (PV First), import limit = planned import + 0.5 kW (split toward the lower pack) |
| PLAN_EXPORT | 3½ (above MORNING_EXPORT) | Predicted plan says EXPORT now · live feed-in ≥ `sell_min` · on grid · if draining, SOC above the floor and the slot target | Command Discharging (PV First), export limit = planned export kW (split toward the higher pack) |

FAILSAFE, SPIKE_MISSION and OUTAGE_PREP still outrank both. Setpoints are rounded to
0.5 kW so a re-plan doesn't cost a Modbus write. Leaving either mode restores 12/12.
A planner fault is caught: the plan goes `error` and the rest of the stack carries on.

There's no "never export below X" setting. Mornings still export spare energy when
that pays (your choice, 2026-12-14).

## Entities

- **Switches:** `Enable Planner Charging`, `Enable Planner Export` (both **off** =
  shadow), and `Planner Evening Floor` (**on**).
- **Numbers:** `Planner Wear Cost` ($0.03/kWh), `Planner Export Ceiling` (14 kW).
- **Sensors:**
  - `Plan Action`: what it would do right now. Its attributes carry the whole plan as
    `slots` and the current decision detail.
  - `Plan Expected Gain`: $ over the forecast horizon vs plain self-consumption.
- **Binary sensors:** `Plan Charge Active`, `Plan Export Active`.
- **Dashboard:** dashed **Planned battery** line on both price charts (home-view
  Power section and `/home-view/prices`). Backup of the view before the change:
  `../power/home-view-before-planner-2026-12-14.json`.

## Evening floor (on to start)

From 12:00 to 22:00, exports never take the pack below the min reserve plus the
**learned load still ahead in 16:00–22:00**. That's about 17.7 kWh now, so ~61% at 16:00.
On 2026-12-14's forecast the floor cost **$0.83** of the day's ~$8.40 gain. Turn it off
after the shadow week if the plan has kept the evening covered by itself.

## Rollout

1. **Shadow week (from 2026-12-14).** Leave both switches off. Each day, compare:
   - `Plan Action` / the planned battery line vs what actually happened;
   - `Plan Expected Gain` (the morning value);
   - the real day: `sensor.sentinel_energy_manager_daily_grid_import_cost` −
     `…daily_grid_export_compensation`.

   Look for: spikes it planned that never came (it should not have bought for them),
   live prices clearing `sell_min`, and evenings where the planned line keeps cover.
2. **Exports on.** Turn on `Enable Planner Export`. GRID_CHARGE keeps charging.
3. **Charging on.** Turn on `Enable Planner Charging`. It replaces GRID_CHARGE. Then
   MORNING_EXPORT and GRID_CHARGE can be retired.
4. **Evening floor off** once trusted.

## Known limits

- Amber's forecast runs ~20–36 h ahead. Energy left past that point is valued at the
  late-night import price, which is a guess.
- Each half-hour's CHARGE/EXPORT is carried out over the whole half-hour at the planned
  rate, and corrected at the next 5-minute re-plan. "Hold" (import while keeping SOC)
  shows up as CHARGE at about the house's load.
- Both packs are treated as one 49 kWh pack. The rate split nudges them together.
- Search time: 0.4 s per plan on a Mac, two plans per re-plan, run in an executor.
