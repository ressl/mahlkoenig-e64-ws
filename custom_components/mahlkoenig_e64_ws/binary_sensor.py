"""Binary sensor platform for Mahlkönig E64 WS."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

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


def _wss_driver_data(data: E64WsCoordinatorData) -> dict[str, Any]:
    raw = data.local_wss.driver_state
    if isinstance(raw, dict) and isinstance(raw.get("data"), dict):
        return raw["data"]
    return {}


def _is_burr_replacement_due(
    coord: MahlkoenigE64WsCoordinator, data: E64WsCoordinatorData
) -> bool:
    """Return True when burr health is at or below threshold (including 0.0% at >= 250 h)."""
    cloud_health = data.device_status.get("discHealth")
    cloud_usage = data.device_status.get("discUsageTime")
    if (
        isinstance(cloud_health, (int, float))
        and not isinstance(cloud_health, bool)
        and (
            float(cloud_health) > 0
            or (
                isinstance(cloud_usage, (int, float))
                and not isinstance(cloud_usage, bool)
                and float(cloud_usage) > 0
                and data.local_db is None
            )
        )
    ):
        return float(cloud_health) <= coord.burr_health_threshold
    if data.local_db is not None and data.local_db.disc_health_pct is not None:
        return float(data.local_db.disc_health_pct) <= coord.burr_health_threshold
    return False


@dataclass(frozen=True, kw_only=True)
class E64WsBinarySensorDescription(BinarySensorEntityDescription):
    """Binary sensor description for Mahlkönig E64 WS."""

    value_fn: Callable[[MahlkoenigE64WsCoordinator, E64WsCoordinatorData], bool | None]
    attrs_fn: Callable[[E64WsCoordinatorData], dict[str, Any] | None] | None = None
    requires_cloud: bool = False
    requires_gbs: bool = False
    requires_local_wss: bool = False
    requires_cloud_or_local_wss: bool = False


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
        key="local_wss_stream_active",
        translation_key="local_wss_stream_active",
        device_class=BinarySensorDeviceClass.RUNNING,
        entity_category=EntityCategory.DIAGNOSTIC,
        requires_local_wss=True,
        value_fn=lambda _c, d: d.local_wss.stream_active,
    ),
    E64WsBinarySensorDescription(
        key="hardware_fault",
        translation_key="hardware_fault",
        device_class=BinarySensorDeviceClass.PROBLEM,
        entity_category=EntityCategory.DIAGNOSTIC,
        requires_local_wss=True,
        value_fn=lambda _c, d: bool(d.hardware_faults) if d.local_wss.connected else None,
        attrs_fn=lambda d: (
            {
                "faults": d.hardware_faults,
                "dd_sensor_failed": _wss_driver_data(d).get("ddSensorFailed"),
                "ntc1_failed": _wss_driver_data(d).get("ntc1Failed"),
                "fan1_failed": _wss_driver_data(d).get("fan1Failed"),
                "fan2_failed": _wss_driver_data(d).get("fan2Failed"),
                "esp_uart_failed": _wss_driver_data(d).get("espUartFailed"),
                "esp_fuse_failed": _wss_driver_data(d).get("espFuseFailed"),
                "shift_compensation_failed": _wss_driver_data(d).get("shiftCompensationFailed"),
            }
            if d.local_wss.connected
            else None
        ),
    ),
    E64WsBinarySensorDescription(
        key="esp_alive",
        translation_key="esp_alive",
        device_class=BinarySensorDeviceClass.CONNECTIVITY,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        requires_local_wss=True,
        value_fn=lambda _c, d: (
            bool(_wss_driver_data(d)["espAlive"])
            if d.local_wss.connected and "espAlive" in _wss_driver_data(d)
            else None
        ),
    ),
    E64WsBinarySensorDescription(
        key="esp_update_required",
        translation_key="esp_update_required",
        device_class=BinarySensorDeviceClass.UPDATE,
        entity_category=EntityCategory.DIAGNOSTIC,
        requires_local_wss=True,
        value_fn=lambda _c, d: (
            bool(_wss_driver_data(d)["espUpdateRequired"])
            if d.local_wss.connected and "espUpdateRequired" in _wss_driver_data(d)
            else None
        ),
    ),
    E64WsBinarySensorDescription(
        key="overheat_warning",
        translation_key="overheat_warning",
        device_class=BinarySensorDeviceClass.HEAT,
        requires_local_wss=True,
        value_fn=lambda _c, d: (
            bool(
                _wss_driver_data(d).get("overheatNtc1") is True
                or (
                    _wss_driver_data(d).get("overheatNtc2") is True
                    and _wss_driver_data(d).get("ntc2Failed") is not True
                )
            )
            if d.local_wss.connected and _wss_driver_data(d)
            else None
        ),
    ),
    E64WsBinarySensorDescription(
        key="portafilter_detection_enabled",
        translation_key="portafilter_detection_enabled",
        icon="mdi:coffee-maker-outline",
        entity_category=EntityCategory.DIAGNOSTIC,
        requires_local_wss=True,
        value_fn=lambda _c, d: (
            d.local_db.portafilter_detection_enabled if d.local_db is not None else None
        ),
        attrs_fn=lambda d: (
            {"portafilters": d.local_db.portafilters}
            if d.local_db is not None
            else None
        ),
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
        requires_cloud_or_local_wss=True,
        value_fn=lambda _c, d: d.active_error_count > 0,
    ),
    E64WsBinarySensorDescription(
        key="burr_replacement_due",
        translation_key="burr_replacement_due",
        device_class=BinarySensorDeviceClass.PROBLEM,
        requires_cloud_or_local_wss=True,
        value_fn=_is_burr_replacement_due,
    ),
    E64WsBinarySensorDescription(
        key="last_grind_successful",
        translation_key="last_grind_successful",
        icon="mdi:check-circle-outline",
        entity_category=EntityCategory.DIAGNOSTIC,
        requires_cloud_or_local_wss=True,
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
        if desc.requires_cloud_or_local_wss and not (
            coordinator.cloud_enabled or coordinator.local_wss_enabled
        ):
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

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        if not self.coordinator.data or not self.entity_description.attrs_fn:
            return None
        return self.entity_description.attrs_fn(self.coordinator.data)
