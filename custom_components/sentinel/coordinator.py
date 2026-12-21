"""Sentinel Energy Manager coordinator."""

import asyncio
from datetime import date, datetime, time, timedelta
import logging
from time import monotonic
from typing import Any

from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.helpers.device_registry import DeviceEntryType
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .const import (
    DOMAIN,
    SCAN_INTERVAL_SECONDS,
    MODE_FAILSAFE,
    MODE_SPIKE_MISSION,
    MODE_OUTAGE_PREP,
    MODE_GRID_CHARGE,
    MODE_MORNING_EXPORT,
    MODE_SOLAR_CURTAIL,
    MODE_SELF_CONSUMPTION,
    CONF_SOC_1,
    CONF_MODE_1,
    CONF_HA_SWITCH_1,
    CONF_EXPORT_LIMIT_1,
    CONF_IMPORT_LIMIT_1,
    CONF_BACKUP_SOC_1,
    CONF_EXPORT_POWER_1,
    CONF_IMPORT_POWER_1,
    CONF_SOC_2,
    CONF_MODE_2,
    CONF_HA_SWITCH_2,
    CONF_EXPORT_LIMIT_2,
    CONF_IMPORT_LIMIT_2,
    CONF_BACKUP_SOC_2,
    CONF_EXPORT_POWER_2,
    CONF_IMPORT_POWER_2,
    OPT_SOLAR_CURTAIL_PRICE_THRESHOLD,
    DEFAULT_SOLAR_CURTAIL_PRICE_THRESHOLD,
    DEFAULT_MAX_GRID_LIMIT,
    DEFAULT_MAX_CHARGE_SOC,
    DEFAULT_BACKUP_BUFFER,
    GRID_CHARGE_MORNING_DEADLINE_HOUR,
    GRID_CHARGE_MIN_EFFECTIVE_KW,
    GRID_CHARGE_RATE_EMA_ALPHA,
    GRID_CHARGE_RATE_MIN_SAMPLE_S,
    GRID_CHARGE_RATE_MAX_SAMPLE_S,
    GRID_CHARGE_RATE_MIN_SAMPLES,
    GRID_CHARGE_TIME_MARGIN,
    GRID_CHARGE_FORCE_FACTOR,
    GRID_CHARGE_TOPUP_BAND_SOC,
    GRID_CHARGE_LATCH_TOLERANCE,
    AMBER_FORECAST_WARN_INTERVAL_S,
    GRID_CHARGE_DAYTIME_START_HOUR,
    GRID_CHARGE_OVERNIGHT_START_HOUR,
    FALLBACK_EVENING_PEAK_HOUR,
    PEAK_DETECT_FACTOR,
    PEAK_DETECT_BASELINE_PCTL,
    MORNING_PEAK_BAND,
    EVENING_PEAK_BAND,
    PV_POWER_1,
    PV_POWER_2,
    LOAD_POWER_1,
    LOAD_POWER_2,
    BATTERY_POWER_1,
    BATTERY_POWER_2,
    GRID_ACTIVE_POWER_1,
    GRID_ACTIVE_POWER_2,
    GRID_CONNECTION_1,
    GRID_CONNECTION_2,
    GRID_ON_STATES,
    AMBER_FEED_IN_PRICE,
    MODE_MAXIMUM_SELF_CONSUMPTION,
    MODE_COMMAND_CHARGING_PV_FIRST,
    MODE_COMMAND_DISCHARGING_PV_FIRST,
    CONF_CAPACITY_KWH,
    CONF_AMBER_SITE_NAME,
    OPT_GRID_CHARGE_RATE_KW,
    OPT_GRID_CHARGE_HYSTERESIS_SOC,
    OPT_GRID_CHARGE_MIN_RESERVE_SOC,
    OPT_GRID_CHARGE_MAX_SOC,
    OPT_MORNING_EXPORT_MIN_PRICE,
    OPT_MORNING_EXPORT_RATE_KW,
    OPT_MORNING_EXPORT_TAKEOVER_HOUR,
    DEFAULT_MORNING_EXPORT_MIN_PRICE,
    DEFAULT_MORNING_EXPORT_RATE_KW,
    DEFAULT_MORNING_EXPORT_TAKEOVER_HOUR,
    MORNING_EXPORT_START_HOUR,
    MORNING_EXPORT_RESERVE_MARGIN,
    MORNING_EXPORT_RESTART_BAND_SOC,
    OPT_OUTAGE_DATE,
    OPT_OUTAGE_TARGET_SOC,
    DEFAULT_GRID_CHARGE_RATE_KW,
    DEFAULT_GRID_CHARGE_HYSTERESIS_SOC,
    DEFAULT_OUTAGE_TARGET_SOC,
    DEFAULT_GRID_CHARGE_MIN_RESERVE_SOC,
    DEFAULT_GRID_CHARGE_MAX_SOC,
    DEFAULT_SEED_MORNING_KWH,
    DEFAULT_SEED_EVENING_KWH,
    DEFAULT_SEED_DAYTIME_KWH,
    CONF_SOLCAST_TODAY,
    CONF_SOLCAST_TOMORROW,
    FAILSAFE_DEBOUNCE_POLLS,
    OUTAGE_PREP_START_HOUR,
    OUTAGE_PREP_END_HOUR,
    SPIKE_MISSION_ENTITY,
    MODE_PLAN_CHARGE,
    MODE_PLAN_EXPORT,
    AMBER_GENERAL_PRICE,
    OPT_PLANNER_WEAR_COST,
    OPT_PLANNER_EXPORT_KW,
    OPT_PLANNER_EVENING_FLOOR,
    PLANNER_INTERVAL_S,
    AMBER_FORECAST_CACHE_S,
    DEFAULT_PLANNER_WEAR_COST,
    DEFAULT_PLANNER_EXPORT_KW,
    DEFAULT_PLANNER_EVENING_FLOOR,
    PLANNER_EFFICIENCY,
    PLANNER_BATT_CHARGE_KW,
    PLANNER_BATT_DISCHARGE_KW,
    PLANNER_NIGHT_SEED_KW,
    PLANNER_FLOOR_FROM_HOUR,
    PLANNER_RATE_MARGIN_KW,
    PLANNER_MIN_RATE_KW,
    PLANNER_PLAN_ATTR_SLOTS,
    PLANT_EXPORT_CEILING_KW,
    PLANT_STEP_PCT,
    PLANT_FULL_SOC,
    PLANT_HOLD_S,
    PLANT_SELL_HYSTERESIS,
    PLANT_SELL_STOP_PRICE,
    PLANT_SPIKE_PRICE,
    OPT_PHASE_PLANNING,
    DEFAULT_PHASE_PLANNING,
    GRID_CONNECTION_BY_PLANT,
)
from .learning import (
    LoadLearner, PlantLearner, MORNING_BAND, EVENING_BAND, sample_from_values,
)
from . import planner as plan_mod

_LOGGER = logging.getLogger(__name__)

# Grid limits are in kW (0–12) and backup SOC in % — a setpoint that differs
# from the current value by less than this is treated as "already set" and the
# write is skipped. Keeps redundant writes off the Sigen Modbus interface.
WRITE_TOLERANCE = 0.05

# Minimum spacing between consecutive Modbus-backed writes to the Sigen gateways.
# Each dongle has a single-connection Modbus interface that can be knocked offline
# by a burst of commands, so a mode change (which may touch several controls) is
# trickled out one write at a time with at least this gap between them, and each
# write is awaited to completion before the next is issued. A full ~8-write mode
# change therefore spreads over a few seconds — comfortably inside the 30 s cycle.
WRITE_MIN_GAP_SECONDS = 0.4


class SentinelCoordinator(DataUpdateCoordinator[dict]):
    """Sentinel Energy Manager coordinator."""

    def __init__(self, hass: HomeAssistant, config_entry):
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=timedelta(seconds=SCAN_INTERVAL_SECONDS),
        )
        self.config_entry = config_entry
        self._opts = {}
        self._current_mode = MODE_SELF_CONSUMPTION
        self._load_options()

        # Mode enable flags — stored in memory, persisted to options
        self._mode_enabled = {
            MODE_SOLAR_CURTAIL: config_entry.options.get("solar_curtail_enabled", False),
            MODE_GRID_CHARGE: config_entry.options.get("grid_charge_enabled", False),
            MODE_OUTAGE_PREP: config_entry.options.get("outage_prep_enabled", False),
            MODE_MORNING_EXPORT: config_entry.options.get("morning_export_enabled", False),
            MODE_PLAN_CHARGE: config_entry.options.get("plan_charge_enabled", False),
            MODE_PLAN_EXPORT: config_entry.options.get("plan_export_enabled", False),
        }

        self.device_info = DeviceInfo(
            identifiers={(DOMAIN, config_entry.entry_id)},
            name="Sentinel Energy Manager",
            manufacturer="Custom",
            model="Sentinel",
            sw_version="1.0.0",
            entry_type=DeviceEntryType.SERVICE,
        )

        # Amber forecast cache, per channel ("general" / "feed_in").
        self._forecast_cache: dict[str, list[dict]] = {}
        self._forecast_cache_time: dict[str, datetime] = {}
        # Forecast planner: the plan priced at Amber's predicted feed-in (used
        # for exports), the cautious one priced at the low band (used for grid
        # buying, so we never buy for a spike that may not come), when they
        # were made, and this cycle's decision.
        self._plan: plan_mod.Plan | None = None
        self._plan_cautious: plan_mod.Plan | None = None
        self._plan_time: datetime | None = None
        self._plan_status: str = "waiting"
        self._plan_charge_active: bool = False
        self._plan_export_active: bool = False
        self._plan_rate_kw: float = 0.0
        # Per-phase planner: one predicted + cautious plan per plant (always
        # computed, shadow unless `Per-phase planning` is on), and this cycle's
        # per-plant decision: {"action", "rate_kw", "detail"}.
        self._plant_plans: list[plan_mod.PlantPlan] | None = None
        self._plant_plan_status: str = "waiting"
        self._plant_decisions: list[dict] = [_idle_decision(), _idle_decision()]
        # Per plant: (action, since) of the action last acted on, for the hold.
        self._plant_held: list[tuple[str, datetime | None]] = [
            (plan_mod.ACTION_SELF, None), (plan_mod.ACTION_SELF, None),
        ]
        self._forecast_warned_monotonic: float | None = None
        self._grid_charge_active: bool = False
        self._grid_charge_target: float = DEFAULT_GRID_CHARGE_MAX_SOC
        self._outage_prep_active: bool = False
        # GRID_CHARGE latches, both keyed to the deadline they were set for so a
        # new charge phase starts clean. `forced` holds a time-pressed charge on
        # until the deadline (the trigger ratio flickers as SOC climbs);
        # `hold` keeps topping the pack up after target is met, so it enters the
        # peak full rather than coasting down on household load.
        self._grid_charge_forced_until: datetime | None = None
        self._grid_charge_hold_until: datetime | None = None
        # Measured net charge power (kW into the pack) while GRID_CHARGE applies,
        # as an EMA of ΔSOC/Δt, plus the previous sample and a sample count.
        self._observed_charge_kw: float | None = None
        self._observed_charge_samples: int = 0
        self._charge_sample: tuple[datetime, float] | None = None
        # MORNING_EXPORT: the SOC floor the morning sell-down stops at, recomputed
        # every cycle (it decays through the morning as less load is left to cover).
        self._morning_export_floor: float = 100.0
        # Consecutive polls with a critical entity unavailable (FAILSAFE debounce)
        self._unavailable_count: int = 0
        # Monotonic timestamp of the last Modbus-backed write, for write pacing.
        self._last_write_monotonic: float = 0.0
        # Detected next price-peak onsets (datetimes), for GRID_CHARGE deadlines
        # and visibility sensors. None until the first evaluation.
        self._next_morning_peak: datetime | None = None
        self._next_evening_peak: datetime | None = None
        # Learns per-window daily consumption so GRID_CHARGE targets self-tune.
        self._learner = LoadLearner(hass, config_entry.entry_id)
        # Per-plant half-hour load + PV-share profiles for the per-phase planner.
        self._plant_learner = PlantLearner(hass, config_entry.entry_id)

    def _load_options(self):
        """Load options from config entry (options override data)."""
        data = self.config_entry.data
        options = self.config_entry.options
        self._opts = {
            OPT_SOLAR_CURTAIL_PRICE_THRESHOLD: options.get(
                OPT_SOLAR_CURTAIL_PRICE_THRESHOLD, DEFAULT_SOLAR_CURTAIL_PRICE_THRESHOLD,
            ),
            OPT_GRID_CHARGE_RATE_KW: options.get(
                OPT_GRID_CHARGE_RATE_KW, DEFAULT_GRID_CHARGE_RATE_KW,
            ),
            OPT_GRID_CHARGE_HYSTERESIS_SOC: options.get(
                OPT_GRID_CHARGE_HYSTERESIS_SOC, DEFAULT_GRID_CHARGE_HYSTERESIS_SOC,
            ),
            OPT_GRID_CHARGE_MIN_RESERVE_SOC: options.get(
                OPT_GRID_CHARGE_MIN_RESERVE_SOC, DEFAULT_GRID_CHARGE_MIN_RESERVE_SOC,
            ),
            OPT_GRID_CHARGE_MAX_SOC: options.get(
                OPT_GRID_CHARGE_MAX_SOC, DEFAULT_GRID_CHARGE_MAX_SOC,
            ),
            OPT_MORNING_EXPORT_MIN_PRICE: options.get(
                OPT_MORNING_EXPORT_MIN_PRICE, DEFAULT_MORNING_EXPORT_MIN_PRICE,
            ),
            OPT_MORNING_EXPORT_RATE_KW: options.get(
                OPT_MORNING_EXPORT_RATE_KW, DEFAULT_MORNING_EXPORT_RATE_KW,
            ),
            OPT_MORNING_EXPORT_TAKEOVER_HOUR: options.get(
                OPT_MORNING_EXPORT_TAKEOVER_HOUR, DEFAULT_MORNING_EXPORT_TAKEOVER_HOUR,
            ),
            OPT_PLANNER_WEAR_COST: options.get(
                OPT_PLANNER_WEAR_COST, DEFAULT_PLANNER_WEAR_COST,
            ),
            OPT_PLANNER_EXPORT_KW: options.get(
                OPT_PLANNER_EXPORT_KW, DEFAULT_PLANNER_EXPORT_KW,
            ),
            OPT_PLANNER_EVENING_FLOOR: options.get(
                OPT_PLANNER_EVENING_FLOOR, DEFAULT_PLANNER_EVENING_FLOOR,
            ),
            OPT_PHASE_PLANNING: options.get(
                OPT_PHASE_PLANNING, DEFAULT_PHASE_PLANNING,
            ),
            OPT_OUTAGE_DATE: options.get(OPT_OUTAGE_DATE, ""),
            OPT_OUTAGE_TARGET_SOC: options.get(
                OPT_OUTAGE_TARGET_SOC, DEFAULT_OUTAGE_TARGET_SOC,
            ),
        }

    async def async_set_option(self, key: str, value: Any) -> None:
        """Set an option and persist to config entry."""
        self.hass.config_entries.async_update_entry(
            self.config_entry, options={**self.config_entry.options, key: value}
        )
        self._load_options()
        await self.async_refresh()

    def set_mode_enabled(self, mode: str, enabled: bool) -> None:
        """Set a mode's enabled state (called by switch entities)."""
        self._mode_enabled[mode] = enabled
        # Persist to options (without triggering reload)
        self.hass.config_entries.async_update_entry(
            self.config_entry,
            options={
                **self.config_entry.options,
                f"{mode.lower()}_enabled": enabled,
            },
        )

    def is_mode_enabled(self, mode: str) -> bool:
        """Check if a mode is enabled."""
        return self._mode_enabled.get(mode, False)

    async def _async_update_data(self) -> dict:
        """Fetch data from Sigen entities and evaluate priority mode."""
        try:
            await self._learner.async_load()
            await self._plant_learner.async_load()
            config = self.config_entry.data
            soc_1 = self._get_state_float(config[CONF_SOC_1])
            soc_2 = self._get_state_float(config[CONF_SOC_2])
            backup_soc_1 = self._get_state_float(config[CONF_BACKUP_SOC_1])
            backup_soc_2 = self._get_state_float(config[CONF_BACKUP_SOC_2])
            ha_switch_1 = self._get_state_bool(config[CONF_HA_SWITCH_1])
            ha_switch_2 = self._get_state_bool(config[CONF_HA_SWITCH_2])
            export_power_1 = self._get_state_float(config[CONF_EXPORT_POWER_1]) or 0
            export_power_2 = self._get_state_float(config[CONF_EXPORT_POWER_2]) or 0
            import_power_1 = self._get_state_float(config[CONF_IMPORT_POWER_1]) or 0
            import_power_2 = self._get_state_float(config[CONF_IMPORT_POWER_2]) or 0

            # FAILSAFE: any critical entity unavailable OR either HA switch off
            entities_unavailable = any(
                val is None
                for val in [soc_1, soc_2, backup_soc_1, backup_soc_2, ha_switch_1, ha_switch_2]
            )
            ha_switches_off = (ha_switch_1 is False) or (ha_switch_2 is False)

            # Debounce transient sensor dropouts: a critical entity must read
            # unavailable for FAILSAFE_DEBOUNCE_POLLS consecutive cycles before
            # tripping FAILSAFE. An HA control switch turned off is a deliberate
            # user action and still trips immediately.
            if entities_unavailable:
                self._unavailable_count += 1
            else:
                self._unavailable_count = 0
            unavailable_confirmed = (
                entities_unavailable
                and self._unavailable_count >= FAILSAFE_DEBOUNCE_POLLS
            )

            if unavailable_confirmed or ha_switches_off:
                if self._current_mode != MODE_FAILSAFE:
                    _LOGGER.warning(
                        "Entering FAILSAFE: entities_unavailable=%s, ha_switches_off=%s",
                        entities_unavailable, ha_switches_off,
                    )
                await self._async_apply_failsafe()
                self._current_mode = MODE_FAILSAFE
            elif entities_unavailable:
                # Transient dropout within the debounce grace period — hold the
                # current mode this cycle rather than acting on partial data.
                _LOGGER.debug(
                    "Critical entity unavailable (%d/%d) — holding mode %s",
                    self._unavailable_count, FAILSAFE_DEBOUNCE_POLLS, self._current_mode,
                )
            elif self._spike_mission_on():
                # The spike mission controller is exporting and owns the
                # plants. Yield: no writes, no evaluation.
                if self._current_mode != MODE_SPIKE_MISSION:
                    _LOGGER.info(
                        "Mode change: %s -> %s (yielding to the spike mission controller)",
                        self._current_mode, MODE_SPIKE_MISSION,
                    )
                    self._current_mode = MODE_SPIKE_MISSION
            else:
                mean_soc = (soc_1 + soc_2) / 2

                # Forecast planner: re-plan when due (always — shadow when its
                # modes are off), then decide this cycle's PLAN_* action.
                # A planner fault must never stop the rest of the stack.
                try:
                    await self._async_update_plan(mean_soc)
                    self._evaluate_plan(mean_soc)
                    self._evaluate_plant_plans()
                    if self._opts[OPT_PHASE_PLANNING]:
                        # Per-phase: PLAN_* run while either plant's own plan
                        # says so; each plant is then driven on its own.
                        acts = [d["action"] for d in self._plant_decisions]
                        self._plan_charge_active = plan_mod.ACTION_CHARGE in acts
                        self._plan_export_active = plan_mod.ACTION_EXPORT in acts
                except Exception as err:  # noqa: BLE001
                    _LOGGER.warning("Planner step failed: %s", err)
                    self._plan_status = "error"
                    self._plan = self._plan_cautious = None
                    self._plan_charge_active = self._plan_export_active = False
                    self._plant_plans = None
                    self._plant_decisions = [_idle_decision(), _idle_decision()]

                # Pre-compute GRID_CHARGE condition asynchronously before priority
                # evaluation. Planner charging, when on, replaces it.
                if self.is_mode_enabled(MODE_PLAN_CHARGE):
                    self._grid_charge_active = False
                    self._clear_charge_latches()
                    self._grid_charge_target = self._compute_grid_charge_target()
                elif self.is_mode_enabled(MODE_GRID_CHARGE):
                    self._grid_charge_active = await self._async_evaluate_grid_charge(mean_soc)
                else:
                    self._grid_charge_active = False
                    self._grid_charge_target = self._compute_grid_charge_target()

                # Pre-compute OUTAGE_PREP condition asynchronously before priority evaluation
                if self.is_mode_enabled(MODE_OUTAGE_PREP):
                    self._outage_prep_active = await self._async_evaluate_outage_prep(mean_soc)
                else:
                    self._outage_prep_active = False

                # The morning sell-down floor decays as the morning progresses, so
                # it is recomputed every cycle and exposed as a sensor whether or
                # not the mode is armed.
                self._morning_export_floor = self._compute_morning_export_floor()

                new_mode = self._evaluate_priority(
                    soc_1, soc_2, backup_soc_1, backup_soc_2, mean_soc,
                )

                if new_mode != self._current_mode:
                    _LOGGER.info("Mode change: %s -> %s", self._current_mode, new_mode)
                    # Restore grid limits when leaving a mode that constrains them
                    if self._current_mode in (
                        MODE_GRID_CHARGE, MODE_OUTAGE_PREP, MODE_MORNING_EXPORT,
                        MODE_SPIKE_MISSION, MODE_PLAN_CHARGE, MODE_PLAN_EXPORT,
                    ):
                        await self._restore_all_grid_limits()
                    self._current_mode = new_mode

                await self._apply_mode(self._current_mode)

                # Learn how fast the pack actually fills under this mode, so the
                # next required_hours is sized off measured kW, not nameplate.
                self._record_charge_rate_sample(mean_soc)

            # Grid power per phase from the signed grid_active_power sensors
            # (positive = import, negative = export). There is NO net metering:
            # each phase is billed on its own, so one phase importing while the
            # other exports is paid import AND credited feed-in. Import and
            # export are therefore summed per phase, never netted.
            gap_1 = self._get_state_float(GRID_ACTIVE_POWER_1) or 0
            gap_2 = self._get_state_float(GRID_ACTIVE_POWER_2) or 0
            net_grid_import = max(0, gap_1) + max(0, gap_2)
            net_grid_export = max(0, -gap_1) + max(0, -gap_2)
            net_grid_power = net_grid_export - net_grid_import

            soc_diff = abs((soc_1 or 0) - (soc_2 or 0))
            mean_soc = ((soc_1 or 0) + (soc_2 or 0)) / 2
            combined_pv = self._get_combined_pv_kw()
            combined_load = self._get_combined_load_kw()

            # Feed the load learner this cycle's consumption so GRID_CHARGE
            # targets self-tune from real usage.
            await self._learner.async_record(dt_util.now(), combined_load)
            await self._plant_learner.async_record(
                dt_util.now(), self._plant_sample(),
            )

            # Calculate net battery power (sum of both plants)
            # Sigen battery_power: positive = charging, negative = discharging
            # Negate so net_battery_power follows positive = discharging convention
            bp_1 = self._get_state_float(BATTERY_POWER_1) or 0
            bp_2 = self._get_state_float(BATTERY_POWER_2) or 0
            net_battery_power = -(bp_1 + bp_2)  # already in kW
            net_battery_discharge = max(0, net_battery_power)
            net_battery_charge = max(0, -net_battery_power)

            return {
                "soc_1": soc_1,
                "soc_2": soc_2,
                "soc_diff": soc_diff,
                "mean_soc": mean_soc,
                "net_grid_power": net_grid_power,
                "net_grid_import": net_grid_import,
                "net_grid_export": net_grid_export,
                "combined_pv_power": combined_pv,
                "combined_load_power": combined_load,
                "net_battery_power": net_battery_power,
                "net_battery_discharge": net_battery_discharge,
                "net_battery_charge": net_battery_charge,
                "active_mode": self._current_mode,
                "phase_planning": bool(self._opts[OPT_PHASE_PLANNING]),
                "solar_curtail_active": self._current_mode == MODE_SOLAR_CURTAIL,
                "failsafe_active": self._current_mode == MODE_FAILSAFE,
                "grid_charging_active": self._current_mode in (
                    MODE_GRID_CHARGE, MODE_OUTAGE_PREP,
                ),
                "grid_charge_target": self._grid_charge_target,
                "outage_prep_active": self._current_mode == MODE_OUTAGE_PREP,
                "morning_export_active": self._current_mode == MODE_MORNING_EXPORT,
                "spike_mission_active": self._current_mode == MODE_SPIKE_MISSION,
                "plan_charge_active": self._current_mode == MODE_PLAN_CHARGE,
                "plan_export_active": self._current_mode == MODE_PLAN_EXPORT,
                **self._plan_data(),
                **self._plant_plan_data(),
                "morning_export_floor_soc": self._morning_export_floor,
                "next_morning_peak": self._next_morning_peak,
                "next_evening_peak": self._next_evening_peak,
                "learned_morning_load": round(
                    self._learner.morning_kwh(DEFAULT_SEED_MORNING_KWH), 2,
                ),
                "learned_daytime_load": round(
                    self._learner.daytime_kwh(DEFAULT_SEED_DAYTIME_KWH), 2,
                ),
                "learned_evening_load": round(
                    self._learner.evening_kwh(DEFAULT_SEED_EVENING_KWH), 2,
                ),
                "learning_days": self._learner.days_learned,
                "plant_profile_days": self._plant_learner.days,
                "plant_profiles": self._plant_profile_attrs(),
                "evening_target_soc": self._compute_grid_charge_target(),
                "overnight_target_soc": self._compute_overnight_target(
                    self._next_morning_peak,
                ),
            }
        except Exception as err:
            _LOGGER.error("Error in coordinator update: %s", err)
            raise UpdateFailed(f"Error: {err}")

    def _spike_mission_on(self) -> bool:
        """True while the spike mission controller is exporting."""
        return self.hass.states.is_state(SPIKE_MISSION_ENTITY, "on")

    def async_watch_spike_mission(self) -> None:
        """Re-evaluate the moment the exporting flag flips, not on the next poll.

        Without this, Sentinel could re-write its own mode for up to 30 s after
        export starts and fight the controller's first writes.
        """
        @callback
        def _flipped(event: Event) -> None:
            self.hass.async_create_task(self.async_request_refresh())

        self.config_entry.async_on_unload(
            async_track_state_change_event(
                self.hass, [SPIKE_MISSION_ENTITY], _flipped,
            )
        )

    def _evaluate_priority(
        self,
        soc_1: float,
        soc_2: float,
        backup_soc_1: float,
        backup_soc_2: float,
        mean_soc: float,
    ) -> str:
        """Evaluate priority and return the highest-priority valid mode."""
        # Priority 1: FAILSAFE — already handled in _async_update_data

        # Priority 2: OUTAGE_PREP
        if self.is_mode_enabled(MODE_OUTAGE_PREP):
            if self._check_outage_prep_conditions():
                return MODE_OUTAGE_PREP

        # Priority 3: PLAN_CHARGE (planner buying), else GRID_CHARGE
        if self.is_mode_enabled(MODE_PLAN_CHARGE):
            if self._plan_charge_active:
                return MODE_PLAN_CHARGE
        elif self.is_mode_enabled(MODE_GRID_CHARGE):
            if self._check_grid_charge_conditions():
                return MODE_GRID_CHARGE

        # Priority 3½: PLAN_EXPORT (planner selling) — outranks MORNING_EXPORT,
        # which it generalises.
        if self.is_mode_enabled(MODE_PLAN_EXPORT):
            if self._plan_export_active:
                return MODE_PLAN_EXPORT

        # Priority 4: MORNING_EXPORT — pooled (both packs at one rate, one
        # floor), so it stands aside while per-phase planning runs: the plant
        # plans already cover the morning. On 21 Dec it sold both packs at 10c
        # from 04:00 and plant 1 then bought at 26c from 07:00.
        if self.is_mode_enabled(MODE_MORNING_EXPORT) and not self._opts[OPT_PHASE_PLANNING]:
            if self._check_morning_export_conditions(mean_soc):
                return MODE_MORNING_EXPORT

        # Priority 6: SOLAR_CURTAIL
        if self.is_mode_enabled(MODE_SOLAR_CURTAIL):
            if self._check_solar_curtail_conditions():
                return MODE_SOLAR_CURTAIL

        # Priority 7: SELF_CONSUMPTION (always valid)
        return MODE_SELF_CONSUMPTION

    def _check_outage_prep_conditions(self) -> bool:
        return self._outage_prep_active

    def _check_grid_charge_conditions(self) -> bool:
        return self._grid_charge_active

    def _check_solar_curtail_conditions(self) -> bool:
        """Check if SOLAR_CURTAIL conditions are met (low feed-in price + solar producing)."""
        feed_in_price = self._get_state_float(AMBER_FEED_IN_PRICE)
        if feed_in_price is None:
            return False

        threshold = self._opts[OPT_SOLAR_CURTAIL_PRICE_THRESHOLD]
        if feed_in_price >= threshold:
            return False

        combined_pv = self._get_combined_pv_kw()
        if combined_pv is None or combined_pv <= 0:
            return False

        return True


    async def _async_fetch_amber_forecasts(
        self, channel: str = "general",
    ) -> list[dict] | None:
        """Fetch Amber forecasts for one channel ("general" or "feed_in"),
        cached for AMBER_FORECAST_CACHE_S. Feed-in prices come back positive
        when we are paid (the Amber integration flips the sign)."""
        now = dt_util.now()

        # Return cached data if fresh
        cached_at = self._forecast_cache_time.get(channel)
        if (
            channel in self._forecast_cache
            and cached_at is not None
            and (now - cached_at).total_seconds() < AMBER_FORECAST_CACHE_S
        ):
            return self._forecast_cache[channel]

        # Discover Amber config entry
        amber_entries = self.hass.config_entries.async_entries("amberelectric")
        if not amber_entries:
            _LOGGER.debug("No amberelectric config entries — GRID_CHARGE forecast unavailable")
            return None

        entry = amber_entries[0]
        # The service field was renamed `config_entry` → `config_entry_id` (and
        # now takes the entry_id, not the site title). Passing the old key fails
        # schema validation outright, which silently strips GRID_CHARGE of every
        # forecast: no peak detection, no cheap-window selection, and charging
        # only ever via the last-minute forced path (seen 2026-08-08/09). Try the
        # current signature first, fall back to the legacy one.
        attempts = (
            {"config_entry_id": entry.entry_id, "channel_type": channel},
            {"config_entry": entry.title, "channel_type": channel},
        )
        last_err: Exception | None = None
        for payload in attempts:
            try:
                response = await self.hass.services.async_call(
                    "amberelectric",
                    "get_forecasts",
                    payload,
                    blocking=True,
                    return_response=True,
                )
            except Exception as err:  # noqa: BLE001 — service schema/API errors
                last_err = err
                continue

            forecasts = (response or {}).get("forecasts", [])
            if not forecasts:
                self._warn_forecast("Amber get_forecasts returned empty list")
                return None

            self._forecast_cache[channel] = forecasts
            self._forecast_cache_time[channel] = now
            self._forecast_warned_monotonic = None
            _LOGGER.debug(
                "Cached %d Amber %s forecast intervals", len(forecasts), channel,
            )
            return forecasts

        self._warn_forecast(f"Failed to fetch Amber forecasts: {last_err}")
        return None

    def _warn_forecast(self, message: str) -> None:
        """Log a forecast failure, throttled so a persistent fault isn't spammed."""
        now = monotonic()
        if (
            self._forecast_warned_monotonic is not None
            and (now - self._forecast_warned_monotonic) < AMBER_FORECAST_WARN_INTERVAL_S
        ):
            _LOGGER.debug(message)
            return
        self._forecast_warned_monotonic = now
        _LOGGER.warning(message)

    def _select_cheapest_charge_window(
        self, forecasts: list[dict], required_hours: float, deadline: datetime,
    ) -> set[str]:
        """Select the cheapest *contiguous* block of intervals covering required_hours.

        Picking the N globally-cheapest intervals scatters the charge across
        non-adjacent 5-min slots, so GRID_CHARGE toggles on/off every few minutes
        and REBALANCE steals the gaps — the pack thrashes instead of charging.
        Instead, slide over the time-ordered eligible intervals and pick the
        single contiguous run (cheapest by total cost) that covers the required
        hours, so the charge runs as one uninterrupted block.

        Returns a set of start_time strings for the selected intervals.
        """
        now = dt_util.now()
        if deadline <= now:
            return set()

        # Filter to intervals that start at or after now and end before deadline
        eligible = []
        for interval in forecasts:
            try:
                start_str = interval.get("start_time", "")
                end_str = interval.get("end_time", "")
                if not start_str or not end_str:
                    continue
                start_dt = dt_util.as_local(dt_util.parse_datetime(start_str))
                end_dt = dt_util.as_local(dt_util.parse_datetime(end_str))
                if start_dt is None or end_dt is None:
                    continue
                # Include if start >= now AND end <= deadline. The deadline is the
                # next price-peak onset, so every eligible interval is pre-peak
                # (off-peak) by construction — no separate window gate needed.
                if start_dt >= now and end_dt <= deadline:
                    eligible.append({
                        "start_time": start_str,
                        "start_dt": start_dt,
                        "per_kwh": float(interval.get("per_kwh", 999)),
                        "duration_hours": (end_dt - start_dt).total_seconds() / 3600,
                    })
            except (ValueError, TypeError, KeyError):
                continue

        if not eligible:
            return set()

        # Order by time so a run of consecutive list entries is contiguous in
        # time (intervals within a single off-peak window have no gaps).
        eligible.sort(key=lambda x: x["start_dt"])
        total_hours = sum(e["duration_hours"] for e in eligible)
        if total_hours <= required_hours:
            # Not enough cheap time to be selective — take everything available.
            return {e["start_time"] for e in eligible}

        # Sliding window: cheapest contiguous run covering >= required_hours.
        n = len(eligible)
        best_cost: float | None = None
        best_range: tuple[int, int] | None = None
        for i in range(n):
            hours = 0.0
            cost = 0.0
            for j in range(i, n):
                dur = eligible[j]["duration_hours"]
                hours += dur
                cost += eligible[j]["per_kwh"] * dur
                if hours >= required_hours:
                    if best_cost is None or cost < best_cost:
                        best_cost = cost
                        best_range = (i, j)
                    break

        if best_range is None:
            return {e["start_time"] for e in eligible}
        lo, hi = best_range
        return {eligible[k]["start_time"] for k in range(lo, hi + 1)}

    def _kwh_to_soc(self, kwh: float) -> float:
        """Convert an energy amount to SOC percent of the combined pack."""
        capacity_kwh = 2 * self.config_entry.data.get(CONF_CAPACITY_KWH, 24.5)
        return (kwh / capacity_kwh) * 100 if capacity_kwh else 0.0

    def _backup_reserve_soc(self) -> float:
        """The Sigen ESS backup-reserve SOC below which the packs won't discharge.

        Energy sitting below this floor is not deliverable to the house, so a
        kWh-derived charge target must be lifted by this much or the pack floors
        out mid-peak with the load only partly covered. Uses the mean of the two
        packs' configured backup SOC (they share one meter); 0 if unreadable.
        """
        config = self.config_entry.data
        values = [
            v for v in (
                self._get_state_float(config[CONF_BACKUP_SOC_1]),
                self._get_state_float(config[CONF_BACKUP_SOC_2]),
            ) if v is not None
        ]
        return sum(values) / len(values) if values else 0.0

    def _compute_grid_charge_target(self) -> float:
        """Evening (daytime-phase) target SOC — enough to cover the *learned*
        evening-peak load, clamped to [min_reserve, max_charge].

        The learned load is deliverable energy, so it sits *on top of* the ESS
        backup reserve (the pack won't discharge below it); without that offset
        the target floors out mid-peak with ~reserve% of the load uncovered.

        Seasonal for free: the trailing average tracks dark winter evenings up
        (bigger load → higher target) and lighter summer evenings down.
        """
        min_reserve = self._opts[OPT_GRID_CHARGE_MIN_RESERVE_SOC]
        max_charge = self._opts[OPT_GRID_CHARGE_MAX_SOC]
        evening_kwh = self._learner.evening_kwh(DEFAULT_SEED_EVENING_KWH)
        reserve = self._backup_reserve_soc()
        target = reserve + self._kwh_to_soc(evening_kwh)
        clamped = round(max(min_reserve, min(max_charge, target)), 1)
        _LOGGER.debug(
            "Evening target %.1f%% (learned evening load %.1f kWh + reserve "
            "%.1f%%, %d days)",
            clamped, evening_kwh, reserve, self._learner.days_learned,
        )
        return clamped

    def _solcast_today_entity(self) -> str | None:
        """Entity id for *today's* Solcast forecast.

        Prefers the configured value. If the site only wired up the "tomorrow"
        sensor (today was an optional field and long went unused), derive today's
        from it — the Solcast integration names the pair identically bar the
        `_today` / `_tomorrow` suffix — so the post-midnight overnight path reads
        the right day without needing a reconfigure.
        """
        data = self.config_entry.data
        today = data.get(CONF_SOLCAST_TODAY)
        if today:
            return today
        tomorrow = data.get(CONF_SOLCAST_TOMORROW)
        if tomorrow and tomorrow.endswith("_tomorrow"):
            return tomorrow[: -len("_tomorrow")] + "_today"
        return None

    def _overnight_solar_kwh(
        self, morning_onset: datetime | None,
    ) -> tuple[float | None, str]:
        """Forecast generation (kWh) for the solar day that will refill the pack
        *after* this overnight charge, plus a short label of which day was read.

        The overnight window straddles midnight (22:00 → morning peak), so the
        day that dawns after the charge is *tomorrow* before midnight but
        *today* once past it. We decide from the date of the morning-peak onset
        this cap charges toward: same date as now → the peak is later today →
        today's Solcast; otherwise → tomorrow's. Falls back to the other day's
        entity if the preferred one is unavailable, and to None only when neither
        can be read.
        """
        now = dt_util.now()
        onset = morning_onset or self._next_morning_peak
        if onset is not None:
            coming_day_is_today = onset.date() == now.date()
        else:
            coming_day_is_today = now.hour < GRID_CHARGE_MORNING_DEADLINE_HOUR

        today_ent = self._solcast_today_entity()
        tomorrow_ent = self.config_entry.data.get(CONF_SOLCAST_TOMORROW)
        if coming_day_is_today:
            primary, secondary, label = today_ent, tomorrow_ent, "today"
        else:
            primary, secondary, label = tomorrow_ent, today_ent, "tomorrow"

        value = self._get_state_float(primary) if primary else None
        if value is not None:
            return value, label
        # Preferred day unavailable — fall back to the other day's forecast.
        value = self._get_state_float(secondary) if secondary else None
        return value, (label + "(fallback)" if value is not None else "n/a")

    def _compute_overnight_target(
        self, morning_onset: datetime | None = None,
    ) -> float:
        """Overnight (morning-phase) cap SOC.

        Floor = the *learned* morning-peak load as SOC — this guarantees the
        morning peak is covered from battery. Ceiling = max_charge. From the
        ceiling we subtract the exportable solar surplus (the *coming* day's
        Solcast minus the learned daytime load) so a sunny/low-load day leaves
        headroom for solar to fill the pack for free, while a winter/high-load
        day (≈ zero surplus) charges to the ceiling overnight. No forecast →
        charge to the ceiling to be safe.

        The coming solar day is resolved by `_overnight_solar_kwh` from the
        morning-peak onset, so the post-midnight part of the window reads
        today's forecast rather than tomorrow's.
        """
        min_reserve = self._opts[OPT_GRID_CHARGE_MIN_RESERVE_SOC]
        ceiling = self._opts[OPT_GRID_CHARGE_MAX_SOC]

        morning_kwh = self._learner.morning_kwh(DEFAULT_SEED_MORNING_KWH)
        daytime_kwh = self._learner.daytime_kwh(DEFAULT_SEED_DAYTIME_KWH)
        reserve = self._backup_reserve_soc()
        floor = max(
            min_reserve, min(ceiling, reserve + self._kwh_to_soc(morning_kwh)),
        )

        solar_kwh, solar_day = self._overnight_solar_kwh(morning_onset)
        if solar_kwh is None:
            cap = ceiling
        else:
            surplus_kwh = max(0.0, solar_kwh - daytime_kwh)
            cap = ceiling - self._kwh_to_soc(surplus_kwh)

        clamped = round(max(floor, min(ceiling, cap)), 1)
        _LOGGER.debug(
            "Overnight target %.1f%% (floor %.1f%% from morning %.1f kWh; "
            "ceiling %.0f%%; %s solar %s − daytime %.1f kWh)",
            clamped, floor, morning_kwh, ceiling, solar_day,
            f"{solar_kwh:.1f}" if solar_kwh is not None else "n/a", daytime_kwh,
        )
        return clamped

    def _morning_cover_kwh(self, now: datetime, takeover: datetime) -> float:
        """Energy the house still needs from `now` until solar takes over.

        The learner holds one number for the whole morning band (06–09), so it is
        pro-rated across however much of that band is still ahead of us — at 05:00
        the full morning is still to come, by 08:00 only a third of it is. Any part
        of the cover window that falls outside the learned band (before 06:00, or
        after 09:00 if the takeover hour is pushed out) is priced at the load the
        house is drawing right now.

        Finally we never return less than "current load held flat to takeover":
        the learned average is a fortnight's typical morning, and a morning where
        the pumps are running is not typical. Erring high just leaves a bit more
        in the pack.
        """
        if takeover <= now:
            return 0.0

        band_start = now.replace(
            hour=MORNING_BAND[0], minute=0, second=0, microsecond=0,
        )
        band_end = now.replace(
            hour=MORNING_BAND[1], minute=0, second=0, microsecond=0,
        )
        band_hours = MORNING_BAND[1] - MORNING_BAND[0]

        overlap_start = max(now, band_start)
        overlap_end = min(takeover, band_end)
        overlap_hours = max(
            0.0, (overlap_end - overlap_start).total_seconds() / 3600,
        )
        total_hours = (takeover - now).total_seconds() / 3600
        outside_hours = max(0.0, total_hours - overlap_hours)
        load_kw = self._get_combined_load_kw() or 0.0

        learned_kwh = self._learner.morning_kwh(DEFAULT_SEED_MORNING_KWH)
        modelled = (
            learned_kwh * (overlap_hours / band_hours) + outside_hours * load_kw
        )
        return max(modelled, total_hours * load_kw)

    def _compute_morning_export_floor(self, now: datetime | None = None) -> float:
        """The SOC MORNING_EXPORT sells down to — never any lower.

        Two independent floors, whichever is higher:

        1. **Morning cover** — the ESS backup reserve plus the energy still needed
           to carry the house to solar takeover (× a safety margin). This is the
           "don't end up importing at the morning peak" guarantee.
        2. **Evening refill** — the evening target minus what the *coming day's*
           solar can realistically put back (today's Solcast − the learned daytime
           load). Selling below this means the pack can't refill from sun alone
           and the evening peak gets bought from the grid, which costs more than
           the morning export earned. With no Solcast reading we assume no refill
           and hold the whole evening target.

        Clamped up to `grid_charge_min_reserve_soc` — the floor the site never
        deliberately discharges below — and reported by
        `sensor.…morning_export_floor_soc`.
        """
        now = now or dt_util.now()
        takeover_hour = int(self._opts[OPT_MORNING_EXPORT_TAKEOVER_HOUR])
        takeover = now.replace(
            hour=takeover_hour, minute=0, second=0, microsecond=0,
        )

        reserve = self._backup_reserve_soc()
        cover_kwh = self._morning_cover_kwh(now, takeover) * MORNING_EXPORT_RESERVE_MARGIN
        morning_floor = reserve + self._kwh_to_soc(cover_kwh)

        evening_target = self._compute_grid_charge_target()
        solcast_entity = self._solcast_today_entity()
        solar_kwh = (
            self._get_state_float(solcast_entity) if solcast_entity else None
        )
        if solar_kwh is None:
            evening_floor = evening_target
        else:
            refill_kwh = max(
                0.0, solar_kwh - self._learner.daytime_kwh(DEFAULT_SEED_DAYTIME_KWH),
            )
            evening_floor = evening_target - self._kwh_to_soc(refill_kwh)

        min_reserve = self._opts[OPT_GRID_CHARGE_MIN_RESERVE_SOC]
        floor = max(min_reserve, morning_floor, evening_floor)
        clamped = round(min(100.0, floor), 1)
        _LOGGER.debug(
            "Morning export floor %.1f%% (morning cover %.1f%% from %.1f kWh to "
            "%02d:00; evening refill %.1f%% from solar %s − daytime; min reserve "
            "%.0f%%)",
            clamped, morning_floor, cover_kwh, takeover_hour, evening_floor,
            f"{solar_kwh:.1f}" if solar_kwh is not None else "n/a", min_reserve,
        )
        return clamped

    def _check_morning_export_conditions(self, mean_soc: float) -> bool:
        """Whether to sell the pack into a high morning feed-in price this cycle.

        Fires inside the morning window when the live Amber feed-in price is at or
        above the configured threshold and the pack sits above the floor computed
        by `_compute_morning_export_floor`. Never fires while a charge is engaged
        (charging and discharging in the same cycle is nonsense), and never when a
        plant is off-grid — there would be nowhere to export to.
        """
        # A charge that is committed to a peak outranks selling into this one.
        if self._grid_charge_active or self._outage_prep_active:
            return False
        # ...and so does a charge that has *finished* but is still holding the
        # pack at target for a peak that hasn't arrived yet. Between top-ups the
        # hold reads inactive, and without this guard MORNING_EXPORT would sell
        # off the very charge GRID_CHARGE bought to cover the morning peak. Both
        # latches are stamped to their deadline and released once it passes, so
        # this only blocks the pre-peak window. (Only meaningful while GRID_CHARGE
        # is armed — with the mode off the latches are never refreshed.)
        if self.is_mode_enabled(MODE_GRID_CHARGE) and (
            self._grid_charge_hold_until is not None
            or self._grid_charge_forced_until is not None
        ):
            return False

        now = dt_util.now()
        takeover_hour = int(self._opts[OPT_MORNING_EXPORT_TAKEOVER_HOUR])
        if not (MORNING_EXPORT_START_HOUR <= now.hour < takeover_hour):
            return False

        if not self._is_grid_connected():
            return False

        price = self._get_state_float(AMBER_FEED_IN_PRICE)
        if price is None:
            return False
        if price < self._opts[OPT_MORNING_EXPORT_MIN_PRICE]:
            return False

        floor = self._morning_export_floor
        if mean_soc <= floor:
            if self._current_mode == MODE_MORNING_EXPORT:
                _LOGGER.info(
                    "MORNING_EXPORT complete: SOC %.1f%% reached floor %.1f%% "
                    "(feed-in $%.4f/kWh)", mean_soc, floor, price,
                )
            return False

        # Restart band: once stopped at the floor, require a real recovery above
        # it (early solar) before selling again, so SOC hovering on the floor
        # doesn't toggle the mode every cycle.
        if self._current_mode != MODE_MORNING_EXPORT:
            if mean_soc < (floor + MORNING_EXPORT_RESTART_BAND_SOC):
                return False
            _LOGGER.info(
                "MORNING_EXPORT start: feed-in $%.4f/kWh ≥ $%.4f, SOC %.1f%% "
                "above floor %.1f%% — selling down until %02d:00",
                price, self._opts[OPT_MORNING_EXPORT_MIN_PRICE], mean_soc, floor,
                takeover_hour,
            )

        return True

    @staticmethod
    def _next_hour_after(now: datetime, hour: int) -> datetime:
        """The next occurrence of `hour`:00 local time strictly after `now`."""
        cand = now.replace(hour=hour, minute=0, second=0, microsecond=0)
        if cand <= now:
            cand += timedelta(days=1)
        return cand

    @staticmethod
    def _percentile(values: list[float], q: float) -> float:
        """Simple nearest-rank percentile (q in 0..1)."""
        if not values:
            return 0.0
        ordered = sorted(values)
        idx = int(q * (len(ordered) - 1))
        return ordered[idx]

    def _detect_peak_onset(
        self,
        forecasts: list[dict] | None,
        now: datetime,
        band: tuple[int, int],
        fallback_hour: int,
    ) -> tuple[datetime, bool]:
        """Detect the next price-peak onset within a time-of-day `band`.

        Returns (onset_datetime, is_fallback). The onset is the start of the next
        forecast interval — occurring after `now`, with its local hour inside
        `band` — whose price steps above a low-percentile baseline (× factor) or
        is flagged high/spike by Amber, and which is *sustained* (the following
        interval is peak too, so a lone blip doesn't trigger). When no forecast or
        no qualifying peak is found, falls back to the next `fallback_hour`.
        """
        fallback = self._next_hour_after(now, fallback_hour)
        if not forecasts:
            return fallback, True

        parsed: list[tuple[datetime, float, str]] = []
        prices: list[float] = []
        for interval in forecasts:
            start = dt_util.parse_datetime(interval.get("start_time", "") or "")
            if start is None:
                continue
            try:
                price = float(interval.get("per_kwh"))
            except (TypeError, ValueError):
                continue
            start = dt_util.as_local(start)
            desc = str(interval.get("descriptor", "")).lower()
            parsed.append((start, price, desc))
            prices.append(price)

        if not parsed:
            return fallback, True

        parsed.sort(key=lambda x: x[0])
        baseline = self._percentile(prices, PEAK_DETECT_BASELINE_PCTL)
        threshold = baseline * PEAK_DETECT_FACTOR
        band_start, band_end = band

        def is_peak(price: float, desc: str) -> bool:
            return price >= threshold or desc in ("high", "spike", "extremehigh")

        n = len(parsed)
        for i, (start, price, desc) in enumerate(parsed):
            if start <= now:
                continue
            if not (band_start <= start.hour < band_end):
                continue
            if not is_peak(price, desc):
                continue
            # Must be the START of a peak run — the previous interval is not peak.
            # This stops a mid-peak interval being read as a fresh onset (which
            # would make the charger think a new peak is 30 min away and charge
            # right through the peak we're already in).
            if i == 0 or is_peak(parsed[i - 1][1], parsed[i - 1][2]):
                continue
            # Sustained: require the next interval to be peak too (unless last),
            # so a lone one-interval price blip doesn't count as a peak.
            if i + 1 < n:
                _, next_price, next_desc = parsed[i + 1]
                if not is_peak(next_price, next_desc):
                    continue
            _LOGGER.debug(
                "Peak onset detected %s @ $%.4f/kWh (baseline $%.4f × %.1f = $%.4f)",
                start.strftime("%a %H:%M"), price, baseline, PEAK_DETECT_FACTOR, threshold,
            )
            return start, False

        return fallback, True

    def _resolve_charge_phase(
        self, now: datetime, morning_onset: datetime, evening_onset: datetime,
    ) -> tuple[str | None, datetime | None]:
        """Which pre-peak charge window (if any) `now` falls in, and its deadline.

        - Daytime window: [09:00 on the evening peak's day, evening_onset).
        - Overnight window: [22:00 the evening before the morning peak, morning_onset).
        Returns (None, None) when `now` is inside a peak period or between windows.
        """
        daytime_start = evening_onset.replace(
            hour=GRID_CHARGE_DAYTIME_START_HOUR, minute=0, second=0, microsecond=0,
        )
        if daytime_start <= now < evening_onset:
            return "daytime", evening_onset

        overnight_start = morning_onset.replace(
            hour=GRID_CHARGE_OVERNIGHT_START_HOUR, minute=0, second=0, microsecond=0,
        ) - timedelta(days=1)
        if overnight_start <= now < morning_onset:
            return "overnight", morning_onset

        return None, None

    def _clear_charge_latches(self) -> None:
        """Drop both GRID_CHARGE latches (charge window over or not applicable)."""
        self._grid_charge_forced_until = None
        self._grid_charge_hold_until = None

    def _expire_charge_latches(self, now: datetime, deadline: datetime) -> None:
        """Expire latches that belong to a past deadline or a different one.

        Each latch is stamped with the deadline it was set for, so the moment the
        charge phase rolls over to the next peak (or its deadline passes) the
        latch releases rather than pinning the new phase on. Detected onsets
        jitter by an interval or two as the forecast refreshes, so only a shift
        bigger than `GRID_CHARGE_LATCH_TOLERANCE` counts as a different peak.
        """
        for attr in ("_grid_charge_forced_until", "_grid_charge_hold_until"):
            latched = getattr(self, attr)
            if latched is None:
                continue
            moved = abs((deadline - latched).total_seconds())
            if now >= latched or moved > GRID_CHARGE_LATCH_TOLERANCE.total_seconds():
                setattr(self, attr, None)
            elif moved:
                # Same peak, refined time — track it so the latch expires with it.
                setattr(self, attr, deadline)

    async def _async_evaluate_grid_charge(self, mean_soc: float) -> bool:
        """Evaluate whether GRID_CHARGE should be active this cycle.

        Two phases, each charging toward its target by the *detected* onset of the
        next price peak (not a fixed clock hour):
        - Overnight: charge toward the overnight cap by the morning-peak onset.
        - Daytime: let solar charge first, top up toward the evening target by the
          evening-peak onset (which shifts later in summer as the tariff peak does).
        Outside both pre-peak windows (i.e. during a peak) GRID_CHARGE is inactive.
        """
        charge_rate_kw = self._opts[OPT_GRID_CHARGE_RATE_KW]
        capacity_kwh = 2 * self.config_entry.data.get(CONF_CAPACITY_KWH, 24.5)
        now = dt_util.now()

        forecasts = await self._async_fetch_amber_forecasts()

        morning_onset, _m_fb = self._detect_peak_onset(
            forecasts, now, MORNING_PEAK_BAND, GRID_CHARGE_MORNING_DEADLINE_HOUR,
        )
        evening_onset, _e_fb = self._detect_peak_onset(
            forecasts, now, EVENING_PEAK_BAND, FALLBACK_EVENING_PEAK_HOUR,
        )
        self._next_morning_peak = morning_onset
        self._next_evening_peak = evening_onset

        phase, deadline = self._resolve_charge_phase(now, morning_onset, evening_onset)
        if phase == "overnight":
            target_soc = self._compute_overnight_target(morning_onset)
        elif phase == "daytime":
            target_soc = self._compute_grid_charge_target()
        else:
            # Inside a peak period / between windows — don't charge. Keep the
            # exposed target sensor meaningful while idle.
            self._grid_charge_target = self._compute_grid_charge_target()
            self._clear_charge_latches()
            return False

        self._grid_charge_target = target_soc
        # Latches belong to one deadline; a new phase starts clean.
        self._expire_charge_latches(now, deadline)

        # Top-up hold: once target is met we stay latched to the deadline and
        # keep topping the pack back up as household load nibbles it, so it meets
        # the peak *at* target instead of coasting down for the rest of the
        # window (86.5% → 80% between 05:50 and 06:35 on 2026-08-09). A small
        # deadband keeps that to a top-up every several minutes, not every cycle.
        if mean_soc >= target_soc:
            if self._grid_charge_hold_until is None:
                _LOGGER.info(
                    "GRID_CHARGE target met (%s): SOC %.1f%% >= %.1f%% — holding "
                    "top-up until %s",
                    phase, mean_soc, target_soc, deadline.strftime("%a %H:%M"),
                )
            self._grid_charge_hold_until = deadline
            self._grid_charge_forced_until = None
            return False

        if self._grid_charge_hold_until is not None:
            # In the hold: charge back to target whenever we sag a band below it.
            if mean_soc < (target_soc - GRID_CHARGE_TOPUP_BAND_SOC):
                _LOGGER.debug(
                    "GRID_CHARGE top-up (%s): SOC %.1f%% sagged below target %.1f%%",
                    phase, mean_soc, target_soc,
                )
                return True
            # Within the deadband — keep charging only if already doing so, so a
            # top-up runs all the way back to target instead of stopping short.
            return self._current_mode == MODE_GRID_CHARGE

        # Hysteresis: don't start until a configurable band below target. A wider
        # band stops the mode re-triggering every cycle as load nibbles the pack
        # just under target.
        hysteresis = self._opts[OPT_GRID_CHARGE_HYSTERESIS_SOC]
        if self._current_mode != MODE_GRID_CHARGE:
            if mean_soc >= (target_soc - hysteresis):
                return False

        soc_deficit = max(0.0, target_soc - mean_soc)
        deficit_kwh = (soc_deficit / 100.0) * capacity_kwh
        # Book the window with a safety margin: the rate estimate is imperfect and
        # load can rise mid-charge, and overshooting the deadline is far more
        # expensive than starting a little early.
        required_hours = (
            deficit_kwh / self._effective_charge_rate_kw(charge_rate_kw)
        ) * GRID_CHARGE_TIME_MARGIN
        if required_hours <= 0:
            return False

        hours_remaining = (deadline - now).total_seconds() / 3600
        if hours_remaining <= 0:
            self._clear_charge_latches()
            return False

        # Forced charge: not enough cheap time left before the peak to be
        # selective. Latched to the deadline — the ratio flickers false as SOC
        # climbs and required_hours shrinks, which chattered the mode on/off ~40
        # times overnight before the latch (2026-08-09).
        if self._grid_charge_forced_until is not None:
            return True
        if hours_remaining < required_hours * GRID_CHARGE_FORCE_FACTOR:
            _LOGGER.info(
                "GRID_CHARGE forced (%s): %.2fh to peak %s < %.2fh required × %.1f "
                "(rate %.1f kW)",
                phase, hours_remaining, deadline.strftime("%a %H:%M"), required_hours,
                GRID_CHARGE_FORCE_FACTOR,
                self._effective_charge_rate_kw(charge_rate_kw),
            )
            self._grid_charge_forced_until = deadline
            return True

        # No forecast → can't select cheap intervals; only the forced path above
        # (which needs none) can act. Stay idle rather than charge blindly.
        if not forecasts:
            return False

        selected = self._select_cheapest_charge_window(forecasts, required_hours, deadline)
        if not selected:
            _LOGGER.debug(
                "GRID_CHARGE (%s): no eligible intervals before peak %s",
                phase, deadline.strftime("%a %H:%M"),
            )
            return False

        # Check if current time falls in a selected interval
        for interval in forecasts:
            try:
                start_str = interval.get("start_time", "")
                end_str = interval.get("end_time", "")
                start_dt = dt_util.as_local(dt_util.parse_datetime(start_str))
                end_dt = dt_util.as_local(dt_util.parse_datetime(end_str))
                if start_dt is None or end_dt is None:
                    continue
                if start_dt <= now < end_dt:
                    if start_str in selected:
                        _LOGGER.info(
                            "GRID_CHARGE active: $%.4f/kWh interval in cheapest window",
                            interval.get("per_kwh", 0),
                        )
                        return True
                    _LOGGER.debug(
                        "GRID_CHARGE inactive: $%.4f/kWh interval not in cheapest window",
                        interval.get("per_kwh", 0),
                    )
                    return False
            except (ValueError, TypeError, AttributeError):
                continue

        return False

    def _select_cheapest_intervals_in_window(
        self,
        forecasts: list[dict],
        required_hours: float,
        window_start: datetime,
        window_end: datetime,
    ) -> set[str]:
        """Pick cheapest forecast intervals fully inside [window_start, window_end]."""
        eligible = []
        for interval in forecasts:
            try:
                start_str = interval.get("start_time", "")
                end_str = interval.get("end_time", "")
                if not start_str or not end_str:
                    continue
                start_dt = dt_util.as_local(dt_util.parse_datetime(start_str))
                end_dt = dt_util.as_local(dt_util.parse_datetime(end_str))
                if start_dt is None or end_dt is None:
                    continue
                if start_dt >= window_start and end_dt <= window_end:
                    eligible.append({
                        "start_time": start_str,
                        "per_kwh": float(interval.get("per_kwh", 999)),
                        "duration_hours": (end_dt - start_dt).total_seconds() / 3600,
                    })
            except (ValueError, TypeError, KeyError):
                continue

        if not eligible:
            return set()

        eligible.sort(key=lambda x: x["per_kwh"])
        selected: set[str] = set()
        hours_covered = 0.0
        for interval in eligible:
            if hours_covered >= required_hours:
                break
            selected.add(interval["start_time"])
            hours_covered += interval["duration_hours"]
        return selected

    async def _async_evaluate_outage_prep(self, mean_soc: float) -> bool:
        """Evaluate whether OUTAGE_PREP should be active this cycle.

        Charge window runs from OUTAGE_PREP_START_HOUR on the day BEFORE the
        configured outage date through OUTAGE_PREP_END_HOUR on the outage day.
        Selects cheapest Amber intervals to cover the required charge, or
        forces charging if not enough time remains.
        """
        date_str = self._opts.get(OPT_OUTAGE_DATE, "")
        if not date_str:
            return False
        try:
            outage_date = date.fromisoformat(date_str)
        except ValueError:
            _LOGGER.warning("OUTAGE_PREP: invalid date %r in options", date_str)
            return False

        now = dt_util.now()
        tz = now.tzinfo
        window_start = datetime.combine(
            outage_date - timedelta(days=1),
            time(OUTAGE_PREP_START_HOUR, 0),
            tzinfo=tz,
        )
        window_end = datetime.combine(
            outage_date, time(OUTAGE_PREP_END_HOUR, 0), tzinfo=tz,
        )

        if now < window_start or now >= window_end:
            return False

        target_soc = self._opts[OPT_OUTAGE_TARGET_SOC]

        # Hysteresis: stop at target, 1% buffer to start
        if self._current_mode == MODE_OUTAGE_PREP:
            if mean_soc >= target_soc:
                _LOGGER.info(
                    "OUTAGE_PREP stop: SOC %.1f%% >= target %.1f%%",
                    mean_soc, target_soc,
                )
                return False
        else:
            if mean_soc >= (target_soc - 1.0):
                return False

        charge_rate_kw = self._opts[OPT_GRID_CHARGE_RATE_KW]
        capacity_kwh = 2 * self.config_entry.data.get(CONF_CAPACITY_KWH, 24.5)
        soc_deficit = max(0.0, target_soc - mean_soc)
        deficit_kwh = (soc_deficit / 100.0) * capacity_kwh
        required_hours = (
            deficit_kwh / self._effective_charge_rate_kw(charge_rate_kw)
        ) * GRID_CHARGE_TIME_MARGIN
        if required_hours <= 0:
            return False

        hours_remaining = (window_end - now).total_seconds() / 3600

        if hours_remaining < required_hours * GRID_CHARGE_FORCE_FACTOR:
            _LOGGER.info(
                "OUTAGE_PREP forced: %.2fh remaining < %.2fh required × %.1f",
                hours_remaining, required_hours, GRID_CHARGE_FORCE_FACTOR,
            )
            return True

        forecasts = await self._async_fetch_amber_forecasts()
        if forecasts is None:
            _LOGGER.info("OUTAGE_PREP: no forecasts, charging immediately to be safe")
            return True

        selected = self._select_cheapest_intervals_in_window(
            forecasts, required_hours, window_start, window_end,
        )
        if not selected:
            _LOGGER.debug("OUTAGE_PREP: no eligible intervals in window")
            return False

        for interval in forecasts:
            try:
                start_str = interval.get("start_time", "")
                end_str = interval.get("end_time", "")
                start_dt = dt_util.as_local(dt_util.parse_datetime(start_str))
                end_dt = dt_util.as_local(dt_util.parse_datetime(end_str))
                if start_dt is None or end_dt is None:
                    continue
                if start_dt <= now < end_dt:
                    if start_str in selected:
                        _LOGGER.info(
                            "OUTAGE_PREP active: $%.4f/kWh in cheapest window",
                            interval.get("per_kwh", 0),
                        )
                        return True
                    _LOGGER.debug(
                        "OUTAGE_PREP inactive: $%.4f/kWh not in cheapest window",
                        interval.get("per_kwh", 0),
                    )
                    return False
            except (ValueError, TypeError, AttributeError):
                continue

        return False

    def _is_grid_connected(self) -> bool:
        """Check if both plants are connected to the grid."""
        state_1 = self.hass.states.get(GRID_CONNECTION_1)
        state_2 = self.hass.states.get(GRID_CONNECTION_2)
        if not state_1 or not state_2:
            return False
        if state_1.state in ("unknown", "unavailable") or state_2.state in ("unknown", "unavailable"):
            return False
        return state_1.state in GRID_ON_STATES and state_2.state in GRID_ON_STATES

    def _is_plant_grid_connected(self, k: int) -> bool:
        """Whether one plant (0 or 1) is on grid."""
        state = self.hass.states.get(GRID_CONNECTION_BY_PLANT[k])
        return state is not None and state.state in GRID_ON_STATES

    def _get_combined_pv_kw(self) -> float | None:
        """Read combined PV production from both Sigen plants (kW)."""
        pv_1 = self._get_state_float(PV_POWER_1)
        pv_2 = self._get_state_float(PV_POWER_2)
        if pv_1 is not None and pv_2 is not None:
            return pv_1 + pv_2
        if pv_1 is not None:
            return pv_1
        if pv_2 is not None:
            return pv_2
        return None

    def _get_combined_load_kw(self) -> float | None:
        """Read combined household load from both Sigen plants (kW)."""
        load_1 = self._get_state_float(LOAD_POWER_1)
        load_2 = self._get_state_float(LOAD_POWER_2)
        if load_1 is not None and load_2 is not None:
            return load_1 + load_2
        if load_1 is not None:
            return load_1
        if load_2 is not None:
            return load_2
        return None

    def _effective_charge_rate_kw(self, charge_rate_kw: float) -> float:
        """Net power actually reaching the battery when grid-charging.

        The charge is applied by setting `grid_import_limitation = charge_rate`,
        but on Sigen that caps *total* grid import (household load + battery), and
        Command Charging (PV First) also diverts PV into the pack — so the battery
        fills at roughly `charge_rate + PV − load`, not the full `charge_rate`.
        That model is still only an *upper bound*: the plant may not draw the full
        limit at all (inverter/BMS taper, per-plant caps, a charge_rate set higher
        than the Sigens will actually pull). So once enough live samples exist we
        take the lower of the modelled rate and the *measured* one
        (`_observed_charge_kw`, an EMA of ΔSOC/Δt while charging). Erring low only
        starts the charge earlier; erring high runs the clock out short of target.
        Clamped to a small floor so the estimate stays finite when load transiently
        exceeds the rate.
        """
        pv = self._get_combined_pv_kw() or 0.0
        load = self._get_combined_load_kw() or 0.0
        modelled = charge_rate_kw + pv - load
        if (
            self._observed_charge_kw is not None
            and self._observed_charge_samples >= GRID_CHARGE_RATE_MIN_SAMPLES
        ):
            modelled = min(modelled, self._observed_charge_kw)
        return max(GRID_CHARGE_MIN_EFFECTIVE_KW, modelled)

    def _record_charge_rate_sample(self, mean_soc: float) -> None:
        """Measure the net kW reaching the pack while GRID_CHARGE is applied.

        Called once per cycle. While charging, differentiates mean SOC over wall
        time into kW and folds it into an EMA; outside a charge the sample anchor
        is dropped so the next charge starts from a fresh pair of readings.
        Negative/zero deltas (the pack briefly net-discharging) are skipped rather
        than dragging the estimate below the floor.
        """
        if self._current_mode not in (MODE_GRID_CHARGE, MODE_OUTAGE_PREP):
            self._charge_sample = None
            return

        now = dt_util.now()
        previous = self._charge_sample
        self._charge_sample = (now, mean_soc)
        if previous is None:
            return

        elapsed = (now - previous[0]).total_seconds()
        if not (GRID_CHARGE_RATE_MIN_SAMPLE_S <= elapsed <= GRID_CHARGE_RATE_MAX_SAMPLE_S):
            # Too short to be meaningful, or a gap (restart/dropout) that would
            # smear the rate. Keep the new anchor, discard the interval.
            if elapsed < GRID_CHARGE_RATE_MIN_SAMPLE_S:
                self._charge_sample = previous
            return

        capacity_kwh = 2 * self.config_entry.data.get(CONF_CAPACITY_KWH, 24.5)
        gained_kwh = ((mean_soc - previous[1]) / 100.0) * capacity_kwh
        if gained_kwh <= 0:
            return

        observed_kw = gained_kwh / (elapsed / 3600)
        if self._observed_charge_kw is None:
            self._observed_charge_kw = observed_kw
        else:
            self._observed_charge_kw = (
                GRID_CHARGE_RATE_EMA_ALPHA * observed_kw
                + (1 - GRID_CHARGE_RATE_EMA_ALPHA) * self._observed_charge_kw
            )
        self._observed_charge_samples += 1
        _LOGGER.debug(
            "Charge rate sample: %.2f kW over %.0f s → EMA %.2f kW (%d samples)",
            observed_kw, elapsed, self._observed_charge_kw,
            self._observed_charge_samples,
        )

    # ------------------------------------------------------------ planner ----

    def _planner_params(self) -> plan_mod.Params:
        """Plant limits and money settings for the planner, from live options."""
        capacity = 2 * self.config_entry.data.get(CONF_CAPACITY_KWH, 24.5)
        pct = capacity / 100.0
        backup = self._backup_reserve_soc()
        min_reserve = self._opts[OPT_GRID_CHARGE_MIN_RESERVE_SOC]
        return plan_mod.Params(
            capacity_kwh=capacity,
            backup_kwh=backup * pct,
            export_floor_kwh=max(backup, min_reserve) * pct,
            grid_max_kwh=self._opts[OPT_GRID_CHARGE_MAX_SOC] * pct,
            grid_charge_kw=self._opts[OPT_GRID_CHARGE_RATE_KW],
            batt_charge_kw=PLANNER_BATT_CHARGE_KW,
            batt_discharge_kw=PLANNER_BATT_DISCHARGE_KW,
            export_kw=self._opts[OPT_PLANNER_EXPORT_KW],
            import_kw=2 * DEFAULT_MAX_GRID_LIMIT,
            eff_charge=PLANNER_EFFICIENCY,
            eff_discharge=PLANNER_EFFICIENCY,
            wear=self._opts[OPT_PLANNER_WEAR_COST],
        )

    def _solcast_pv_map(self) -> dict[datetime, float]:
        """Solcast half-hour forecast (avg kW) keyed by UTC period start, from
        the today + tomorrow sensors' `detailedForecast` attribute."""
        out: dict[datetime, float] = {}
        for ent in (
            self._solcast_today_entity(),
            self.config_entry.data.get(CONF_SOLCAST_TOMORROW),
        ):
            state = self.hass.states.get(ent) if ent else None
            if state is None:
                continue
            for row in state.attributes.get("detailedForecast") or []:
                try:
                    start = row["period_start"]
                    if isinstance(start, str):
                        start = datetime.fromisoformat(start)
                    out[dt_util.as_utc(start)] = float(row["pv_estimate"])
                except (KeyError, TypeError, ValueError):
                    continue
        return out

    def _load_profile_fn(self):
        """Callable: UTC half-hour start → learned kWh for that half-hour."""
        profile = self._learner.slot_profile(
            {
                "morning": DEFAULT_SEED_MORNING_KWH,
                "daytime": DEFAULT_SEED_DAYTIME_KWH,
                "evening": DEFAULT_SEED_EVENING_KWH,
            },
            PLANNER_NIGHT_SEED_KW,
        )

        def load_at(when: datetime) -> float:
            local = dt_util.as_local(when)
            return profile[local.hour * 2 + (1 if local.minute >= 30 else 0)]

        return load_at

    def _plant_socs(self) -> list[float | None]:
        config = self.config_entry.data
        return [
            self._get_state_float(config[CONF_SOC_1]),
            self._get_state_float(config[CONF_SOC_2]),
        ]

    def _plant_params(self, k: int) -> plan_mod.Params:
        """One plant + phase as its own system: own 24.5 kWh pack and reserve,
        half the site's charge / export allowance (each plant has its own
        ~7 kW export ceiling), its own inverter limits."""
        config = self.config_entry.data
        capacity = config.get(CONF_CAPACITY_KWH, 24.5)
        pct = capacity / 100.0
        backup = self._get_state_float(
            config[CONF_BACKUP_SOC_1 if k == 0 else CONF_BACKUP_SOC_2]
        )
        if backup is None:
            backup = self._backup_reserve_soc()
        min_reserve = self._opts[OPT_GRID_CHARGE_MIN_RESERVE_SOC]
        return plan_mod.Params(
            capacity_kwh=capacity,
            backup_kwh=backup * pct,
            export_floor_kwh=max(backup, min_reserve) * pct,
            grid_max_kwh=self._opts[OPT_GRID_CHARGE_MAX_SOC] * pct,
            grid_charge_kw=min(DEFAULT_MAX_GRID_LIMIT, self._opts[OPT_GRID_CHARGE_RATE_KW] / 2),
            batt_charge_kw=PLANNER_BATT_CHARGE_KW / 2,
            batt_discharge_kw=PLANNER_BATT_DISCHARGE_KW / 2,
            export_kw=min(DEFAULT_MAX_GRID_LIMIT, self._opts[OPT_PLANNER_EXPORT_KW] / 2),
            import_kw=DEFAULT_MAX_GRID_LIMIT,
            eff_charge=PLANNER_EFFICIENCY,
            eff_discharge=PLANNER_EFFICIENCY,
            wear=self._opts[OPT_PLANNER_WEAR_COST],
            step_pct=PLANT_STEP_PCT,
        )

    def _plant_inputs(self, pv_map: dict[datetime, float]) -> list[plan_mod.PlantInputs]:
        """Per-plant planner inputs: own learned load profile, Solcast × own
        learned PV share, live load/PV of that plant. Until a day is learned:
        the site profile and an even split."""
        profiles = self._plant_learner.profiles()
        if profiles is not None:
            loads = profiles["load"]
            share_1 = profiles["share"]
        else:
            site = self._learner.slot_profile(
                {
                    "morning": DEFAULT_SEED_MORNING_KWH,
                    "daytime": DEFAULT_SEED_DAYTIME_KWH,
                    "evening": DEFAULT_SEED_EVENING_KWH,
                },
                PLANNER_NIGHT_SEED_KW,
            )
            loads = [[v / 2 for v in site], [v / 2 for v in site]]
            share_1 = [0.5] * 48
        live = [
            (self._get_state_float(LOAD_POWER_1), self._get_state_float(PV_POWER_1)),
            (self._get_state_float(LOAD_POWER_2), self._get_state_float(PV_POWER_2)),
        ]

        def _slot(when: datetime) -> int:
            local = dt_util.as_local(when)
            return local.hour * 2 + (1 if local.minute >= 30 else 0)

        def make(k: int) -> plan_mod.PlantInputs:
            load = loads[k]
            share = share_1 if k == 0 else [1.0 - v for v in share_1]

            def load_at(when: datetime) -> float:
                return load[_slot(when)]

            def pv_at(when: datetime) -> float | None:
                total = pv_map.get(when)
                return None if total is None else total * share[_slot(when)]

            return plan_mod.PlantInputs(
                soc_pct=0.0, params=self._plant_params(k),
                load_kwh_at=load_at, pv_kw_at=pv_at,
                live_load_kw=live[k][0], live_pv_kw=live[k][1],
            )

        return [make(0), make(1)]

    async def _async_update_plan(self, mean_soc: float) -> None:
        """Re-plan every PLANNER_INTERVAL_S (and on start). Runs whether or not
        the PLAN_* modes are on, so the plan can be watched in shadow first."""
        now = dt_util.now()
        if (
            self._plan_time is not None
            and (now - self._plan_time).total_seconds() < PLANNER_INTERVAL_S
        ):
            return
        self._plan_time = now
        general = await self._async_fetch_amber_forecasts("general")
        feed_in = await self._async_fetch_amber_forecasts("feed_in")
        if not general or not feed_in:
            self._plan_status = self._plant_plan_status = "no forecast"
            self._plan = self._plan_cautious = None
            self._plant_plans = None
            return

        pv_map = self._solcast_pv_map()
        load_at = self._load_profile_fn()
        params = self._planner_params()
        evening_floor = self._opts[OPT_PLANNER_EVENING_FLOOR]
        live_pv = self._get_combined_pv_kw()
        live_load = self._get_combined_load_kw()
        live_import = self._get_state_float(AMBER_GENERAL_PRICE)
        live_feed = self._get_state_float(AMBER_FEED_IN_PRICE)
        tz = getattr(
            dt_util, "get_default_time_zone", lambda: dt_util.DEFAULT_TIME_ZONE,
        )()

        def _work():
            slots = plan_mod.build_slots(
                general, feed_in, now,
                pv_kw_at=lambda t: pv_map.get(t),
                load_kwh_at=load_at,
                live_pv_kw=live_pv, live_load_kw=live_load,
                live_import=live_import, live_feed_in=live_feed,
            )
            if evening_floor:
                plan_mod.apply_evening_floor(
                    slots, reserve_kwh=params.export_floor_kwh,
                    load_kwh_at=load_at, tz=tz,
                    floor_from_hour=PLANNER_FLOOR_FROM_HOUR,
                    evening_start_hour=EVENING_BAND[0],
                    evening_end_hour=EVENING_BAND[1],
                )
            return (
                plan_mod.solve(slots, mean_soc, params, now=now),
                plan_mod.solve(slots, mean_soc, params, cautious=True, now=now),
            )

        plant_inputs = self._plant_inputs(pv_map)
        socs = self._plant_socs()

        def _work_plants():
            for pl, soc in zip(plant_inputs, socs):
                pl.soc_pct = soc
            return plan_mod.plan_plants(
                general, feed_in, now, plant_inputs,
                live_import=live_import, live_feed_in=live_feed,
                evening_floor=evening_floor, tz=tz,
                floor_from_hour=PLANNER_FLOOR_FROM_HOUR,
                evening_start_hour=EVENING_BAND[0],
                evening_end_hour=EVENING_BAND[1],
            )

        # Per-plant plans first, on their own: a fault here must not stop the
        # pooled plan (which runs the batteries while per-phase is off).
        if None in socs:
            self._plant_plans = None
            self._plant_plan_status = "no SOC"
        else:
            try:
                plant_plans = await self.hass.async_add_executor_job(_work_plants)
            except Exception as err:  # noqa: BLE001
                _LOGGER.warning("Per-plant planner failed: %s", err)
                self._plant_plans = None
                self._plant_plan_status = "error"
            else:
                if all(pp.plan.slots for pp in plant_plans):
                    self._plant_plans = plant_plans
                    self._plant_plan_status = (
                        "ok" if self._plant_learner.days else "ok (seed profiles)"
                    )
                    if not pv_map:
                        self._plant_plan_status += " (no solar forecast)"
                else:
                    self._plant_plans = None
                    self._plant_plan_status = "no forecast"

        try:
            plan, cautious = await self.hass.async_add_executor_job(_work)
        except Exception as err:  # noqa: BLE001 — never let the planner stop Sentinel
            _LOGGER.warning("Planner failed: %s", err)
            self._plan_status = "error"
            self._plan = self._plan_cautious = None
            return
        if not plan.slots:
            self._plan_status = "no forecast"
            self._plan = self._plan_cautious = None
            return
        self._plan, self._plan_cautious = plan, cautious
        self._plan_status = "ok" if pv_map else "ok (no solar forecast)"
        first = plan.slots[0]
        _LOGGER.debug(
            "Plan: %d slots to %s, gain $%.2f; now %s → %.1f%% (sell ≥ %.2f, "
            "buy ≤ %.2f); cautious now %s",
            len(plan.slots), plan.slots[-1].end.isoformat(), plan.gain,
            first.action, first.soc_end, first.sell_min, first.buy_max,
            cautious.slots[0].action if cautious.slots else "-",
        )

    def _evaluate_plan(self, mean_soc: float) -> None:
        """Decide this cycle's PLAN_CHARGE / PLAN_EXPORT from the current slot
        and the *live* prices. Computed even when the modes are off, so the
        shadow sensors show what the planner would be doing right now."""
        self._plan_charge_active = False
        self._plan_export_active = False
        self._plan_rate_kw = 0.0
        if self._plan is None or self._plan_cautious is None:
            return
        now = dt_util.now()
        slot = self._plan.slot_at(now)
        cslot = self._plan_cautious.slot_at(now)
        if slot is None:
            return
        live_feed = self._get_state_float(AMBER_FEED_IN_PRICE)
        live_import = self._get_state_float(AMBER_GENERAL_PRICE)
        on_grid = self._is_grid_connected()

        # Sell: the predicted plan says export, and the live feed-in clears
        # the slot's break-even. Battery exports also stop at the floor.
        if (
            slot.action == plan_mod.ACTION_EXPORT
            and on_grid
            and live_feed is not None
            and live_feed >= slot.sell_min
        ):
            floor = self._kwh_to_soc(self._planner_params().export_floor_kwh)
            draining = slot.soc_end < slot.soc_start
            if not draining or (
                _cautious_agrees(cslot)
                and mean_soc > max(floor, slot.soc_end - 1.0)
            ):
                hours = max(1e-6, (slot.end - slot.start).total_seconds() / 3600)
                rate = -slot.grid_kwh / hours
                self._plan_export_active = True
                self._plan_rate_kw = self._quantise_rate(
                    rate, self._opts[OPT_PLANNER_EXPORT_KW],
                )
                return

        # Buy: only when the cautious plan (feed-in at the low band) also
        # wants to charge, and the live import is at or under its limit.
        if (
            cslot is not None
            and cslot.action == plan_mod.ACTION_CHARGE
            and on_grid
            and live_import is not None
            and live_import <= cslot.buy_max
            and mean_soc < self._opts[OPT_GRID_CHARGE_MAX_SOC]
        ):
            hours = max(1e-6, (cslot.end - cslot.start).total_seconds() / 3600)
            rate = max(0.0, cslot.grid_kwh) / hours + PLANNER_RATE_MARGIN_KW
            self._plan_charge_active = True
            self._plan_rate_kw = self._quantise_rate(
                rate, self._opts[OPT_GRID_CHARGE_RATE_KW],
            )

    def _evaluate_plant_plans(self) -> None:
        """Decide this cycle's action for each plant from its own plan and the
        live prices: EXPORT, CHARGE or SELF, with a per-plant setpoint. Runs
        every cycle (shadow) so both plants' decisions are visible.

        Selling: the slot says EXPORT, live feed-in clears sell_min, and — below
        a full pack — the lean "spare" plan agrees, so a sale survives a high
        load / low sun guess. Then the hold: a plant keeps its action for
        PLANT_HOLD_S unless a hard reason ends it (see `_hard_stop`)."""
        fresh = [_idle_decision(), _idle_decision()]
        if not self._plant_plans:
            self._plant_decisions = fresh
            self._plant_held = [(plan_mod.ACTION_SELF, None)] * 2
            return
        now = dt_util.now()
        live_feed = self._get_state_float(AMBER_FEED_IN_PRICE)
        live_import = self._get_state_float(AMBER_GENERAL_PRICE)
        socs = self._plant_socs()
        out = []
        for k, pp in enumerate(self._plant_plans):
            slot = pp.plan.slot_at(now)
            cslot = pp.cautious.slot_at(now)
            sslot = pp.spare.slot_at(now) if pp.spare is not None else cslot
            soc = socs[k]
            params = self._plant_params(k)
            on_grid = self._is_plant_grid_connected(k)
            floor = params.export_floor_kwh / params.capacity_kwh * 100
            held, since = self._plant_held[k]
            decision = _idle_decision()
            decision["detail"] = {
                "slot_action": slot.action if slot else None,
                "slot_target_soc": slot.soc_end if slot else None,
                "sell_min": slot.sell_min if slot else None,
                "cautious_action": cslot.action if cslot else None,
                "spare_action": sslot.action if sslot else None,
                "buy_max": cslot.buy_max if cslot else None,
            }
            if slot is not None and soc is not None:
                # Already selling: let the live price wobble a little first.
                sell_gate = slot.sell_min - (
                    PLANT_SELL_HYSTERESIS if held == plan_mod.ACTION_EXPORT else 0.0
                )
                if (
                    slot.action == plan_mod.ACTION_EXPORT
                    and on_grid
                    and live_feed is not None
                    and live_feed >= sell_gate
                ):
                    draining = slot.soc_end < slot.soc_start
                    spare_ok = soc >= PLANT_FULL_SOC or _cautious_agrees(sslot)
                    if spare_ok and (
                        not draining or soc > max(floor, slot.soc_end - 1.0)
                    ):
                        hours = max(1e-6, (slot.end - slot.start).total_seconds() / 3600)
                        decision["action"] = plan_mod.ACTION_EXPORT
                        decision["rate_kw"] = self._quantise_rate(
                            -slot.grid_kwh / hours, params.export_kw,
                        )
                if (
                    decision["action"] == plan_mod.ACTION_SELF
                    and cslot is not None
                    and cslot.action == plan_mod.ACTION_CHARGE
                    and on_grid
                    and live_import is not None
                    and live_import <= cslot.buy_max
                    and soc < self._opts[OPT_GRID_CHARGE_MAX_SOC]
                ):
                    hours = max(1e-6, (cslot.end - cslot.start).total_seconds() / 3600)
                    decision["action"] = plan_mod.ACTION_CHARGE
                    decision["rate_kw"] = self._quantise_rate(
                        max(0.0, cslot.grid_kwh) / hours + PLANNER_RATE_MARGIN_KW,
                        params.grid_charge_kw,
                    )

            # The hold: within PLANT_HOLD_S of the last change, keep doing what
            # we were doing unless a hard reason says stop.
            prev = self._plant_decisions[k] if k < len(self._plant_decisions) else None
            young = since is not None and (now - since).total_seconds() < PLANT_HOLD_S
            if decision["action"] != held and young and not self._hard_stop(
                held, k, soc, floor, live_feed, on_grid,
            ):
                kept = _idle_decision()
                kept["action"] = held
                if held != plan_mod.ACTION_SELF and prev and prev["action"] == held:
                    kept["rate_kw"] = prev["rate_kw"]
                kept["detail"] = {**decision["detail"], "held_until": (
                    since + timedelta(seconds=PLANT_HOLD_S)).isoformat()}
                if held == plan_mod.ACTION_SELF or kept["rate_kw"] > 0:
                    decision = kept
            if decision["action"] != held:
                self._plant_held[k] = (decision["action"], now)
            out.append(decision)
        self._plant_decisions = out

    def _hard_stop(self, held: str, k: int, soc, floor: float,
                   live_feed, on_grid: bool) -> bool:
        """Reasons that end a held action at once. A held SELF only gives way
        to a real price spike — a 15-min wait is fine at 12c, not at $3."""
        if held == plan_mod.ACTION_SELF:
            return live_feed is not None and live_feed >= PLANT_SPIKE_PRICE
        if not on_grid or soc is None:
            return True
        if held == plan_mod.ACTION_EXPORT:
            return live_feed is None or live_feed < PLANT_SELL_STOP_PRICE or soc <= floor
        return soc >= self._opts[OPT_GRID_CHARGE_MAX_SOC]

    @staticmethod
    def _quantise_rate(rate_kw: float, cap_kw: float) -> float:
        """Round a setpoint to 0.5 kW inside [PLANNER_MIN_RATE_KW, cap], so a
        re-plan that moves it by a few watts doesn't cost a Modbus write."""
        rate = max(PLANNER_MIN_RATE_KW, min(cap_kw, rate_kw))
        return round(rate * 2) / 2

    def _plan_data(self) -> dict:
        """Planner values for the sensors (the plan itself rides as attributes)."""
        try:
            return self._plan_data_inner()
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("Planner sensor data failed: %s", err)
            return {"plan_status": "error", "plan_action": None,
                    "plan_gain": None, "plan_slots": [], "plan_detail": {}}

    def _plan_data_inner(self) -> dict:
        plan, cautious = self._plan, self._plan_cautious
        if plan is None:
            return {
                "plan_status": self._plan_status,
                "plan_action": None,
                "plan_gain": None,
                "plan_slots": [],
                "plan_detail": {},
            }
        now = dt_util.now()
        slot = plan.slot_at(now)
        cslot = cautious.slot_at(now) if cautious else None
        if self._plan_export_active:
            action = plan_mod.ACTION_EXPORT
        elif self._plan_charge_active:
            action = plan_mod.ACTION_CHARGE
        else:
            action = plan_mod.ACTION_SELF
        rows = []
        for s, c in zip(
            plan.slots[:PLANNER_PLAN_ATTR_SLOTS],
            (cautious.slots if cautious else plan.slots)[:PLANNER_PLAN_ATTR_SLOTS],
        ):
            rows.append({
                "t": dt_util.as_local(s.start).isoformat(timespec="minutes"),
                "a": s.action,
                "ca": c.action,
                "soc": s.soc_end,
                "self": s.soc_self,
                "grid": s.grid_kwh,
                "imp": s.imp,
                "exp": s.exp,
                "sell": s.sell_min,
                "pv": s.pv_kwh,
                "load": s.load_kwh,
            })
        detail = {
            "made": self._plan_time.isoformat() if self._plan_time else None,
            "until": dt_util.as_local(plan.slots[-1].end).isoformat(),
            "plan_value": round(-plan.cost, 2),
            "self_value": round(-plan.baseline_cost, 2),
            "cautious_gain": round(cautious.gain, 2) if cautious else None,
            "end_value_per_kwh": round(plan.end_value, 3),
            "slot_action": slot.action if slot else None,
            "slot_target_soc": slot.soc_end if slot else None,
            "sell_min": slot.sell_min if slot else None,
            "cautious_action": cslot.action if cslot else None,
            "buy_max": cslot.buy_max if cslot else None,
            "rate_kw": self._plan_rate_kw,
            "live_feed_in": self._get_state_float(AMBER_FEED_IN_PRICE),
            "live_import": self._get_state_float(AMBER_GENERAL_PRICE),
            "evening_floor": self._opts[OPT_PLANNER_EVENING_FLOOR],
            "profile_days": self._learner.profile_days,
        }
        return {
            "plan_status": self._plan_status,
            "plan_action": action,
            "plan_gain": round(plan.gain, 2),
            "plan_slots": rows,
            "plan_detail": detail,
        }

    def _plant_profile_attrs(self) -> dict:
        """Learned per-plant profiles, rounded, for the visibility sensor."""
        prof = self._plant_learner.profiles()
        if prof is None:
            return {}
        load_1, load_2 = prof["load"]
        return {
            "load_1_kwh_per_day": round(sum(load_1), 1),
            "load_2_kwh_per_day": round(sum(load_2), 1),
            "load_1": [round(v, 2) for v in load_1],
            "load_2": [round(v, 2) for v in load_2],
            "pv_share_1": [round(v, 2) for v in prof["share"]],
        }

    def _plant_roles(self) -> dict[str, str]:
        """Entity per role for the per-plant learner (live and backfill)."""
        config = self.config_entry.data
        return {
            "load_1": LOAD_POWER_1, "load_2": LOAD_POWER_2,
            "pv_1": PV_POWER_1, "pv_2": PV_POWER_2,
            "soc_1": config[CONF_SOC_1], "soc_2": config[CONF_SOC_2],
            "limit_1": config[CONF_EXPORT_LIMIT_1],
            "limit_2": config[CONF_EXPORT_LIMIT_2],
            "export_1": config[CONF_EXPORT_POWER_1],
            "export_2": config[CONF_EXPORT_POWER_2],
        }

    def _plant_sample(self):
        """This cycle's reading of both plants for the per-plant learner."""
        held = {
            role: self._get_state_float(entity_id)
            for role, entity_id in self._plant_roles().items()
        }
        return sample_from_values(
            held, DEFAULT_MAX_GRID_LIMIT, PLANT_EXPORT_CEILING_KW,
        )

    def _plant_plan_data(self) -> dict:
        """Per-plant plan values for the sensors."""
        try:
            return self._plant_plan_data_inner()
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("Per-plant plan sensor data failed: %s", err)
            return {"plant_plans": [None, None],
                    "plant_plan_status": "error", "phase_plan_gain": None}

    def _plant_plan_data_inner(self) -> dict:
        plans = self._plant_plans
        out: list[dict | None] = [None, None]
        if plans:
            socs = self._plant_socs()
            for k, pp in enumerate(plans):
                plan, cautious = pp.plan, pp.cautious
                spare = pp.spare or cautious
                decision = self._plant_decisions[k]
                rows = [
                    {
                        "t": dt_util.as_local(s.start).isoformat(timespec="minutes"),
                        "a": s.action, "ca": c.action, "sa": x.action,
                        "soc": s.soc_end,
                        "self": s.soc_self, "grid": s.grid_kwh, "imp": s.imp,
                        "exp": s.exp, "sell": s.sell_min, "pv": s.pv_kwh,
                        "load": s.load_kwh,
                    }
                    for s, c, x in zip(
                        plan.slots[:PLANNER_PLAN_ATTR_SLOTS],
                        cautious.slots[:PLANNER_PLAN_ATTR_SLOTS],
                        spare.slots[:PLANNER_PLAN_ATTR_SLOTS],
                    )
                ]
                out[k] = {
                    "action": decision["action"],
                    "gain": round(plan.gain, 2),
                    "detail": {
                        "soc": socs[k],
                        "made": self._plan_time.isoformat() if self._plan_time else None,
                        "until": dt_util.as_local(plan.slots[-1].end).isoformat(),
                        "plan_value": round(-plan.cost, 2),
                        "self_value": round(-plan.baseline_cost, 2),
                        "cautious_gain": round(cautious.gain, 2),
                        "rate_kw": decision["rate_kw"],
                        **decision["detail"],
                    },
                    "slots": rows,
                }
        gain = (
            round(sum(x["gain"] for x in out), 2) if all(out) else None
        )
        return {
            "plant_plans": out,
            "plant_plan_status": self._plant_plan_status,
            "phase_plan_gain": gain,
        }

    async def async_backfill_learning(self) -> int:
        """Seed the load learner from recorder history and refresh.

        Returns the number of complete days written. Exposed via the
        ``sentinel.backfill_learning`` service so learning can be expedited
        instead of waiting for a fortnight of live accumulation.
        """
        days = await self._learner.async_backfill(
            self.hass, [LOAD_POWER_1, LOAD_POWER_2], dt_util.now(),
        )
        plant_days = await self._plant_learner.async_backfill(
            self.hass, self._plant_roles(), dt_util.now(),
            full_limit_kw=DEFAULT_MAX_GRID_LIMIT,
            ceiling_kw=PLANT_EXPORT_CEILING_KW,
        )
        _LOGGER.info(
            "Backfill: %d days of site load, %d days of per-plant profiles",
            days, plant_days,
        )
        await self.async_request_refresh()
        return days

    async def _apply_mode(self, mode: str) -> None:
        """Apply the specified mode."""
        if mode == MODE_FAILSAFE:
            await self._async_apply_failsafe()
        elif mode == MODE_SPIKE_MISSION:
            return  # the spike mission controller owns the plants
        elif mode == MODE_SOLAR_CURTAIL:
            await self._async_apply_solar_curtail()
        elif mode == MODE_GRID_CHARGE:
            await self._async_apply_grid_charge()
        elif mode == MODE_OUTAGE_PREP:
            await self._async_apply_grid_charge()
        elif mode == MODE_MORNING_EXPORT:
            await self._async_apply_morning_export()
        elif mode in (MODE_PLAN_CHARGE, MODE_PLAN_EXPORT) and self._opts[OPT_PHASE_PLANNING]:
            await self._async_apply_plant_plans()
        elif mode == MODE_PLAN_CHARGE:
            await self._async_apply_grid_charge(self._plan_rate_kw)
        elif mode == MODE_PLAN_EXPORT:
            await self._async_apply_morning_export(self._plan_rate_kw)
        elif mode == MODE_SELF_CONSUMPTION:
            await self._async_apply_self_consumption()
        else:
            await self._async_apply_self_consumption()

    async def _async_apply_failsafe(self) -> None:
        """FAILSAFE: both batteries to Maximum Self Consumption, restore limits."""
        await self._set_both_mode(MODE_MAXIMUM_SELF_CONSUMPTION)
        await self._restore_all_grid_limits()


    async def _async_apply_solar_curtail(self) -> None:
        """SOLAR_CURTAIL: block grid export while keeping self-consumption."""
        config = self.config_entry.data
        await self._set_both_mode(MODE_MAXIMUM_SELF_CONSUMPTION)
        await self._call_service_set_limit(config[CONF_EXPORT_LIMIT_1], 0)
        await self._call_service_set_limit(config[CONF_EXPORT_LIMIT_2], 0)
        await self._call_service_set_limit(config[CONF_IMPORT_LIMIT_1], DEFAULT_MAX_GRID_LIMIT)
        await self._call_service_set_limit(config[CONF_IMPORT_LIMIT_2], DEFAULT_MAX_GRID_LIMIT)

    async def _async_apply_grid_charge(self, rate_kw: float | None = None) -> None:
        """GRID_CHARGE: both batteries Command Charging (PV First) at configured rate.

        Proportionally shifts power toward the lower-SOC battery to naturally
        resolve imbalances during charging, avoiding REBALANCE contention.
        """
        config = self.config_entry.data
        charge_rate_kw = rate_kw or self._opts[OPT_GRID_CHARGE_RATE_KW]

        soc_1 = self._get_state_float(config[CONF_SOC_1])
        soc_2 = self._get_state_float(config[CONF_SOC_2])

        if soc_1 is None or soc_2 is None:
            # Fall back to equal split if SOC unavailable
            per_plant = min(charge_rate_kw / 2, DEFAULT_MAX_GRID_LIMIT)
            rate_1 = rate_2 = per_plant
        else:
            soc_diff = abs(soc_1 - soc_2)
            # Linear shift: equal at 0% diff, up to 100% to lower battery at 100% diff
            share_lower = 0.5 + soc_diff / 200.0
            share_higher = 1.0 - share_lower

            if soc_1 <= soc_2:
                rate_1 = min(charge_rate_kw * share_lower, DEFAULT_MAX_GRID_LIMIT)
                rate_2 = min(charge_rate_kw * share_higher, DEFAULT_MAX_GRID_LIMIT)
            else:
                rate_2 = min(charge_rate_kw * share_lower, DEFAULT_MAX_GRID_LIMIT)
                rate_1 = min(charge_rate_kw * share_higher, DEFAULT_MAX_GRID_LIMIT)

            if soc_diff >= 1.0:
                _LOGGER.debug(
                    "GRID_CHARGE proportional split: SOC %.1f%%/%.1f%% → plant1 %.2fkW plant2 %.2fkW",
                    soc_1, soc_2, rate_1, rate_2,
                )

        await self._set_both_mode(MODE_COMMAND_CHARGING_PV_FIRST)
        await self._call_service_set_limit(config[CONF_IMPORT_LIMIT_1], rate_1)
        await self._call_service_set_limit(config[CONF_IMPORT_LIMIT_2], rate_2)
        await self._call_service_set_limit(config[CONF_EXPORT_LIMIT_1], DEFAULT_MAX_GRID_LIMIT)
        await self._call_service_set_limit(config[CONF_EXPORT_LIMIT_2], DEFAULT_MAX_GRID_LIMIT)

    async def _async_apply_morning_export(self, rate_kw: float | None = None) -> None:
        """MORNING_EXPORT (and pooled PLAN_EXPORT): both packs Command Discharging
        (PV First), the rate shared evenly. (The SOC-equalising split of 4235f85
        is retired: with no net metering each pack is its own system; the
        per-phase planner decides each pack's sale on its own plan.)

        Import limits are left at full: the floor is what keeps us off the grid,
        and clamping import to 0 would only turn an unexpected load spike into a
        brownout instead of a small, deliberate purchase.
        """
        config = self.config_entry.data
        export_rate_kw = rate_kw or self._opts[OPT_MORNING_EXPORT_RATE_KW]
        per_plant = min(export_rate_kw / 2, DEFAULT_MAX_GRID_LIMIT)
        await self._call_service_set_limit(config[CONF_EXPORT_LIMIT_1], per_plant)
        await self._call_service_set_limit(config[CONF_EXPORT_LIMIT_2], per_plant)
        await self._set_both_mode(MODE_COMMAND_DISCHARGING_PV_FIRST)
        await self._call_service_set_limit(config[CONF_IMPORT_LIMIT_1], DEFAULT_MAX_GRID_LIMIT)
        await self._call_service_set_limit(config[CONF_IMPORT_LIMIT_2], DEFAULT_MAX_GRID_LIMIT)

    async def _async_apply_plant_plans(self) -> None:
        """Per-phase PLAN_CHARGE / PLAN_EXPORT: each plant on its own decision.

        CHARGE (if Planner Charging is on) → Command Charging at that plant's
        rate; EXPORT (if Planner Export is on) → Command Discharging, export
        capped at that plant's rate; otherwise that plant self-consumes (export
        0 while Solar Curtail would be active). Limits are written before a
        command mode so a pack never starts at a stale 12 kW."""
        config = self.config_entry.data
        curtail = (
            self.is_mode_enabled(MODE_SOLAR_CURTAIL)
            and self._check_solar_curtail_conditions()
        )
        keys = (
            (CONF_MODE_1, CONF_IMPORT_LIMIT_1, CONF_EXPORT_LIMIT_1),
            (CONF_MODE_2, CONF_IMPORT_LIMIT_2, CONF_EXPORT_LIMIT_2),
        )
        for k, decision in enumerate(self._plant_decisions):
            mode_e, imp_e, exp_e = (config[x] for x in keys[k])
            action, rate = decision["action"], decision["rate_kw"]
            if action == plan_mod.ACTION_CHARGE and self.is_mode_enabled(MODE_PLAN_CHARGE):
                await self._call_service_set_limit(imp_e, min(rate, DEFAULT_MAX_GRID_LIMIT))
                await self._call_service_set_limit(exp_e, DEFAULT_MAX_GRID_LIMIT)
                await self._call_service_set_mode(mode_e, MODE_COMMAND_CHARGING_PV_FIRST)
            elif action == plan_mod.ACTION_EXPORT and self.is_mode_enabled(MODE_PLAN_EXPORT):
                await self._call_service_set_limit(exp_e, min(rate, DEFAULT_MAX_GRID_LIMIT))
                await self._call_service_set_limit(imp_e, DEFAULT_MAX_GRID_LIMIT)
                await self._call_service_set_mode(mode_e, MODE_COMMAND_DISCHARGING_PV_FIRST)
            else:
                await self._call_service_set_mode(mode_e, MODE_MAXIMUM_SELF_CONSUMPTION)
                await self._call_service_set_limit(imp_e, DEFAULT_MAX_GRID_LIMIT)
                await self._call_service_set_limit(
                    exp_e, 0 if curtail else DEFAULT_MAX_GRID_LIMIT,
                )

    async def _async_apply_self_consumption(self) -> None:
        """SELF_CONSUMPTION: both batteries to normal mode, restore limits."""
        await self._set_both_mode(MODE_MAXIMUM_SELF_CONSUMPTION)
        await self._restore_all_grid_limits()

    async def _set_both_mode(self, mode: str) -> None:
        """Set both batteries to the same mode."""
        config = self.config_entry.data
        await self._call_service_set_mode(config[CONF_MODE_1], mode)
        await self._call_service_set_mode(config[CONF_MODE_2], mode)

    async def _restore_all_grid_limits(self) -> None:
        """Restore all grid limits to maximum (12 kW)."""
        config = self.config_entry.data
        limit = DEFAULT_MAX_GRID_LIMIT
        await self._call_service_set_limit(config[CONF_EXPORT_LIMIT_1], limit)
        await self._call_service_set_limit(config[CONF_IMPORT_LIMIT_1], limit)
        await self._call_service_set_limit(config[CONF_EXPORT_LIMIT_2], limit)
        await self._call_service_set_limit(config[CONF_IMPORT_LIMIT_2], limit)

    async def _call_service_set_mode(self, entity_id: str, mode: str) -> None:
        """Set a battery mode via select service.

        Skips the write when the target entity is unavailable (e.g. a plant
        that has dropped off the network) or already in the requested mode.
        Repeatedly writing to an unreachable Sigen gateway hammers its
        single-connection Modbus interface and can knock it further offline,
        so we never issue a write we know will fail or be a no-op.
        """
        if not self._plant_is_reachable_for(entity_id):
            return
        state = self.hass.states.get(entity_id)
        if state is None or state.state in ("unknown", "unavailable"):
            return
        if state.state == mode:
            return
        await self._paced_service_call(
            "select", "select_option",
            {"entity_id": entity_id, "option": mode},
        )

    async def _call_service_set_limit(self, entity_id: str, value: float) -> None:
        """Set a grid limit via number service.

        Skips the write when the target entity is unavailable or already at
        the requested value (within WRITE_TOLERANCE). This stops the FAILSAFE
        re-apply loop from write-storming an offline plant and trims
        steady-state Modbus writes to genuine setpoint changes only.
        """
        if not self._plant_is_reachable_for(entity_id):
            return
        state = self.hass.states.get(entity_id)
        if state is None or state.state in ("unknown", "unavailable"):
            return
        try:
            current = float(state.state)
        except (ValueError, TypeError):
            current = None
        if current is not None and abs(current - value) < WRITE_TOLERANCE:
            return
        await self._paced_service_call(
            "number", "set_value",
            {"entity_id": entity_id, "value": value},
        )

    async def _paced_service_call(
        self, domain: str, service: str, data: dict
    ) -> None:
        """Issue a Modbus-backed service call, paced so the Sigen dongles are
        never hit with a burst of commands.

        The gateways have a single-connection Modbus interface that can be
        knocked offline by too many writes at once. Every actual write to a
        plant routes through here: consecutive writes are spaced by at least
        WRITE_MIN_GAP_SECONDS, and each is awaited to completion (blocking)
        before the next is dispatched, so a multi-control mode change trickles
        out one Modbus transaction at a time instead of all at once.
        """
        gap = WRITE_MIN_GAP_SECONDS - (monotonic() - self._last_write_monotonic)
        if gap > 0:
            await asyncio.sleep(gap)
        try:
            await self.hass.services.async_call(
                domain, service, data, blocking=True,
            )
        finally:
            self._last_write_monotonic = monotonic()

    def _plant_is_reachable_for(self, entity_id: str) -> bool:
        """Whether the plant that owns `entity_id` is currently reachable.

        The Sigen *number* entities (grid limits, backup SOC) keep reporting a
        stale numeric value when their plant drops off the network — unlike the
        sensors/select, which go unavailable. So gating a write on the target
        entity's own availability isn't enough to stop FAILSAFE hammering an
        offline plant. The plant's SOC sensor DOES go unavailable, so we use it
        as the reachability signal for every write to that plant.
        """
        config = self.config_entry.data
        plant2_targets = {
            config[CONF_MODE_2], config[CONF_EXPORT_LIMIT_2],
            config[CONF_IMPORT_LIMIT_2], config[CONF_BACKUP_SOC_2],
        }
        soc_entity = (
            config[CONF_SOC_2] if entity_id in plant2_targets
            else config[CONF_SOC_1]
        )
        soc = self.hass.states.get(soc_entity)
        return soc is not None and soc.state not in ("unknown", "unavailable")

    def _get_state_float(self, entity_id: str) -> float | None:
        """Get a numeric state value."""
        state = self.hass.states.get(entity_id)
        if not state or state.state in ("unknown", "unavailable"):
            return None
        try:
            return float(state.state)
        except (ValueError, TypeError):
            return None

    def _get_state_bool(self, entity_id: str) -> bool | None:
        """Get a boolean state value."""
        state = self.hass.states.get(entity_id)
        if not state or state.state in ("unknown", "unavailable"):
            return None
        return state.state == "on"


def _cautious_agrees(cslot) -> bool:
    """Selling battery energy also needs the cautious plan to say EXPORT.

    A kWh sold that turns out to be needed is bought back at the import
    price (~21-24c overnight) but only earned the feed-in (~11-17c), so a
    load or price miss costs about twice what a right call earns. The
    cautious plan prices feed-in at the low band, so it only agrees when
    the sale still pays with room to spare (seen 17->18 Dec: ~8 kWh sold
    at 17c, ~11 kWh bought back at 22-31c). Solar-only exports skip this.
    """
    return cslot is not None and cslot.action == plan_mod.ACTION_EXPORT


def _idle_decision() -> dict:
    """A plant decision that does nothing (self-consumption)."""
    return {"action": plan_mod.ACTION_SELF, "rate_kw": 0.0, "detail": {}}
