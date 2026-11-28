"""Base entity for Mahlkönig E64 WS."""

from __future__ import annotations

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DEFAULT_MODEL, DOMAIN, MANUFACTURER
from .coordinator import MahlkoenigE64WsCoordinator


class MahlkoenigE64WsEntity(CoordinatorEntity[MahlkoenigE64WsCoordinator]):
    """Common base entity tying every platform to the single E64 WS device."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: MahlkoenigE64WsCoordinator, unique_suffix: str) -> None:
        super().__init__(coordinator)
        self._entry = coordinator.config_entry
        self._attr_unique_id = f"{self._entry.entry_id}_{unique_suffix}"

    @property
    def device_info(self) -> DeviceInfo:
        """Return Home Assistant Device Registry info enriched from Cloud/Local WSS."""
        data = self.coordinator.data
        sw_version = None
        if data:
            sw_version = data.bundle_version or data.hmi_sw_version
        return DeviceInfo(
            identifiers={(DOMAIN, self._entry.entry_id)},
            manufacturer=MANUFACTURER,
            name=(data.device_name if data else None) or self._entry.title,
            model=(data.model if data else None) or DEFAULT_MODEL,
            serial_number=data.serial if data else None,
            sw_version=sw_version,
        )
