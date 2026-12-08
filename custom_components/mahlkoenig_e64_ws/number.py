"""Number platform for Mahlkönig E64 WS runtime thresholds & GbS tuning."""

from __future__ import annotations

from homeassistant.components.number import NumberEntity, NumberMode, RestoreNumber
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import PERCENTAGE, EntityCategory, UnitOfTemperature, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import (
    CONF_BURR_HEALTH_THRESHOLD,
    CONF_GBS_FINISHING_HOLD,
    CONF_GBS_SHOT_WINDOW,
    DEV_BURR_MAX_UM,
    DEV_BURR_MIN_UM,
)
from .coordinator import MahlkoenigE64WsCoordinator
from .entity import MahlkoenigE64WsEntity
from .local_wss import LocalWssError

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry[MahlkoenigE64WsCoordinator],
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Mahlkönig E64 WS number entities."""
    coordinator = entry.runtime_data
    entities: list[NumberEntity] = []
    if coordinator.cloud_enabled or coordinator.local_wss_enabled:
        entities.append(BurrHealthThresholdNumber(coordinator))
    if coordinator.gbs_enabled:
        entities.extend(
            [
                GbsFinishingHoldNumber(coordinator),
                GbsShotWindowNumber(coordinator),
                GbsMachineTempNumber(coordinator),
                GbsMachineTargetTempNumber(coordinator),
            ]
        )
    if coordinator.local_wss_enabled and coordinator.local_dev_control_enabled:
        entities.append(DevTargetBurrDistanceNumber(coordinator))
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
        """Restore persisted reported brew sensor temperature across restarts."""
        await super().async_added_to_hass()
        last = await self.async_get_last_number_data()
        if last and last.native_value is not None:
            val = float(last.native_value)
            if self._attr_native_min_value <= val <= self._attr_native_max_value:
                self.coordinator.gbs_machine.set_machine_temp(val)
                self.coordinator._sync_gbs_into_data()

    @property
    def native_value(self) -> float:
        return float(self.coordinator.gbs_machine.bg_sens_temp)

    async def async_set_native_value(self, value: float) -> None:
        val = max(70.0, min(105.0, float(value)))
        self.coordinator.gbs_machine.set_machine_temp(val)
        self.coordinator._sync_gbs_into_data()


class GbsMachineTargetTempNumber(MahlkoenigE64WsEntity, RestoreNumber):
    """Reported brew-group target temperature (°C) sent to E64 WS on /api/v2/mako (restored)."""

    _attr_translation_key = "gbs_machine_target_temp"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
    _attr_native_min_value = 60.0
    _attr_native_max_value = 110.0
    _attr_native_step = 0.5
    _attr_mode = NumberMode.BOX

    def __init__(self, coordinator: MahlkoenigE64WsCoordinator) -> None:
        super().__init__(coordinator, "number_gbs_machine_target_temp")

    async def async_added_to_hass(self) -> None:
        """Restore persisted reported target brew temperature across restarts."""
        await super().async_added_to_hass()
        last = await self.async_get_last_number_data()
        if last and last.native_value is not None:
            val = float(last.native_value)
            if self._attr_native_min_value <= val <= self._attr_native_max_value:
                self.coordinator.gbs_machine.set_machine_temp(
                    self.coordinator.gbs_machine.bg_sens_temp, val
                )
                self.coordinator._sync_gbs_into_data()

    @property
    def native_value(self) -> float:
        return float(self.coordinator.gbs_machine.bg_set_temp)

    async def async_set_native_value(self, value: float) -> None:
        val = max(60.0, min(110.0, float(value)))
        self.coordinator.gbs_machine.set_machine_temp(
            self.coordinator.gbs_machine.bg_sens_temp, val
        )
        self.coordinator._sync_gbs_into_data()


class DevTargetBurrDistanceNumber(MahlkoenigE64WsEntity, NumberEntity):
    """Direct motorized burr distance control in µm (opt-in development RootFS only)."""

    _attr_translation_key = "dev_target_burr_distance"
    _attr_icon = "mdi:dialpad"
    _attr_native_unit_of_measurement = "µm"
    _attr_native_min_value = DEV_BURR_MIN_UM
    _attr_native_max_value = DEV_BURR_MAX_UM
    _attr_native_step = 0.5
    _attr_mode = NumberMode.BOX

    def __init__(self, coordinator: MahlkoenigE64WsCoordinator) -> None:
        super().__init__(coordinator, "number_dev_target_burr_distance")

    @property
    def native_value(self) -> float | None:
        if not self.coordinator.data or not self.coordinator.data.local_wss.connected:
            return None
        return self.coordinator.data.local_wss.live_dd_um

    async def async_set_native_value(self, value: float) -> None:
        if not self.coordinator.local_wss:
            raise HomeAssistantError("Local On-Grinder WSS is not enabled")
        try:
            await self.coordinator.local_wss.async_set_target_burr_um(float(value))
        except (LocalWssError, ValueError) as err:
            raise HomeAssistantError(f"SetAgsaTargetDdValue failed: {err}") from err
