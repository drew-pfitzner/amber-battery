"""Number entities for Sentinel Energy Manager."""

from dataclasses import dataclass
from homeassistant.components.number import (
    NumberEntity,
    NumberEntityDescription,
    NumberMode,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.const import PERCENTAGE, UnitOfPower, UnitOfEnergy

from .const import (
    DOMAIN,
    OPT_REBALANCE_START_THRESHOLD,
    OPT_REBALANCE_STOP_THRESHOLD,
    OPT_REBALANCE_TRANSFER_RATE,
    OPT_SOLAR_CURTAIL_PRICE_THRESHOLD,
    OPT_GRID_CHARGE_RATE_KW,
    OPT_GRID_CHARGE_HYSTERESIS_SOC,
    OPT_GRID_CHARGE_MIN_RESERVE_SOC,
    OPT_GRID_CHARGE_MAX_SOC,
    OPT_OUTAGE_TARGET_SOC,
    OPT_MORNING_EXPORT_MIN_PRICE,
    OPT_MORNING_EXPORT_RATE_KW,
    OPT_MORNING_EXPORT_TAKEOVER_HOUR,
    OPT_PLANNER_WEAR_COST,
    OPT_PLANNER_EXPORT_KW,
    DEFAULT_PLANNER_WEAR_COST,
    DEFAULT_PLANNER_EXPORT_KW,
    DEFAULT_MORNING_EXPORT_MIN_PRICE,
    DEFAULT_MORNING_EXPORT_RATE_KW,
    DEFAULT_MORNING_EXPORT_TAKEOVER_HOUR,
    DEFAULT_REBALANCE_START_THRESHOLD,
    DEFAULT_REBALANCE_STOP_THRESHOLD,
    DEFAULT_REBALANCE_TRANSFER_RATE,
    DEFAULT_SOLAR_CURTAIL_PRICE_THRESHOLD,
    DEFAULT_GRID_CHARGE_RATE_KW,
    DEFAULT_GRID_CHARGE_HYSTERESIS_SOC,
    DEFAULT_GRID_CHARGE_MIN_RESERVE_SOC,
    DEFAULT_GRID_CHARGE_MAX_SOC,
    DEFAULT_OUTAGE_TARGET_SOC,
)


@dataclass
class SentinelNumberDescription(NumberEntityDescription):
    """Description for a Sentinel number entity."""

    option_key: str | None = None


NUMBER_DESCRIPTIONS = [
    # --- Primary knobs (visible) ---
    SentinelNumberDescription(
        key="grid_charge_rate_kw",
        name="Grid Charge Rate",
        icon="mdi:speedometer",
        native_min_value=1.0,
        native_max_value=20.0,
        native_step=0.5,
        native_unit_of_measurement=UnitOfPower.KILO_WATT,
        option_key=OPT_GRID_CHARGE_RATE_KW,
    ),
    SentinelNumberDescription(
        key="grid_charge_min_reserve_soc",
        name="Grid Charge Min Reserve",
        icon="mdi:battery-low",
        native_min_value=5.0,
        native_max_value=60.0,
        native_step=5.0,
        native_unit_of_measurement=PERCENTAGE,
        option_key=OPT_GRID_CHARGE_MIN_RESERVE_SOC,
    ),
    SentinelNumberDescription(
        key="grid_charge_max_soc",
        name="Grid Charge Max SOC",
        icon="mdi:battery-high",
        native_min_value=50.0,
        native_max_value=100.0,
        native_step=5.0,
        native_unit_of_measurement=PERCENTAGE,
        option_key=OPT_GRID_CHARGE_MAX_SOC,
    ),
    SentinelNumberDescription(
        key="outage_target_soc",
        name="Outage Target SOC",
        icon="mdi:shield-alert",
        native_min_value=50.0,
        native_max_value=100.0,
        native_step=5.0,
        native_unit_of_measurement=PERCENTAGE,
        option_key=OPT_OUTAGE_TARGET_SOC,
    ),
    SentinelNumberDescription(
        key="morning_export_min_price",
        name="Morning Export Min Price",
        icon="mdi:cash-plus",
        native_min_value=0.0,
        native_max_value=2.0,
        native_step=0.01,
        native_unit_of_measurement="$/kWh",
        mode=NumberMode.BOX,
        option_key=OPT_MORNING_EXPORT_MIN_PRICE,
    ),
    SentinelNumberDescription(
        key="morning_export_rate_kw",
        name="Morning Export Rate",
        icon="mdi:transmission-tower-export",
        native_min_value=1.0,
        native_max_value=20.0,
        native_step=0.5,
        native_unit_of_measurement=UnitOfPower.KILO_WATT,
        option_key=OPT_MORNING_EXPORT_RATE_KW,
    ),
    SentinelNumberDescription(
        key="planner_wear_cost",
        name="Planner Wear Cost",
        icon="mdi:battery-heart-variant",
        native_min_value=0.0,
        native_max_value=0.30,
        native_step=0.005,
        native_unit_of_measurement="$/kWh",
        mode=NumberMode.BOX,
        option_key=OPT_PLANNER_WEAR_COST,
    ),
    SentinelNumberDescription(
        key="planner_export_kw",
        name="Planner Export Ceiling",
        icon="mdi:transmission-tower-export",
        native_min_value=1.0,
        native_max_value=24.0,
        native_step=0.5,
        native_unit_of_measurement=UnitOfPower.KILO_WATT,
        option_key=OPT_PLANNER_EXPORT_KW,
    ),
    # --- Advanced tuning (disabled by default — enable in the entity settings
    #     if you ever need to touch them; sensible defaults otherwise) ---
    SentinelNumberDescription(
        key="grid_charge_hysteresis_soc",
        name="Grid Charge Hysteresis Band",
        icon="mdi:battery-sync",
        native_min_value=1.0,
        native_max_value=15.0,
        native_step=1.0,
        native_unit_of_measurement=PERCENTAGE,
        mode=NumberMode.BOX,
        entity_registry_enabled_default=False,
        option_key=OPT_GRID_CHARGE_HYSTERESIS_SOC,
    ),
    SentinelNumberDescription(
        key="morning_export_takeover_hour",
        name="Morning Export Solar Takeover Hour",
        icon="mdi:weather-sunny",
        native_min_value=6.0,
        native_max_value=12.0,
        native_step=1.0,
        native_unit_of_measurement="h",
        mode=NumberMode.BOX,
        entity_registry_enabled_default=False,
        option_key=OPT_MORNING_EXPORT_TAKEOVER_HOUR,
    ),
    SentinelNumberDescription(
        key="solar_curtail_price_threshold",
        name="Solar Curtail Price Threshold",
        icon="mdi:currency-usd",
        native_min_value=-0.50,
        native_max_value=0.20,
        native_step=0.01,
        native_unit_of_measurement="$/kWh",
        mode=NumberMode.BOX,
        entity_registry_enabled_default=False,
        option_key=OPT_SOLAR_CURTAIL_PRICE_THRESHOLD,
    ),
    SentinelNumberDescription(
        key="rebalance_start_threshold",
        name="Rebalance Start Threshold",
        icon="mdi:scale-balance",
        native_min_value=1.0,
        native_max_value=50.0,
        native_step=1.0,
        native_unit_of_measurement=PERCENTAGE,
        mode=NumberMode.BOX,
        entity_registry_enabled_default=False,
        option_key=OPT_REBALANCE_START_THRESHOLD,
    ),
    SentinelNumberDescription(
        key="rebalance_stop_threshold",
        name="Rebalance Stop Threshold",
        icon="mdi:scale-balance",
        native_min_value=1.0,
        native_max_value=20.0,
        native_step=1.0,
        native_unit_of_measurement=PERCENTAGE,
        mode=NumberMode.BOX,
        entity_registry_enabled_default=False,
        option_key=OPT_REBALANCE_STOP_THRESHOLD,
    ),
    SentinelNumberDescription(
        key="rebalance_transfer_rate",
        name="Rebalance Transfer Rate",
        icon="mdi:speedometer",
        native_min_value=0.5,
        native_max_value=7.0,
        native_step=0.5,
        native_unit_of_measurement=UnitOfPower.KILO_WATT,
        entity_registry_enabled_default=False,
        option_key=OPT_REBALANCE_TRANSFER_RATE,
    ),
]


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up number entities for Sentinel."""
    coordinator = hass.data[DOMAIN][entry.entry_id]["coordinator"]

    numbers = [
        SentinelNumber(coordinator, description)
        for description in NUMBER_DESCRIPTIONS
    ]

    async_add_entities(numbers)


class SentinelNumber(CoordinatorEntity, NumberEntity):
    """Number entity for configurable Sentinel parameters."""

    entity_description: SentinelNumberDescription

    def __init__(
        self, coordinator, description: SentinelNumberDescription
    ) -> None:
        """Initialize the number entity."""
        super().__init__(coordinator)
        self.entity_description = description
        self._attr_unique_id = f"{DOMAIN}_{description.key}"
        self._attr_name = description.name
        self._attr_device_info = coordinator.device_info

    _DEFAULTS = {
        OPT_REBALANCE_START_THRESHOLD: DEFAULT_REBALANCE_START_THRESHOLD,
        OPT_REBALANCE_STOP_THRESHOLD: DEFAULT_REBALANCE_STOP_THRESHOLD,
        OPT_REBALANCE_TRANSFER_RATE: DEFAULT_REBALANCE_TRANSFER_RATE,
        OPT_SOLAR_CURTAIL_PRICE_THRESHOLD: DEFAULT_SOLAR_CURTAIL_PRICE_THRESHOLD,
        OPT_GRID_CHARGE_RATE_KW: DEFAULT_GRID_CHARGE_RATE_KW,
        OPT_GRID_CHARGE_HYSTERESIS_SOC: DEFAULT_GRID_CHARGE_HYSTERESIS_SOC,
        OPT_GRID_CHARGE_MIN_RESERVE_SOC: DEFAULT_GRID_CHARGE_MIN_RESERVE_SOC,
        OPT_GRID_CHARGE_MAX_SOC: DEFAULT_GRID_CHARGE_MAX_SOC,
        OPT_OUTAGE_TARGET_SOC: DEFAULT_OUTAGE_TARGET_SOC,
        OPT_MORNING_EXPORT_MIN_PRICE: DEFAULT_MORNING_EXPORT_MIN_PRICE,
        OPT_MORNING_EXPORT_RATE_KW: DEFAULT_MORNING_EXPORT_RATE_KW,
        OPT_MORNING_EXPORT_TAKEOVER_HOUR: DEFAULT_MORNING_EXPORT_TAKEOVER_HOUR,
        OPT_PLANNER_WEAR_COST: DEFAULT_PLANNER_WEAR_COST,
        OPT_PLANNER_EXPORT_KW: DEFAULT_PLANNER_EXPORT_KW,
    }

    @property
    def native_value(self) -> float | None:
        """Return the current value."""
        option_key = self.entity_description.option_key
        default = self._DEFAULTS.get(option_key)
        if default is not None:
            return self.coordinator.config_entry.options.get(option_key, default)
        return None

    async def async_set_native_value(self, value: float) -> None:
        """Set the value."""
        await self.coordinator.async_set_option(
            self.entity_description.option_key, value
        )
