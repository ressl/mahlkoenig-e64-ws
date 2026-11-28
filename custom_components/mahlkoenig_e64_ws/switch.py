"""Switch platform for Mahlkönig E64 WS local Grind-by-Sync & MARO Auto-Sync controls."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .coordinator import MahlkoenigE64WsCoordinator
from .entity import MahlkoenigE64WsEntity
from .gbs_server import MachineStatus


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
    """Automatically feed MARO Model 1 shots into the local E64 WS GbS server."""

    _attr_translation_key = "maro_auto_sync"
    _attr_icon = "mdi:sync"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: MahlkoenigE64WsCoordinator) -> None:
        super().__init__(coordinator, "switch_maro_auto_sync")

    @property
    def is_on(self) -> bool:
        return self.coordinator.maro_auto_sync

    async def async_turn_on(self, **kwargs: Any) -> None:
        self.coordinator.maro_auto_sync = True
        self.coordinator.async_update_listeners()

    async def async_turn_off(self, **kwargs: Any) -> None:
        self.coordinator.maro_auto_sync = False
        self.coordinator.async_update_listeners()


class GbsMachineReadySwitch(MahlkoenigE64WsEntity, SwitchEntity):
    """Report the emulated Xenia espresso machine as Ready (ON) vs Standby (OFF) to E64 WS."""

    _attr_translation_key = "gbs_machine_ready"
    _attr_icon = "mdi:coffee-maker-outline"

    def __init__(self, coordinator: MahlkoenigE64WsCoordinator) -> None:
        super().__init__(coordinator, "switch_gbs_machine_ready")

    @property
    def is_on(self) -> bool:
        return self.coordinator.gbs_machine.base_status == MachineStatus.ON

    async def async_turn_on(self, **kwargs: Any) -> None:
        self.coordinator.gbs_machine.set_machine_ready(True)
        self.coordinator._sync_gbs_into_data()

    async def async_turn_off(self, **kwargs: Any) -> None:
        self.coordinator.gbs_machine.set_machine_ready(False)
        self.coordinator._sync_gbs_into_data()


class GbsTankFullSwitch(MahlkoenigE64WsEntity, SwitchEntity):
    """Report water tank full (TANK_LEVEL=1) vs empty (0) to E64 WS."""

    _attr_translation_key = "gbs_tank_full"
    _attr_icon = "mdi:water-check"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: MahlkoenigE64WsCoordinator) -> None:
        super().__init__(coordinator, "switch_gbs_tank_full")

    @property
    def is_on(self) -> bool:
        return self.coordinator.gbs_machine.tank_level == 1

    async def async_turn_on(self, **kwargs: Any) -> None:
        self.coordinator.gbs_machine.set_tank_full(True)
        self.coordinator._sync_gbs_into_data()

    async def async_turn_off(self, **kwargs: Any) -> None:
        self.coordinator.gbs_machine.set_tank_full(False)
        self.coordinator._sync_gbs_into_data()
