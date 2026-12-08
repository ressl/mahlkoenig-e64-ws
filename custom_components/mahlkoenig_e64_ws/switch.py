"""Switch platform for Mahlkönig E64 WS local Grind-by-Sync & MARO Auto-Sync controls."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import STATE_OFF, STATE_ON, EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from .const import CONF_MARO_AUTO_SYNC
from .coordinator import MahlkoenigE64WsCoordinator
from .entity import MahlkoenigE64WsEntity
from .gbs_server import MachineStatus

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry[MahlkoenigE64WsCoordinator],
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Mahlkönig E64 WS switch entities (when Local GbS is enabled)."""
    coordinator = entry.runtime_data
    if not coordinator.gbs_enabled:
        return
    async_add_entities(
        [
            MaroAutoSyncSwitch(coordinator),
            GbsMachineReadySwitch(coordinator),
            GbsTankFullSwitch(coordinator),
        ]
    )


class MaroAutoSyncSwitch(MahlkoenigE64WsEntity, SwitchEntity):
    """Automatically feed MARO Model 1 shots into the local E64 WS GbS server (persisted in entry.options)."""

    _attr_translation_key = "maro_auto_sync"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: MahlkoenigE64WsCoordinator) -> None:
        super().__init__(coordinator, "switch_maro_auto_sync")

    @property
    def is_on(self) -> bool:
        return self.coordinator.maro_auto_sync

    async def async_turn_on(self, **kwargs: Any) -> None:
        self.coordinator.maro_auto_sync = True
        self.coordinator.update_option(CONF_MARO_AUTO_SYNC, True)
        self.coordinator.async_update_listeners()

    async def async_turn_off(self, **kwargs: Any) -> None:
        self.coordinator.maro_auto_sync = False
        self.coordinator.update_option(CONF_MARO_AUTO_SYNC, False)
        self.coordinator.async_update_listeners()


class GbsMachineReadySwitch(MahlkoenigE64WsEntity, SwitchEntity, RestoreEntity):
    """Report the emulated Xenia espresso machine as Ready (ON) vs Standby (OFF) to E64 WS."""

    _attr_translation_key = "gbs_machine_ready"

    def __init__(self, coordinator: MahlkoenigE64WsCoordinator) -> None:
        super().__init__(coordinator, "switch_gbs_machine_ready")

    async def async_added_to_hass(self) -> None:
        """Restore persisted machine-ready state across restarts."""
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        if last and last.state in (STATE_ON, STATE_OFF):
            self.coordinator.gbs_machine.set_machine_ready(last.state == STATE_ON)
            self.coordinator._sync_gbs_into_data()

    @property
    def is_on(self) -> bool:
        return self.coordinator.gbs_machine.base_status == MachineStatus.ON

    async def async_turn_on(self, **kwargs: Any) -> None:
        self.coordinator.gbs_machine.set_machine_ready(True)
        self.coordinator._sync_gbs_into_data()

    async def async_turn_off(self, **kwargs: Any) -> None:
        self.coordinator.gbs_machine.set_machine_ready(False)
        self.coordinator._sync_gbs_into_data()


class GbsTankFullSwitch(MahlkoenigE64WsEntity, SwitchEntity, RestoreEntity):
    """Report water tank full (TANK_LEVEL=1) vs empty (0) to E64 WS."""

    _attr_translation_key = "gbs_tank_full"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: MahlkoenigE64WsCoordinator) -> None:
        super().__init__(coordinator, "switch_gbs_tank_full")

    async def async_added_to_hass(self) -> None:
        """Restore persisted water tank state across restarts."""
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        if last and last.state in (STATE_ON, STATE_OFF):
            self.coordinator.gbs_machine.set_tank_full(last.state == STATE_ON)
            self.coordinator._sync_gbs_into_data()

    @property
    def is_on(self) -> bool:
        return self.coordinator.gbs_machine.tank_level == 1

    async def async_turn_on(self, **kwargs: Any) -> None:
        self.coordinator.gbs_machine.set_tank_full(True)
        self.coordinator._sync_gbs_into_data()

    async def async_turn_off(self, **kwargs: Any) -> None:
        self.coordinator.gbs_machine.set_tank_full(False)
        self.coordinator._sync_gbs_into_data()
