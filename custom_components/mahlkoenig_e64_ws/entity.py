"""Base entity for Mahlkönig E64 WS."""

from __future__ import annotations

from homeassistant.helpers.device_registry import CONNECTION_NETWORK_MAC, DeviceInfo, format_mac
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import CLOUD_BASE_URL, CONF_LOCAL_HOST, DEFAULT_MODEL, DOMAIN, MANUFACTURER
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
        local_host = str(self._entry.data.get(CONF_LOCAL_HOST) or "").strip()
        config_url = (
            f"https://{local_host}"
            if self.coordinator.local_wss_enabled and local_host
            else CLOUD_BASE_URL
        )
        info = DeviceInfo(
            identifiers={(DOMAIN, self._entry.entry_id)},
            manufacturer=MANUFACTURER,
            name=(data.device_name if data else None) or self._entry.title,
            model=(data.model if data else None) or DEFAULT_MODEL,
            configuration_url=config_url,
        )
        if data and data.serial:
            info["serial_number"] = data.serial
        if data and data.mac_address:
            info["connections"] = {(CONNECTION_NETWORK_MAC, format_mac(data.mac_address))}
        sw_version = (data.bundle_version or data.hmi_sw_version) if data else None
        if sw_version:
            info["sw_version"] = sw_version
        if data and data.board_revision:
            info["hw_version"] = data.board_revision
        elif data and data.esp_sw_version:
            info["hw_version"] = f"ESP {data.esp_sw_version}"
        return info
