"""Event platform for Mahlkönig E64 WS (grind_completed & local GbS events)."""

from __future__ import annotations

from typing import Any

from homeassistant.components.event import EventEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .coordinator import MahlkoenigE64WsCoordinator
from .entity import MahlkoenigE64WsEntity

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry[MahlkoenigE64WsCoordinator],
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the native Mahlkönig E64 WS grind & GbS EventEntity."""
    coordinator = entry.runtime_data
    if not (coordinator.cloud_enabled or coordinator.gbs_enabled or coordinator.local_wss_enabled):
        return
    async_add_entities([MahlkoenigGrindEventEntity(coordinator)])


class MahlkoenigGrindEventEntity(MahlkoenigE64WsEntity, EventEntity):
    """Native Home Assistant Event entity fired on cloud grinds and GbS lifecycle events."""

    _attr_translation_key = "grind_event"
    _attr_event_types = [
        "grind_completed",
        "gbs_grind",
        "gbs_brew_started",
        "gbs_shot_reported",
    ]

    def __init__(self, coordinator: MahlkoenigE64WsCoordinator) -> None:
        super().__init__(coordinator, "event_grind")

    async def async_added_to_hass(self) -> None:
        """Subscribe to coordinator grind & GbS event callbacks."""
        await super().async_added_to_hass()
        self.async_on_remove(self.coordinator.add_grind_event_listener(self._handle_event))

    @callback
    def _handle_event(self, event_type: str, event_data: dict[str, Any]) -> None:
        """Trigger the HA EventEntity with cleaned non-None payload attributes."""
        clean_data = {k: v for k, v in event_data.items() if v is not None}
        self._trigger_event(event_type, clean_data)
        self.async_write_ha_state()
