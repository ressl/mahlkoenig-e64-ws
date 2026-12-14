"""Base entity for Mahlkönig E64 WS."""

from __future__ import annotations

from typing import Any

from homeassistant.helpers.device_registry import CONNECTION_NETWORK_MAC, DeviceInfo, format_mac
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import CLOUD_BASE_URL, CONF_LOCAL_HOST, DEFAULT_MODEL, DOMAIN, MANUFACTURER
from .coordinator import MahlkoenigE64WsCoordinator
from .local_host import url_host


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
        local_host = str(self._entry.data.get(CONF_LOCAL_HOST) or "").strip()
        # Supply only known metadata. DeviceInfo is a dataclass in recent Core
        # releases and a TypedDict on older versions.
        metadata: dict[str, Any] = {}
        if self.coordinator.local_wss_enabled and local_host:
            metadata["configuration_url"] = f"https://{url_host(local_host)}"
        elif self.coordinator.cloud_enabled:
            metadata["configuration_url"] = CLOUD_BASE_URL
        if data:
            if data.serial:
                metadata["serial_number"] = data.serial
            if data.mac_address:
                metadata["connections"] = {(CONNECTION_NETWORK_MAC, format_mac(data.mac_address))}
            if sw_version := data.bundle_version or data.hmi_sw_version:
                metadata["sw_version"] = sw_version
            if data.board_revision:
                metadata["hw_version"] = data.board_revision
            elif data.esp_sw_version:
                metadata["hw_version"] = f"ESP {data.esp_sw_version}"
        return DeviceInfo(
            identifiers={(DOMAIN, self._entry.entry_id)},
            manufacturer=MANUFACTURER,
            name=(data.device_name if data else None) or self._entry.title,
            model=(data.model if data else None) or DEFAULT_MODEL,
            **metadata,
        )
