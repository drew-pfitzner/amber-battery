"""Constants for Sentinel Energy Manager."""

from datetime import timedelta

DOMAIN = "sentinel"
SCAN_INTERVAL_SECONDS = 30

# Consecutive polls a critical entity must read unavailable before FAILSAFE trips.
# Rides out a single missed poll (transient sensor dropout) without dropping the
# whole stack to Maximum Self Consumption. HA-switch-off still trips immediately.
FAILSAFE_DEBOUNCE_POLLS = 2

# Mode constants
MODE_FAILSAFE = "FAILSAFE"
MODE_SPIKE_MISSION = "SPIKE_MISSION"
MODE_OUTAGE_PREP = "OUTAGE_PREP"
MODE_GRID_CHARGE = "GRID_CHARGE"
MODE_MORNING_EXPORT = "MORNING_EXPORT"
MODE_PLAN_CHARGE = "PLAN_CHARGE"
MODE_PLAN_EXPORT = "PLAN_EXPORT"
MODE_SOLAR_CURTAIL = "SOLAR_CURTAIL"
MODE_SELF_CONSUMPTION = "SELF_CONSUMPTION"

# Config entry keys (for Sigen entity IDs)
# Plant 1
CONF_SOC_1 = "soc_1"
CONF_MODE_1 = "mode_1"
CONF_HA_SWITCH_1 = "ha_switch_1"
CONF_EXPORT_LIMIT_1 = "export_limit_1"
CONF_IMPORT_LIMIT_1 = "import_limit_1"
CONF_BACKUP_SOC_1 = "backup_soc_1"
CONF_EXPORT_POWER_1 = "export_power_1"
CONF_IMPORT_POWER_1 = "import_power_1"

# Plant 2
CONF_SOC_2 = "soc_2"
CONF_MODE_2 = "mode_2"
CONF_HA_SWITCH_2 = "ha_switch_2"
CONF_EXPORT_LIMIT_2 = "export_limit_2"
CONF_IMPORT_LIMIT_2 = "import_limit_2"
CONF_BACKUP_SOC_2 = "backup_soc_2"
CONF_EXPORT_POWER_2 = "export_power_2"
CONF_IMPORT_POWER_2 = "import_power_2"

# Battery capacity
CONF_CAPACITY_KWH = "battery_capacity_kwh"

# Amber integration (Phase 3)
CONF_AMBER_GENERAL_PRICE = "amber_general_price"
CONF_AMBER_GENERAL_FORECAST = "amber_general_forecast"
CONF_AMBER_PRICE_SPIKE = "amber_price_spike"

# Solcast integration (Phase 2)
CONF_SOLCAST_TODAY = "solcast_pv_solar_forecast_today"
CONF_SOLCAST_TOMORROW = "solcast_pv_solar_forecast_tomorrow"

# Amber forecast action (Phase 3+)
CONF_AMBER_SITE_NAME = "amber_site_name"

# Options keys — rebalancing
OPT_REBALANCE_START_THRESHOLD = "rebalance_start_threshold"
OPT_REBALANCE_STOP_THRESHOLD = "rebalance_stop_threshold"
OPT_REBALANCE_TRANSFER_RATE = "rebalance_transfer_rate"

# Options keys — solar curtail
OPT_SOLAR_CURTAIL_PRICE_THRESHOLD = "solar_curtail_price_threshold"

# Options keys — grid charge
OPT_GRID_CHARGE_RATE_KW = "grid_charge_rate_kw"
# SOC band below target before a stopped GRID_CHARGE restarts (hysteresis). A
# wider band stops the mode re-triggering every cycle as load nibbles the pack.
OPT_GRID_CHARGE_HYSTERESIS_SOC = "grid_charge_hysteresis_soc"

# Options keys — grid charge SOC clamps (Stage 3). With learned targets these
# two are the only SOC knobs left: the floor the battery is never charged below,
# and the ceiling it is never charged above (protects solar headroom + longevity).
OPT_GRID_CHARGE_MIN_RESERVE_SOC = "grid_charge_min_reserve_soc"
OPT_GRID_CHARGE_MAX_SOC = "grid_charge_max_soc"

# Options keys — morning export
OPT_MORNING_EXPORT_MIN_PRICE = "morning_export_min_price"
OPT_MORNING_EXPORT_RATE_KW = "morning_export_rate_kw"
OPT_MORNING_EXPORT_TAKEOVER_HOUR = "morning_export_takeover_hour"

# Options keys — forecast planner
OPT_PLANNER_WEAR_COST = "planner_wear_cost"
OPT_PLANNER_EXPORT_KW = "planner_export_kw"
OPT_PLANNER_EVENING_FLOOR = "planner_evening_floor"
# Per-phase planning: each plant charges / exports on its own plan (no net
# metering — each plant + phase is its own system). Off = pooled plan.
OPT_PHASE_PLANNING = "phase_planning"

# Options keys — outage prep
OPT_OUTAGE_DATE = "outage_date"               # ISO date string (YYYY-MM-DD) or ""
OPT_OUTAGE_TARGET_SOC = "outage_target_soc"

# Default values
DEFAULT_BATTERY_CAPACITY_KWH = 24.5
DEFAULT_REBALANCE_START_THRESHOLD = 10.0  # % — wider start band curbs all-day rebalance churn
DEFAULT_REBALANCE_STOP_THRESHOLD = 3.0   # %
DEFAULT_REBALANCE_TRANSFER_RATE = 3.0    # kW
DEFAULT_SOLAR_CURTAIL_PRICE_THRESHOLD = 0.01  # $/kWh — curtail export below this feed-in price
DEFAULT_GRID_CHARGE_RATE_KW = 7.0           # kW total across both plants
DEFAULT_GRID_CHARGE_HYSTERESIS_SOC = 3.0    # % — restart band below target once stopped
DEFAULT_OUTAGE_TARGET_SOC = 90.0            # %

# Morning export — sell the pack down while the morning feed-in price is high,
# but only as far as the *floor* that still covers the house until solar takes
# over, and only as far as the coming day's solar can put back before the
# evening peak. See MORNING_EXPORT in CONTROL_LOGIC.md.
DEFAULT_MORNING_EXPORT_MIN_PRICE = 0.15     # $/kWh feed-in — below this, don't sell
DEFAULT_MORNING_EXPORT_RATE_KW = 10.0       # kW total export across both plants
DEFAULT_MORNING_EXPORT_TAKEOVER_HOUR = 9.0  # local hour solar is assumed to carry the house

# Grid charge SOC clamps (Stage 3)
DEFAULT_GRID_CHARGE_MIN_RESERVE_SOC = 20.0  # % — never charge target below this
DEFAULT_GRID_CHARGE_MAX_SOC = 90.0          # % — never charge target above this

# Seed loads (kWh) used until the learner has at least one full day of history.
# Chosen to reproduce the previous fixed-target behaviour (~85% evening, ~40%
# overnight floor on a 49 kWh pack) before learning takes over.
DEFAULT_SEED_MORNING_KWH = 20.0
DEFAULT_SEED_EVENING_KWH = 40.0
DEFAULT_SEED_DAYTIME_KWH = 45.0

# Outage prep overnight charge window (local time, day BEFORE outage → outage day morning)
OUTAGE_PREP_START_HOUR = 22                 # 10 PM on day before
OUTAGE_PREP_END_HOUR = 6                    # 6 AM on outage day
DEFAULT_MAX_GRID_LIMIT = 12.0            # kW — full inverter capacity; Sigen throttles to its own internal limit
DEFAULT_MAX_CHARGE_SOC = 95.0            # %
DEFAULT_BACKUP_BUFFER = 5.0              # % margin above backup SOC

# GRID_CHARGE phase boundaries (local hour). The overnight charge window opens
# at 22:00 (after the evening peak); the daytime window opens at 09:00 (after the
# morning peak). Each window CLOSES at the next detected price-peak onset — see
# peak-onset detection below — so the deadline tracks the seasonal shift of the
# tariff peak instead of a fixed clock hour.
GRID_CHARGE_OVERNIGHT_START_HOUR = 22       # 10 PM — overnight charge window opens
GRID_CHARGE_DAYTIME_START_HOUR = 9          # 9 AM — daytime top-up window opens
# Fallback peak hours, used when the Amber forecast is unavailable or shows no
# clear peak. These reproduce the previous fixed-hour behaviour.
GRID_CHARGE_MORNING_DEADLINE_HOUR = 6       # 6 AM — fallback morning-peak onset
FALLBACK_EVENING_PEAK_HOUR = 16             # 4 PM — fallback evening-peak onset

# Peak-onset detection. The GRID_CHARGE deadline is the start of the next
# price-peak period, detected from the Amber forecast so it follows the tariff's
# seasonal shift. An interval counts as "peak" when its price is at least
# PEAK_DETECT_FACTOR × a low-percentile baseline of the forecast horizon, or Amber
# flags it high/spike. Onset must be sustained (the next interval is peak too) to
# ignore lone blips. Each onset is searched for only within its time-of-day band.
PEAK_DETECT_FACTOR = 1.4                     # price ≥ baseline × this ⇒ peak
PEAK_DETECT_BASELINE_PCTL = 0.30             # baseline = this percentile of prices
MORNING_PEAK_BAND = (4, 11)                  # search 04:00–11:00 for morning onset
EVENING_PEAK_BAND = (13, 21)                 # search 13:00–21:00 for evening onset

# MORNING_EXPORT window and safety factors.
# The window opens at this hour — early enough to catch a pre-dawn feed-in spike,
# after the overnight charge has normally finished — and closes at the (settable)
# solar-takeover hour. Outside it the mode never fires.
MORNING_EXPORT_START_HOUR = 4
# The reserve the mode leaves behind is the *modelled* remaining morning load
# multiplied by this. Selling too much means buying it back at morning-peak
# prices, which costs far more than the last kWh of export earns, so the model is
# deliberately padded.
MORNING_EXPORT_RESERVE_MARGIN = 1.2
# Restart band: once the pack reaches the floor, it must recover this far above
# it (e.g. from early solar) before exporting resumes. Without the band SOC
# hovers on the floor and the mode chatters on and off every cycle.
MORNING_EXPORT_RESTART_BAND_SOC = 3.0

# SPIKE_MISSION: a manual price-spike export flown from the Spike Control
# dashboard by an HA automation (`automation.spike_mission_controller`), not by
# Sentinel. The controller turns this flag on only while it is actually driving
# the plants (exporting). While it is on Sentinel yields — it writes nothing — so
# the two never fight. While a mission is merely armed (waiting for the price, or
# holding at its floor) the flag is off and Sentinel runs normally, rebalancing
# included. Only FAILSAFE outranks it. Hardcoded like the Sigen load/PV sensors.
SPIKE_MISSION_ENTITY = "input_boolean.spike_exporting"

# Floor for the *net* charge power used to size required_hours. The battery fills
# at charge_rate + PV − load (the Sigen grid_import_limitation caps total grid
# import, and PV First diverts PV into the pack), so a raw charge_rate under-books
# the window and the pack lands just shy of target. Clamp to this floor so the
# estimate stays finite when load transiently exceeds the rate.
GRID_CHARGE_MIN_EFFECTIVE_KW = 0.5

# Observed charge rate. The modelled rate (charge_rate + PV − load) is an upper
# bound the plant often can't hit — inverter/BMS taper, per-plant limits, a
# charge_rate set above what the Sigens will actually draw. Sentinel therefore
# *measures* the net kW reaching the pack while it charges (ΔSOC over Δt) and
# keeps an EMA of it, using whichever of modelled/observed is lower to size
# required_hours. Under-estimating the rate only starts the charge earlier;
# over-estimating runs the clock out short of target (seen 2026-08-09).
GRID_CHARGE_RATE_EMA_ALPHA = 0.25          # weight of each new observation
GRID_CHARGE_RATE_MIN_SAMPLE_S = 60         # ignore samples shorter than this
GRID_CHARGE_RATE_MAX_SAMPLE_S = 600        # ignore stale gaps (restart, dropout)
GRID_CHARGE_RATE_MIN_SAMPLES = 3           # trust the EMA only after this many

# Safety margin on the charge duration. required_hours is booked this much longer
# than the arithmetic minimum so a mid-charge load increase, a slower-than-modelled
# ramp, or a late start doesn't land the pack short at the peak.
GRID_CHARGE_TIME_MARGIN = 1.3

# Forced charge: fires when the time left to the peak drops below
# required_hours × this. Once forced, the charge LATCHES to the deadline — the
# ratio recomputes every cycle as SOC climbs, so without the latch the mode
# chattered on/off every few minutes (40+ transitions overnight, 2026-08-09).
GRID_CHARGE_FORCE_FACTOR = 1.5

# Top-up hold. Reaching target *before* the deadline used to end the charge, and
# household load then coasted the pack down so it met the peak several % below
# target. Instead GRID_CHARGE stays latched until the deadline passes and tops
# the pack back up whenever it sags this far below target.
GRID_CHARGE_TOPUP_BAND_SOC = 1.0

# How far a re-detected peak onset may move before its latches are treated as
# belonging to a *different* peak. Onsets jitter by an interval or two as the
# Amber forecast refreshes; a whole hour of movement is a genuinely new peak.
GRID_CHARGE_LATCH_TOLERANCE = timedelta(hours=1)

# Throttle for repeated Amber forecast failures (seconds between warnings) — a
# broken service signature otherwise logs every 30 s poll (1231 lines/10 h).
AMBER_FORECAST_WARN_INTERVAL_S = 900

# Load power sensors (not configurable — known Sigen entity IDs)
LOAD_POWER_1 = "sensor.sigen_plant_consumed_power"
LOAD_POWER_2 = "sensor.sigen_plant_2_consumed_power"

# PV power sensors (not configurable — known Sigen entity IDs)
PV_POWER_1 = "sensor.sigen_plant_pv_power"
PV_POWER_2 = "sensor.sigen_plant_2_pv_power"

# Battery power sensors (signed: positive = charging, negative = discharging)
BATTERY_POWER_1 = "sensor.sigen_plant_battery_power"
BATTERY_POWER_2 = "sensor.sigen_plant_2_battery_power"

# Grid active power sensors (signed: positive = import, negative = export)
# Used for true net metering calculation across both phases
GRID_ACTIVE_POWER_1 = "sensor.sigen_plant_grid_active_power"
GRID_ACTIVE_POWER_2 = "sensor.sigen_plant_2_grid_active_power"

# Default Sigen entity IDs (pre-fill for user convenience)
DEFAULT_SOC_1 = "sensor.sigen_plant_battery_state_of_charge"
DEFAULT_MODE_1 = "select.sigen_plant_remote_ems_control_mode"
DEFAULT_HA_SWITCH_1 = "switch.sigen_plant_remote_ems_controlled_by_home_assistant"
DEFAULT_EXPORT_LIMIT_1 = "number.sigen_plant_grid_export_limitation"
DEFAULT_IMPORT_LIMIT_1 = "number.sigen_plant_grid_import_limitation"
DEFAULT_BACKUP_SOC_1 = "number.sigen_plant_ess_backup_state_of_charge"
DEFAULT_EXPORT_POWER_1 = "sensor.sigen_plant_grid_export_power"
DEFAULT_IMPORT_POWER_1 = "sensor.sigen_plant_grid_import_power"

DEFAULT_SOC_2 = "sensor.sigen_plant_2_battery_state_of_charge"
DEFAULT_MODE_2 = "select.sigen_plant_2_remote_ems_control_mode"
DEFAULT_HA_SWITCH_2 = "switch.sigen_plant_2_remote_ems_controlled_by_home_assistant"
DEFAULT_EXPORT_LIMIT_2 = "number.sigen_plant_2_grid_export_limitation"
DEFAULT_IMPORT_LIMIT_2 = "number.sigen_plant_2_grid_import_limitation"
DEFAULT_BACKUP_SOC_2 = "number.sigen_plant_2_ess_backup_state_of_charge"
DEFAULT_EXPORT_POWER_2 = "sensor.sigen_plant_2_grid_export_power"
DEFAULT_IMPORT_POWER_2 = "sensor.sigen_plant_2_grid_import_power"

# Amber price sensors (live, current 5-min interval)
AMBER_FEED_IN_PRICE = "sensor.hill_end_feed_in_price"
AMBER_GENERAL_PRICE = "sensor.hill_end_general_price"

# Grid connection status sensors (not configurable — known Sigen entity IDs)
GRID_CONNECTION_1 = "sensor.sigen_plant_grid_connection_status"
GRID_CONNECTION_2 = "sensor.sigen_plant_2_grid_connection_status"
# Values meaning "on grid". The Sigen integration reported "On Grid" until
# ~2026-12-05, then switched to the enum key "on_grid" (the UI still shows
# "On Grid"). An exact match on the old string silently disabled REBALANCE
# and OUTAGE_PREP's grid check for days, so accept both.
GRID_ON_STATES = frozenset({"On Grid", "on_grid"})

# Battery mode names (as they appear in sigen_plant remote_ems_control_mode select)
MODE_MAXIMUM_SELF_CONSUMPTION = "Maximum Self Consumption"
MODE_COMMAND_CHARGING_GRID_FIRST = "Command Charging (Grid First)"
MODE_COMMAND_CHARGING_PV_FIRST = "Command Charging (PV First)"
MODE_COMMAND_DISCHARGING_PV_FIRST = "Command Discharging (PV First)"

# Forecast planner (planner.py) — see PLANNER.md. It re-plans every
# PLANNER_INTERVAL_S from the Amber import + feed-in forecasts, Solcast and the
# learned half-hour load, and always runs (shadow) so its plan and expected $
# are visible; PLAN_CHARGE / PLAN_EXPORT act on it only when switched on.
PLANNER_INTERVAL_S = 300
AMBER_FORECAST_CACHE_S = 300
DEFAULT_PLANNER_WEAR_COST = 0.03     # $ per kWh taken out of the pack
DEFAULT_PLANNER_EXPORT_KW = 14.0     # export ceiling, both plants (~7 kW each)
DEFAULT_PLANNER_EVENING_FLOOR = True  # hard evening cover on until trusted
DEFAULT_PHASE_PLANNING = False       # shadow until switched on
PLANNER_EFFICIENCY = 0.95            # each way (~90 % round trip)
PLANNER_BATT_CHARGE_KW = 20.0        # most the packs take (~10 kW each)
PLANNER_BATT_DISCHARGE_KW = 24.0     # 12 kW inverter each
PLANNER_NIGHT_SEED_KW = 0.8          # night load until the half-hour profile exists
PLANNER_FLOOR_FROM_HOUR = 12         # evening floor applies from here to 22:00
PLANNER_RATE_MARGIN_KW = 0.5         # added to the planned import while charging
PLANNER_MIN_RATE_KW = 1.0            # smallest charge / export setpoint used
PLANNER_PLAN_ATTR_SLOTS = 48         # half-hours of plan shown on the sensor

# Per-phase planner (PHASE_PLANNER.md). Each plant + phase is its own system
# (no net metering): own pack, load, solar share and limits; shared prices.
# The DNSP/installer export ceiling per plant is ~7 kW (not visible in HA);
# a plant exporting at least this much with a full pack is treated as
# curtailing its solar, so that half-hour is not used to learn the PV share.
PLANT_EXPORT_CEILING_KW = 6.8
# Per-plant state resolution, % of one 24.5 kWh pack: 1 % = 0.245 kWh, the
# same kWh step as the pooled planner's 0.5 % of 49 kWh, at half the states.
PLANT_STEP_PCT = 1.0
# Selling and holding (2026-12-21). A plant below PLANT_FULL_SOC only sells
# (battery or solar it could store) when its lean "spare" plan also says EXPORT
# (planner.SPARE_* factors). Once a plant changes action it holds that action
# PLANT_HOLD_S unless a hard reason ends it (off grid, feed-in below
# PLANT_SELL_STOP_PRICE, pack at its floor, charge at max) — the plan
# re-solves every 5 min on live load, so without this it flipped 60-100 times
# a day. Staying in EXPORT allows the live feed-in to dip PLANT_SELL_HYSTERESIS
# below the slot's sell_min before it stops.
PLANT_FULL_SOC = 97.0
PLANT_HOLD_S = 900
PLANT_SELL_HYSTERESIS = 0.02
PLANT_SELL_STOP_PRICE = 0.01
PLANT_SPIKE_PRICE = 0.30            # a held SELF gives way at once to feed-in this high
GRID_CONNECTION_BY_PLANT = (GRID_CONNECTION_1, GRID_CONNECTION_2)
