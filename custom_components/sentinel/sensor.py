"""Sensors for Sentinel Energy Manager."""

from datetime import datetime
import logging

from homeassistant.components.sensor import (
    SensorEntity,
    SensorDeviceClass,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import UnitOfPower, UnitOfEnergy, PERCENTAGE
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .const import DOMAIN, SCAN_INTERVAL_SECONDS

_LOGGER = logging.getLogger(__name__)

async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up sensors for Sentinel."""
    coordinator = hass.data[DOMAIN][entry.entry_id]["coordinator"]

    sensors = [
        SentinelActiveModeSensor(coordinator),
        SentinelNetGridPowerSensor(coordinator),
        SentinelNetBatteryPowerSensor(coordinator),
        SentinelMeanBatterySocSensor(coordinator),
        SentinelGridChargeTargetSensor(coordinator),
        SentinelCombinedPvPowerSensor(coordinator),
        SentinelCombinedLoadPowerSensor(coordinator),
        SentinelDailyGridImportSensor(coordinator),
        SentinelDailyGridExportSensor(coordinator),
        SentinelDailyBatteryDischargeSensor(coordinator),
        SentinelDailyBatteryChargeSensor(coordinator),
        SentinelDataSensor(
            coordinator, "overnight_target_soc", "Overnight Target SOC",
            "mdi:weather-night", PERCENTAGE,
        ),
        SentinelDataSensor(
            coordinator, "evening_target_soc", "Evening Target SOC",
            "mdi:weather-sunset", PERCENTAGE,
        ),
        SentinelDataSensor(
            coordinator, "morning_export_floor_soc", "Morning Export Floor SOC",
            "mdi:battery-arrow-down", PERCENTAGE,
        ),
        SentinelDataSensor(
            coordinator, "learned_morning_load", "Learned Morning Load",
            "mdi:weather-sunset-up", UnitOfEnergy.KILO_WATT_HOUR,
        ),
        SentinelDataSensor(
            coordinator, "learned_daytime_load", "Learned Daytime Load",
            "mdi:white-balance-sunny", UnitOfEnergy.KILO_WATT_HOUR,
        ),
        SentinelDataSensor(
            coordinator, "learned_evening_load", "Learned Evening Load",
            "mdi:weather-sunset-down", UnitOfEnergy.KILO_WATT_HOUR,
        ),
        SentinelDataSensor(
            coordinator, "learning_days", "Learning Days", "mdi:calendar-check", None,
        ),
        SentinelPeakTimeSensor(coordinator, "next_morning_peak", "Next Morning Peak"),
        SentinelPlantProfileSensor(coordinator),
        SentinelPlanActionSensor(coordinator),
        SentinelPlanGainSensor(coordinator),
        SentinelPlantPlanSensor(coordinator, 0),
        SentinelPlantPlanSensor(coordinator, 1),
        SentinelPhasePlanGainSensor(coordinator),
        SentinelPeakTimeSensor(coordinator, "next_evening_peak", "Next Evening Peak"),
    ]

    async_add_entities(sensors)


class SentinelDataSensor(CoordinatorEntity, SensorEntity):
    """Generic read-only sensor surfacing a numeric key from coordinator data."""

    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator, key: str, name: str, icon: str, unit) -> None:
        super().__init__(coordinator)
        self._key = key
        self._attr_unique_id = f"{DOMAIN}_{key}"
        self._attr_name = name
        self._attr_icon = icon
        self._attr_native_unit_of_measurement = unit
        self._attr_device_info = coordinator.device_info

    @property
    def native_value(self):
        return self.coordinator.data.get(self._key)


class SentinelPeakTimeSensor(CoordinatorEntity, SensorEntity):
    """Timestamp sensor for a detected next price-peak onset."""

    _attr_device_class = SensorDeviceClass.TIMESTAMP

    def __init__(self, coordinator, key: str, name: str) -> None:
        super().__init__(coordinator)
        self._key = key
        self._attr_unique_id = f"{DOMAIN}_{key}"
        self._attr_name = name
        self._attr_icon = "mdi:transmission-tower"
        self._attr_device_info = coordinator.device_info

    @property
    def native_value(self) -> datetime | None:
        return self.coordinator.data.get(self._key)


class SentinelActiveModeSensor(CoordinatorEntity, SensorEntity):
    """Sensor showing the current active mode."""

    def __init__(self, coordinator):
        """Initialize the sensor."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{DOMAIN}_active_mode"
        self._attr_name = "Active Mode"
        self._attr_icon = "mdi:lightbulb-multiple"
        self._attr_device_info = coordinator.device_info

    @property
    def native_value(self) -> str:
        """Return the current mode."""
        return self.coordinator.data.get("active_mode", "UNKNOWN")


class SentinelNetGridPowerSensor(CoordinatorEntity, SensorEntity):
    """Sensor showing net grid power (signed)."""

    def __init__(self, coordinator):
        """Initialize the sensor."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{DOMAIN}_net_grid_power"
        self._attr_name = "Net Grid Power"
        self._attr_device_class = SensorDeviceClass.POWER
        self._attr_native_unit_of_measurement = UnitOfPower.KILO_WATT
        self._attr_device_info = coordinator.device_info

    @property
    def native_value(self) -> float | None:
        """Return net grid power (positive = export)."""
        return self.coordinator.data.get("net_grid_power")


class SentinelMeanBatterySocSensor(CoordinatorEntity, SensorEntity):
    """Sensor showing mean battery SOC."""

    def __init__(self, coordinator):
        """Initialize the sensor."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{DOMAIN}_mean_battery_soc"
        self._attr_name = "Mean Battery SOC"
        self._attr_native_unit_of_measurement = PERCENTAGE
        self._attr_icon = "mdi:battery"
        self._attr_device_info = coordinator.device_info

    @property
    def native_value(self) -> float | None:
        """Return mean SOC."""
        soc_1 = self.coordinator.data.get("soc_1")
        soc_2 = self.coordinator.data.get("soc_2")
        if soc_1 is not None and soc_2 is not None:
            return (soc_1 + soc_2) / 2
        return None


class SentinelGridChargeTargetSensor(CoordinatorEntity, SensorEntity):
    """Sensor showing the effective GRID_CHARGE target SOC (adaptive or fixed)."""

    def __init__(self, coordinator):
        """Initialize the sensor."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{DOMAIN}_grid_charge_target"
        self._attr_name = "Grid Charge Target SOC"
        self._attr_native_unit_of_measurement = PERCENTAGE
        self._attr_icon = "mdi:battery-charging-medium"
        self._attr_device_info = coordinator.device_info

    @property
    def native_value(self) -> float | None:
        """Return the effective grid charge target."""
        return self.coordinator.data.get("grid_charge_target")


class SentinelCombinedPvPowerSensor(CoordinatorEntity, SensorEntity):
    """Sensor showing combined PV production from both plants."""

    def __init__(self, coordinator):
        """Initialize the sensor."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{DOMAIN}_combined_pv_power"
        self._attr_name = "Combined PV Power"
        self._attr_device_class = SensorDeviceClass.POWER
        self._attr_native_unit_of_measurement = UnitOfPower.KILO_WATT
        self._attr_state_class = SensorStateClass.MEASUREMENT
        self._attr_icon = "mdi:solar-power"
        self._attr_device_info = coordinator.device_info

    @property
    def native_value(self) -> float | None:
        """Return combined PV power."""
        return self.coordinator.data.get("combined_pv_power")


class SentinelCombinedLoadPowerSensor(CoordinatorEntity, SensorEntity):
    """Sensor showing combined household load across both plants."""

    def __init__(self, coordinator):
        """Initialize the sensor."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{DOMAIN}_combined_load_power"
        self._attr_name = "Combined Load Power"
        self._attr_device_class = SensorDeviceClass.POWER
        self._attr_native_unit_of_measurement = UnitOfPower.KILO_WATT
        self._attr_state_class = SensorStateClass.MEASUREMENT
        self._attr_icon = "mdi:home-lightning-bolt"
        self._attr_device_info = coordinator.device_info

    @property
    def native_value(self) -> float | None:
        """Return combined load power."""
        return self.coordinator.data.get("combined_load_power")


class SentinelDailyEnergySensor(CoordinatorEntity, RestoreEntity, SensorEntity):
    """Base class for daily energy accumulation sensors.

    Integrates instantaneous power (kW) over time to produce daily kWh.
    Resets at midnight local time. Survives restarts via RestoreEntity.
    """

    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _attr_suggested_display_precision = 2

    def __init__(self, coordinator, key: str, name: str, icon: str, power_key: str):
        """Initialize the daily energy sensor."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{DOMAIN}_{key}"
        self._attr_name = name
        self._attr_icon = icon
        self._attr_device_info = coordinator.device_info
        self._power_key = power_key
        self._accumulated_kwh: float = 0.0
        self._last_update: datetime | None = None
        self._last_reset_date: str | None = None

    async def async_added_to_hass(self) -> None:
        """Restore state on startup."""
        await super().async_added_to_hass()
        last_state = await self.async_get_last_state()
        if last_state and last_state.state not in (None, "unknown", "unavailable"):
            try:
                restored_value = float(last_state.state)
                restored_date = (last_state.attributes or {}).get("last_reset_date")
                today = dt_util.now().date().isoformat()
                if restored_date == today:
                    self._accumulated_kwh = restored_value
                    self._last_reset_date = today
                    _LOGGER.debug(
                        "Restored %s: %.3f kWh for %s",
                        self._attr_name, restored_value, today,
                    )
                else:
                    self._accumulated_kwh = 0.0
                    self._last_reset_date = today
            except (ValueError, TypeError):
                self._last_reset_date = dt_util.now().date().isoformat()

    @callback
    def _handle_coordinator_update(self) -> None:
        """Accumulate energy on each coordinator update."""
        now = dt_util.now()
        today = now.date().isoformat()

        if self._last_reset_date != today:
            self._accumulated_kwh = 0.0
            self._last_reset_date = today
            self._last_update = None

        power_kw = self.coordinator.data.get(self._power_key)
        if power_kw is not None and power_kw > 0 and self._last_update is not None:
            elapsed_hours = (now - self._last_update).total_seconds() / 3600
            if 0 < elapsed_hours < 0.1:  # Skip if gap > 6 min
                self._accumulated_kwh += power_kw * elapsed_hours

        self._last_update = now
        self.async_write_ha_state()

    @property
    def native_value(self) -> float:
        """Return accumulated energy today."""
        return round(self._accumulated_kwh, 3)

    @property
    def extra_state_attributes(self) -> dict:
        """Store reset date for restore logic."""
        return {"last_reset_date": self._last_reset_date}


class SentinelDailyGridImportSensor(SentinelDailyEnergySensor):
    """Daily kWh imported from the grid."""

    def __init__(self, coordinator):
        super().__init__(
            coordinator,
            key="daily_grid_import",
            name="Daily Grid Import",
            icon="mdi:transmission-tower-import",
            power_key="net_grid_import",
        )


class SentinelDailyGridExportSensor(SentinelDailyEnergySensor):
    """Daily kWh exported to the grid."""

    def __init__(self, coordinator):
        super().__init__(
            coordinator,
            key="daily_grid_export",
            name="Daily Grid Export",
            icon="mdi:transmission-tower-export",
            power_key="net_grid_export",
        )


class SentinelNetBatteryPowerSensor(CoordinatorEntity, SensorEntity):
    """Sensor showing net battery power across both plants (signed)."""

    def __init__(self, coordinator):
        """Initialize the sensor."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{DOMAIN}_net_battery_power"
        self._attr_name = "Net Battery Power"
        self._attr_device_class = SensorDeviceClass.POWER
        self._attr_native_unit_of_measurement = UnitOfPower.KILO_WATT
        self._attr_state_class = SensorStateClass.MEASUREMENT
        self._attr_icon = "mdi:battery-charging"
        self._attr_device_info = coordinator.device_info

    @property
    def native_value(self) -> float | None:
        """Return net battery power (positive = discharging, negative = charging)."""
        return self.coordinator.data.get("net_battery_power")


class SentinelDailyBatteryDischargeSensor(SentinelDailyEnergySensor):
    """Daily kWh discharged from the batteries."""

    def __init__(self, coordinator):
        super().__init__(
            coordinator,
            key="daily_battery_discharge",
            name="Daily Battery Discharge",
            icon="mdi:battery-arrow-down",
            power_key="net_battery_discharge",
        )


class SentinelDailyBatteryChargeSensor(SentinelDailyEnergySensor):
    """Daily kWh charged into the batteries."""

    def __init__(self, coordinator):
        super().__init__(
            coordinator,
            key="daily_battery_charge",
            name="Daily Battery Charge",
            icon="mdi:battery-arrow-up",
            power_key="net_battery_charge",
        )


class SentinelPlanActionSensor(CoordinatorEntity, SensorEntity):
    """What the forecast planner would do right now (CHARGE / EXPORT / SELF),
    whether or not its modes are switched on. The whole plan rides in the
    attributes: `slots` (half-hour rows: t, a = action, ca = cautious action,
    soc = planned SOC at slot end, self = SOC under plain self-consumption,
    grid kWh, imp/exp $/kWh, sell = live feed-in needed to sell, pv, load) and
    the decision detail for the current slot."""

    _unrecorded_attributes = frozenset({"slots"})

    def __init__(self, coordinator):
        super().__init__(coordinator)
        self._attr_unique_id = f"{DOMAIN}_plan_action"
        self._attr_name = "Plan Action"
        self._attr_icon = "mdi:chart-timeline-variant-shimmer"
        self._attr_device_info = coordinator.device_info

    @property
    def native_value(self):
        data = self.coordinator.data or {}
        return data.get("plan_action") or data.get("plan_status")

    @property
    def extra_state_attributes(self) -> dict:
        data = self.coordinator.data or {}
        return {
            "status": data.get("plan_status"),
            **(data.get("plan_detail") or {}),
            "slots": data.get("plan_slots") or [],
        }


class SentinelPlanGainSensor(CoordinatorEntity, SensorEntity):
    """$ the plan expects to make over plain self-consumption, across the
    forecast horizon (positive = the planner earns this much more)."""

    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator):
        super().__init__(coordinator)
        self._attr_unique_id = f"{DOMAIN}_plan_gain"
        self._attr_name = "Plan Expected Gain"
        self._attr_icon = "mdi:cash-multiple"
        self._attr_native_unit_of_measurement = "$"
        self._attr_device_info = coordinator.device_info

    @property
    def native_value(self):
        return (self.coordinator.data or {}).get("plan_gain")


class SentinelPlantPlanSensor(CoordinatorEntity, SensorEntity):
    """One plant's own plan from the per-phase planner (CHARGE / EXPORT /
    SELF right now). Computed every cycle; it only drives that plant when
    `Per-phase planning` is on. Same `slots` rows as Plan Action."""

    _unrecorded_attributes = frozenset({"slots"})

    def __init__(self, coordinator, k: int):
        super().__init__(coordinator)
        self._k = k
        self._attr_unique_id = f"{DOMAIN}_plant_{k + 1}_plan"
        self._attr_name = f"Plant {k + 1} Plan"
        self._attr_icon = "mdi:chart-timeline-variant"
        self._attr_device_info = coordinator.device_info

    def _plan(self) -> dict | None:
        plans = (self.coordinator.data or {}).get("plant_plans") or [None, None]
        return plans[self._k]

    @property
    def native_value(self):
        plan = self._plan()
        if plan is None:
            return (self.coordinator.data or {}).get("plant_plan_status")
        return plan["action"]

    @property
    def extra_state_attributes(self) -> dict:
        data = self.coordinator.data or {}
        plan = self._plan() or {}
        return {
            "status": data.get("plant_plan_status"),
            "gain": plan.get("gain"),
            **(plan.get("detail") or {}),
            "slots": plan.get("slots") or [],
        }


class SentinelPhasePlanGainSensor(CoordinatorEntity, SensorEntity):
    """$ both per-plant plans together expect over plain self-consumption
    (compare with Plan Expected Gain, the pooled plan)."""

    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator):
        super().__init__(coordinator)
        self._attr_unique_id = f"{DOMAIN}_phase_plan_gain"
        self._attr_name = "Per-phase Plan Expected Gain"
        self._attr_icon = "mdi:cash-multiple"
        self._attr_native_unit_of_measurement = "$"
        self._attr_device_info = coordinator.device_info

    @property
    def native_value(self):
        return (self.coordinator.data or {}).get("phase_plan_gain")


class SentinelPlantProfileSensor(CoordinatorEntity, SensorEntity):
    """Days in the per-plant learned profiles. Attributes carry each plant's
    half-hour load (kWh, 48 values from 00:00 local) and plant 1's share of
    site solar per half-hour (plant 2's is 1 − it), so drift can be checked."""

    _unrecorded_attributes = frozenset({"load_1", "load_2", "pv_share_1"})

    def __init__(self, coordinator):
        super().__init__(coordinator)
        self._attr_unique_id = f"{DOMAIN}_plant_profile_days"
        self._attr_name = "Plant Profile Days"
        self._attr_icon = "mdi:chart-bell-curve"
        self._attr_device_info = coordinator.device_info

    @property
    def native_value(self):
        return (self.coordinator.data or {}).get("plant_profile_days")

    @property
    def extra_state_attributes(self) -> dict:
        return (self.coordinator.data or {}).get("plant_profiles") or {}
