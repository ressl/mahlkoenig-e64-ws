"""Number platform for Mahlkönig E64 WS runtime thresholds & GbS tuning."""

from __future__ import annotations

from homeassistant.components.number import NumberEntity, NumberMode, RestoreNumber
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import PERCENTAGE, EntityCategory, UnitOfTemperature, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import (
    CONF_BURR_HEALTH_THRESHOLD,
    CONF_GBS_FINISHING_HOLD,
    CONF_GBS_SHOT_WINDOW,
)
from .coordinator import MahlkoenigE64WsCoordinator
from .entity import MahlkoenigE64WsEntity

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry[MahlkoenigE64WsCoordinator],
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Mahlkönig E64 WS number entities."""
    coordinator = entry.runtime_data
    entities: list[NumberEntity] = []
    if coordinator.cloud_enabled:
        entities.append(BurrHealthThresholdNumber(coordinator))
    if coordinator.gbs_enabled:
        entities.extend(
            [
                GbsFinishingHoldNumber(coordinator),
                GbsShotWindowNumber(coordinator),
                GbsMachineTempNumber(coordinator),
            ]
        )
    if entities:
        async_add_entities(entities)


class BurrHealthThresholdNumber(MahlkoenigE64WsEntity, NumberEntity):
    """Alert threshold (%) below which `burr_replacement_due` turns ON (persisted in entry.options)."""

    _attr_translation_key = "burr_health_threshold"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_native_min_value = 5
    _attr_native_max_value = 50
    _attr_native_step = 1
    _attr_mode = NumberMode.BOX

    def __init__(self, coordinator: MahlkoenigE64WsCoordinator) -> None:
        super().__init__(coordinator, "number_burr_health_threshold")

    @property
    def native_value(self) -> float:
        return float(self.coordinator.burr_health_threshold)

    async def async_set_native_value(self, value: float) -> None:
        clamped = max(5, min(50, int(round(value))))
        self.coordinator.burr_health_threshold = clamped
        self.coordinator.update_option(CONF_BURR_HEALTH_THRESHOLD, clamped)
        self.coordinator.async_update_listeners()


class GbsFinishingHoldNumber(MahlkoenigE64WsEntity, NumberEntity):
    """How long ACTIVE FINISHING is held (seconds) so E64 WS catches the result (persisted in entry.options)."""

    _attr_translation_key = "gbs_finishing_hold"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_native_unit_of_measurement = UnitOfTime.SECONDS
    _attr_native_min_value = 3.0
    _attr_native_max_value = 60.0
    _attr_native_step = 0.5
    _attr_mode = NumberMode.BOX

    def __init__(self, coordinator: MahlkoenigE64WsCoordinator) -> None:
        super().__init__(coordinator, "number_gbs_finishing_hold")

    @property
    def native_value(self) -> float:
        return float(self.coordinator.gbs_machine.finishing_hold_s)

    async def async_set_native_value(self, value: float) -> None:
        clamped = max(3.0, min(60.0, float(value)))
        self.coordinator.gbs_machine.finishing_hold_s = clamped
        self.coordinator.update_option(CONF_GBS_FINISHING_HOLD, clamped)
        self.coordinator._sync_gbs_into_data()


class GbsShotWindowNumber(MahlkoenigE64WsEntity, NumberEntity):
    """Maximum wait window (seconds, 0 = unlimited) before an active GbS shot times out (persisted in entry.options)."""

    _attr_translation_key = "gbs_shot_window"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_native_unit_of_measurement = UnitOfTime.SECONDS
    _attr_native_min_value = 0
    _attr_native_max_value = 3600
    _attr_native_step = 10
    _attr_mode = NumberMode.BOX

    def __init__(self, coordinator: MahlkoenigE64WsCoordinator) -> None:
        super().__init__(coordinator, "number_gbs_shot_window")

    @property
    def native_value(self) -> float:
        return float(self.coordinator.gbs_machine.shot_window_s)

    async def async_set_native_value(self, value: float) -> None:
        clamped = max(0, min(3600, int(round(value))))
        self.coordinator.gbs_machine.shot_window_s = clamped
        self.coordinator.update_option(CONF_GBS_SHOT_WINDOW, clamped)
        self.coordinator._sync_gbs_into_data()


class GbsMachineTempNumber(MahlkoenigE64WsEntity, RestoreNumber):
    """Reported brew-group temperature (°C) sent to E64 WS on /api/v2/mako (restored across restarts)."""

    _attr_translation_key = "gbs_machine_temp"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
    _attr_native_min_value = 70.0
    _attr_native_max_value = 105.0
    _attr_native_step = 0.5
    _attr_mode = NumberMode.BOX

    def __init__(self, coordinator: MahlkoenigE64WsCoordinator) -> None:
        super().__init__(coordinator, "number_gbs_machine_temp")

    async def async_added_to_hass(self) -> None:
        """Restore persisted reported brew temperature (both sensor & target) across restarts."""
        await super().async_added_to_hass()
        last = await self.async_get_last_number_data()
        if last and last.native_value is not None:
            val = float(last.native_value)
            if self._attr_native_min_value <= val <= self._attr_native_max_value:
                self.coordinator.gbs_machine.set_machine_temp(val, val)
                self.coordinator._sync_gbs_into_data()

    @property
    def native_value(self) -> float:
        return float(self.coordinator.gbs_machine.bg_sens_temp)

    async def async_set_native_value(self, value: float) -> None:
        val = max(70.0, min(105.0, float(value)))
        self.coordinator.gbs_machine.set_machine_temp(val, val)
        self.coordinator._sync_gbs_into_data()
