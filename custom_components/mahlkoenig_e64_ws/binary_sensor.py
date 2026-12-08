"""Binary sensor platform for Mahlkönig E64 WS."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .coordinator import E64WsCoordinatorData, MahlkoenigE64WsCoordinator
from .entity import MahlkoenigE64WsEntity

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class E64WsBinarySensorDescription(BinarySensorEntityDescription):
    """Binary sensor description for Mahlkönig E64 WS."""

    value_fn: Callable[[MahlkoenigE64WsCoordinator, E64WsCoordinatorData], bool | None]
    requires_cloud: bool = False
    requires_gbs: bool = False
    requires_local_wss: bool = False


BINARY_SENSORS: tuple[E64WsBinarySensorDescription, ...] = (
    E64WsBinarySensorDescription(
        key="cloud_connected",
        translation_key="cloud_connected",
        device_class=BinarySensorDeviceClass.CONNECTIVITY,
        entity_category=EntityCategory.DIAGNOSTIC,
        requires_cloud=True,
        value_fn=lambda _c, d: d.cloud_connected,
    ),
    E64WsBinarySensorDescription(
        key="gbs_grinder_connected",
        translation_key="gbs_grinder_connected",
        device_class=BinarySensorDeviceClass.CONNECTIVITY,
        requires_gbs=True,
        value_fn=lambda _c, d: bool(d.gbs.get("connected", False)),
    ),
    E64WsBinarySensorDescription(
        key="gbs_shot_running",
        translation_key="gbs_shot_running",
        device_class=BinarySensorDeviceClass.RUNNING,
        requires_gbs=True,
        value_fn=lambda _c, d: bool(d.gbs.get("shot_running", False)),
    ),
    E64WsBinarySensorDescription(
        key="machine_ready_for_gbs",
        translation_key="machine_ready_for_gbs",
        icon="mdi:coffee-maker-check-outline",
        requires_gbs=True,
        value_fn=lambda _c, d: bool(d.gbs.get("machine_ready", False)),
    ),
    E64WsBinarySensorDescription(
        key="local_wss_connected",
        translation_key="local_wss_connected",
        device_class=BinarySensorDeviceClass.CONNECTIVITY,
        entity_category=EntityCategory.DIAGNOSTIC,
        requires_local_wss=True,
        value_fn=lambda _c, d: d.local_wss.connected,
    ),
    E64WsBinarySensorDescription(
        key="standby_active",
        translation_key="standby_active",
        icon="mdi:power-sleep",
        requires_cloud=True,
        value_fn=lambda _c, d: (
            bool(d.device_status["standbyActive"])
            if "standbyActive" in d.device_status
            else None
        ),
    ),
    E64WsBinarySensorDescription(
        key="has_active_error",
        translation_key="has_active_error",
        device_class=BinarySensorDeviceClass.PROBLEM,
        requires_cloud=True,
        value_fn=lambda _c, d: d.active_error_count > 0,
    ),
    E64WsBinarySensorDescription(
        key="burr_replacement_due",
        translation_key="burr_replacement_due",
        device_class=BinarySensorDeviceClass.PROBLEM,
        requires_cloud=True,
        value_fn=lambda c, d: (
            0 < int(d.device_status["discHealth"]) <= c.burr_health_threshold
            if isinstance(d.device_status.get("discHealth"), (int, float))
            else False
        ),
    ),
    E64WsBinarySensorDescription(
        key="last_grind_successful",
        translation_key="last_grind_successful",
        icon="mdi:check-circle-outline",
        entity_category=EntityCategory.DIAGNOSTIC,
        requires_cloud=True,
        value_fn=lambda _c, d: d.latest_grind.successful if d.latest_grind else None,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry[MahlkoenigE64WsCoordinator],
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Mahlkönig E64 WS binary sensors."""
    coordinator = entry.runtime_data
    entities: list[MahlkoenigE64WsBinarySensor] = []
    for desc in BINARY_SENSORS:
        if desc.requires_cloud and not coordinator.cloud_enabled:
            continue
        if desc.requires_gbs and not coordinator.gbs_enabled:
            continue
        if desc.requires_local_wss and not coordinator.local_wss_enabled:
            continue
        entities.append(MahlkoenigE64WsBinarySensor(coordinator, desc))
    async_add_entities(entities)


class MahlkoenigE64WsBinarySensor(MahlkoenigE64WsEntity, BinarySensorEntity):
    """Binary sensor entity for Mahlkönig E64 WS."""

    entity_description: E64WsBinarySensorDescription

    def __init__(
        self,
        coordinator: MahlkoenigE64WsCoordinator,
        description: E64WsBinarySensorDescription,
    ) -> None:
        super().__init__(coordinator, f"binary_sensor_{description.key}")
        self.entity_description = description

    @property
    def is_on(self) -> bool | None:
        if not self.coordinator.data:
            return None
        return self.entity_description.value_fn(self.coordinator, self.coordinator.data)
