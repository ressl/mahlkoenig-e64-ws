"""Update platform tracking Mahlkönig E64 WS firmware availability."""

from __future__ import annotations

from homeassistant.components.update import UpdateDeviceClass, UpdateEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .coordinator import MahlkoenigE64WsCoordinator
from .entity import MahlkoenigE64WsEntity

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry[MahlkoenigE64WsCoordinator],
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the E64 WS firmware update entity (when Sync Cloud is enabled)."""
    coordinator = entry.runtime_data
    if not coordinator.cloud_enabled:
        return
    async_add_entities([E64WsFirmwareUpdateEntity(coordinator)])


class E64WsFirmwareUpdateEntity(MahlkoenigE64WsEntity, UpdateEntity):
    """Compare installed E64 WS firmware against latest Mahlkönig Sync release."""

    _attr_translation_key = "firmware"
    _attr_device_class = UpdateDeviceClass.FIRMWARE

    def __init__(self, coordinator: MahlkoenigE64WsCoordinator) -> None:
        super().__init__(coordinator, "update_firmware")

    @property
    def installed_version(self) -> str | None:
        if not self.coordinator.data:
            return None
        return self.coordinator.data.bundle_version or self.coordinator.data.hmi_sw_version

    @property
    def latest_version(self) -> str | None:
        if not self.coordinator.data:
            return None
        return self.coordinator.data.latest_firmware_version or self.installed_version

    @property
    def release_summary(self) -> str | None:
        if not self.coordinator.data or not self.coordinator.data.latest_firmware_notes:
            return None
        return self.coordinator.data.latest_firmware_notes[:255]

    @property
    def release_url(self) -> str | None:
        if not self.coordinator.data:
            return None
        return self.coordinator.data.latest_firmware_url
