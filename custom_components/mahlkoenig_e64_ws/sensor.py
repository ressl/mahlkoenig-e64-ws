"""Sensor platform for Mahlkönig E64 WS."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    PERCENTAGE,
    EntityCategory,
    UnitOfMass,
    UnitOfTemperature,
    UnitOfTime,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util import dt as dt_util

from .coordinator import E64WsCoordinatorData, MahlkoenigE64WsCoordinator
from .entity import MahlkoenigE64WsEntity

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class E64WsSensorDescription(SensorEntityDescription):
    """Sensor description with value extractor & optional attributes/path filter."""

    value_fn: Callable[[E64WsCoordinatorData], Any]
    attrs_fn: Callable[[E64WsCoordinatorData], dict[str, Any] | None] | None = None
    requires_cloud: bool = False
    requires_gbs: bool = False
    requires_local_wss: bool = False


def _seconds_to_hours(val: Any) -> float | None:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return None
    return round(float(val) / 3600.0, 2)


def _best_grind_setting(data: E64WsCoordinatorData) -> float | None:
    """Prefer real-time local WSS burr distance (µm) when available, else last cloud grind."""
    if data.local_wss.connected and data.local_wss.live_dd_um is not None:
        return data.local_wss.live_dd_um
    if data.latest_grind and data.latest_grind.grind_setting_um is not None:
        return float(data.latest_grind.grind_setting_um)
    return None


def _wss_driver_data(data: E64WsCoordinatorData) -> dict[str, Any]:
    raw = data.local_wss.driver_state
    if isinstance(raw, dict) and isinstance(raw.get("data"), dict):
        return raw["data"]
    return {}


def _best_motor_temp(data: E64WsCoordinatorData) -> float | None:
    """Prefer live local WSS NTC1 temperature (°C) when valid, else Sync Cloud."""
    wss = _wss_driver_data(data)
    ntc1 = wss.get("ntc1TempDegC")
    if (
        data.local_wss.connected
        and isinstance(ntc1, (int, float))
        and not isinstance(ntc1, bool)
        and -20.0 < float(ntc1) < 150.0
    ):
        return round(float(ntc1), 1)
    cloud_temp = data.device_status.get("motorTemperature")
    if isinstance(cloud_temp, (int, float)) and not isinstance(cloud_temp, bool):
        return float(cloud_temp)
    return None


def _dose_attributes(data: E64WsCoordinatorData) -> dict[str, Any] | None:
    g = data.latest_grind
    if not g:
        return None
    return {
        "event_uuid": g.event_uuid,
        "recipe_index": g.recipe_index,
        "recipe_mode": g.recipe_mode,
        "recipe_type": g.recipe_type,
        "filter_type": g.filter_type,
        "trigger_mode": g.trigger_mode,
        "successful": g.successful,
        "m2m_linked": g.m2m_linked,
        "cloud_recipe_id": g.cloud_recipe_id,
    }


def _grind_setting_attributes(data: E64WsCoordinatorData) -> dict[str, Any] | None:
    source = (
        "local_wss"
        if data.local_wss.connected and data.local_wss.live_dd_um is not None
        else "sync_cloud"
    )
    return {
        "source": source,
        "live_wss_um": data.local_wss.live_dd_um,
        "last_cloud_grind_um": data.latest_grind.grind_setting_um if data.latest_grind else None,
        "target_um": data.latest_grind.grind_setting_target_um if data.latest_grind else None,
    }


def _gbs_phase_attributes(data: E64WsCoordinatorData) -> dict[str, Any] | None:
    if not data.gbs_enabled:
        return {"enabled": False}
    return {
        "server_running": data.gbs_server_running,
        "server_error": data.gbs_server_error,
        "port": data.gbs_port,
        "grinder_ip": data.gbs.get("grinder_ip"),
        "poll_count": data.gbs.get("poll_count", 0),
        "elapsed_s": data.gbs.get("elapsed_s", 0.0),
        "target_weight_g": data.gbs.get("target_weight_g"),
        "filter_id": data.gbs.get("filter_id"),
        "last_reported_source": data.gbs.get("last_reported_source"),
        "last_reported_in_range": data.gbs.get("last_reported_in_range"),
    }


def _disc_health_attributes(data: E64WsCoordinatorData) -> dict[str, Any] | None:
    st = data.device_status
    if not st:
        return None
    return {
        "disc_usage_seconds": st.get("discUsageTime"),
        "motor_on_seconds": st.get("motorOnTime"),
        "hmi_sw_version": st.get("hmiSwVersion"),
        "esp_sw_version": st.get("espSwVersion"),
        "bundle_version": st.get("bundleVersion"),
    }


SENSORS: tuple[E64WsSensorDescription, ...] = (
    # ── Core Grinding Telemetry ──────────────────────────────────────────────
    E64WsSensorDescription(
        key="grind_setting",
        translation_key="grind_setting",
        icon="mdi:grain",
        native_unit_of_measurement="µm",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=_best_grind_setting,
        attrs_fn=_grind_setting_attributes,
    ),
    E64WsSensorDescription(
        key="grind_setting_live",
        translation_key="grind_setting_live",
        icon="mdi:dialpad",
        native_unit_of_measurement="µm",
        state_class=SensorStateClass.MEASUREMENT,
        requires_local_wss=True,
        value_fn=lambda d: d.local_wss.live_dd_um,
    ),
    E64WsSensorDescription(
        key="live_scale_weight",
        translation_key="live_scale_weight",
        native_unit_of_measurement=UnitOfMass.GRAMS,
        device_class=SensorDeviceClass.WEIGHT,
        state_class=SensorStateClass.MEASUREMENT,
        requires_local_wss=True,
        value_fn=lambda d: (
            round(float(_wss_driver_data(d)["grindCurrentWeightGr"]), 1)
            if d.local_wss.connected
            and isinstance(_wss_driver_data(d).get("grindCurrentWeightGr"), (int, float))
            else None
        ),
    ),
    E64WsSensorDescription(
        key="live_grinder_state",
        translation_key="live_grinder_state",
        icon="mdi:state-machine",
        requires_local_wss=True,
        value_fn=lambda d: (
            str(_wss_driver_data(d)["grindState"])
            if d.local_wss.connected and _wss_driver_data(d).get("grindState")
            else None
        ),
    ),
    E64WsSensorDescription(
        key="dose_weight",
        translation_key="dose_weight",
        icon="mdi:scale",
        native_unit_of_measurement=UnitOfMass.GRAMS,
        device_class=SensorDeviceClass.WEIGHT,
        state_class=SensorStateClass.MEASUREMENT,
        requires_cloud=True,
        value_fn=lambda d: d.latest_grind.dose_g if d.latest_grind else None,
        attrs_fn=_dose_attributes,
    ),
    E64WsSensorDescription(
        key="dose_deviation",
        translation_key="dose_deviation",
        icon="mdi:scale-unbalanced",
        native_unit_of_measurement=UnitOfMass.GRAMS,
        state_class=SensorStateClass.MEASUREMENT,
        requires_cloud=True,
        value_fn=lambda d: d.latest_grind.dose_deviation_g if d.latest_grind else None,
    ),
    E64WsSensorDescription(
        key="grind_setting_deviation",
        translation_key="grind_setting_deviation",
        icon="mdi:delta",
        native_unit_of_measurement="µm",
        state_class=SensorStateClass.MEASUREMENT,
        requires_cloud=True,
        value_fn=lambda d: d.latest_grind.grind_setting_deviation_um if d.latest_grind else None,
    ),
    E64WsSensorDescription(
        key="grind_time",
        translation_key="grind_time",
        icon="mdi:timer-outline",
        native_unit_of_measurement=UnitOfTime.SECONDS,
        device_class=SensorDeviceClass.DURATION,
        state_class=SensorStateClass.MEASUREMENT,
        requires_cloud=True,
        value_fn=lambda d: d.latest_grind.grind_time_s if d.latest_grind else None,
    ),
    E64WsSensorDescription(
        key="last_grind",
        translation_key="last_grind",
        icon="mdi:clock-check-outline",
        device_class=SensorDeviceClass.TIMESTAMP,
        requires_cloud=True,
        value_fn=lambda d: d.latest_grind.timestamp if d.latest_grind else None,
    ),
    # ── Sync Scale / Paired Brew Telemetry ───────────────────────────────────
    E64WsSensorDescription(
        key="yield_weight",
        translation_key="yield_weight",
        icon="mdi:coffee-outline",
        native_unit_of_measurement=UnitOfMass.GRAMS,
        device_class=SensorDeviceClass.WEIGHT,
        state_class=SensorStateClass.MEASUREMENT,
        requires_cloud=True,
        value_fn=lambda d: d.latest_grind.yield_g if d.latest_grind else None,
    ),
    E64WsSensorDescription(
        key="shot_time",
        translation_key="shot_time",
        icon="mdi:timer-sand",
        native_unit_of_measurement=UnitOfTime.SECONDS,
        device_class=SensorDeviceClass.DURATION,
        state_class=SensorStateClass.MEASUREMENT,
        requires_cloud=True,
        value_fn=lambda d: d.latest_grind.shot_time_s if d.latest_grind else None,
    ),
    E64WsSensorDescription(
        key="brew_ratio",
        translation_key="brew_ratio",
        icon="mdi:division",
        state_class=SensorStateClass.MEASUREMENT,
        requires_cloud=True,
        value_fn=lambda d: d.latest_grind.brew_ratio if d.latest_grind else None,
    ),
    E64WsSensorDescription(
        key="shot_quality",
        translation_key="shot_quality",
        icon="mdi:star-check-outline",
        entity_category=EntityCategory.DIAGNOSTIC,
        requires_cloud=True,
        value_fn=lambda d: d.latest_grind.shot_quality_overall if d.latest_grind else None,
    ),
    E64WsSensorDescription(
        key="shot_quality_brew_time",
        translation_key="shot_quality_brew_time",
        icon="mdi:timer-check-outline",
        entity_category=EntityCategory.DIAGNOSTIC,
        requires_cloud=True,
        value_fn=lambda d: d.latest_grind.shot_quality_brew_time if d.latest_grind else None,
    ),
    E64WsSensorDescription(
        key="shot_quality_grind_weight",
        translation_key="shot_quality_grind_weight",
        icon="mdi:scale-balance",
        entity_category=EntityCategory.DIAGNOSTIC,
        requires_cloud=True,
        value_fn=lambda d: d.latest_grind.shot_quality_grind_weight if d.latest_grind else None,
    ),
    # ── Recipe Context & Targets ─────────────────────────────────────────────
    E64WsSensorDescription(
        key="dose_target",
        translation_key="dose_target",
        icon="mdi:bullseye-arrow",
        entity_category=EntityCategory.DIAGNOSTIC,
        native_unit_of_measurement=UnitOfMass.GRAMS,
        device_class=SensorDeviceClass.WEIGHT,
        requires_cloud=True,
        value_fn=lambda d: d.latest_grind.dose_target_g if d.latest_grind else None,
    ),
    E64WsSensorDescription(
        key="grind_setting_target",
        translation_key="grind_setting_target",
        icon="mdi:target",
        entity_category=EntityCategory.DIAGNOSTIC,
        native_unit_of_measurement="µm",
        requires_cloud=True,
        value_fn=lambda d: d.latest_grind.grind_setting_target_um if d.latest_grind else None,
    ),
    E64WsSensorDescription(
        key="brew_time_target",
        translation_key="brew_time_target",
        icon="mdi:timer-sand-complete",
        entity_category=EntityCategory.DIAGNOSTIC,
        native_unit_of_measurement=UnitOfTime.SECONDS,
        device_class=SensorDeviceClass.DURATION,
        requires_cloud=True,
        value_fn=lambda d: d.latest_grind.brew_time_target_s if d.latest_grind else None,
    ),
    E64WsSensorDescription(
        key="grind_time_target",
        translation_key="grind_time_target",
        icon="mdi:timer-cog-outline",
        entity_category=EntityCategory.DIAGNOSTIC,
        native_unit_of_measurement=UnitOfTime.SECONDS,
        device_class=SensorDeviceClass.DURATION,
        requires_cloud=True,
        value_fn=lambda d: d.latest_grind.grind_time_target_s if d.latest_grind else None,
    ),
    E64WsSensorDescription(
        key="recipe_mode",
        translation_key="recipe_mode",
        icon="mdi:cog-sync-outline",
        entity_category=EntityCategory.DIAGNOSTIC,
        requires_cloud=True,
        value_fn=lambda d: d.latest_grind.recipe_mode if d.latest_grind else None,
    ),
    E64WsSensorDescription(
        key="recipe_index",
        translation_key="recipe_index",
        icon="mdi:format-list-numbered",
        entity_category=EntityCategory.DIAGNOSTIC,
        requires_cloud=True,
        value_fn=lambda d: d.latest_grind.recipe_index if d.latest_grind else None,
    ),
    E64WsSensorDescription(
        key="cloud_recipes_count",
        translation_key="cloud_recipes_count",
        icon="mdi:book-open-variant",
        entity_category=EntityCategory.DIAGNOSTIC,
        state_class=SensorStateClass.MEASUREMENT,
        requires_cloud=True,
        value_fn=lambda d: len(d.cloud_recipes),
    ),
    # ── Hardware Health, Wear & Counters ─────────────────────────────────────
    E64WsSensorDescription(
        key="disc_health",
        translation_key="disc_health",
        icon="mdi:disc",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        requires_cloud=True,
        value_fn=lambda d: d.device_status.get("discHealth"),
        attrs_fn=_disc_health_attributes,
    ),
    E64WsSensorDescription(
        key="disc_usage_time",
        translation_key="disc_usage_time",
        icon="mdi:clock-outline",
        entity_category=EntityCategory.DIAGNOSTIC,
        native_unit_of_measurement=UnitOfTime.HOURS,
        device_class=SensorDeviceClass.DURATION,
        state_class=SensorStateClass.TOTAL_INCREASING,
        requires_cloud=True,
        value_fn=lambda d: _seconds_to_hours(d.device_status.get("discUsageTime")),
    ),
    E64WsSensorDescription(
        key="motor_temperature",
        translation_key="motor_temperature",
        icon="mdi:thermometer",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=_best_motor_temp,
    ),
    E64WsSensorDescription(
        key="motor_on_time",
        translation_key="motor_on_time",
        icon="mdi:engine-outline",
        entity_category=EntityCategory.DIAGNOSTIC,
        native_unit_of_measurement=UnitOfTime.HOURS,
        device_class=SensorDeviceClass.DURATION,
        state_class=SensorStateClass.TOTAL_INCREASING,
        requires_cloud=True,
        value_fn=lambda d: _seconds_to_hours(d.device_status.get("motorOnTime")),
    ),
    E64WsSensorDescription(
        key="grinds_today",
        translation_key="grinds_today",
        icon="mdi:counter",
        state_class=SensorStateClass.TOTAL_INCREASING,
        requires_cloud=True,
        value_fn=lambda d: d.grinds_today,
    ),
    E64WsSensorDescription(
        key="coffee_ground_today",
        translation_key="coffee_ground_today",
        icon="mdi:seed-outline",
        native_unit_of_measurement=UnitOfMass.GRAMS,
        device_class=SensorDeviceClass.WEIGHT,
        state_class=SensorStateClass.TOTAL_INCREASING,
        requires_cloud=True,
        value_fn=lambda d: d.coffee_ground_today_g,
    ),
    E64WsSensorDescription(
        key="total_grinds",
        translation_key="total_grinds",
        icon="mdi:sigma",
        state_class=SensorStateClass.TOTAL_INCREASING,
        requires_cloud=True,
        value_fn=lambda d: d.quick_stats.get("totalGrinds"),
    ),
    E64WsSensorDescription(
        key="total_shots",
        translation_key="total_shots",
        icon="mdi:cup-outline",
        state_class=SensorStateClass.TOTAL_INCREASING,
        requires_cloud=True,
        value_fn=lambda d: d.quick_stats.get("totalShots"),
    ),
    E64WsSensorDescription(
        key="shots_on_target",
        translation_key="shots_on_target",
        icon="mdi:check-decagram-outline",
        state_class=SensorStateClass.TOTAL_INCREASING,
        requires_cloud=True,
        value_fn=lambda d: d.quick_stats.get("shotsOnTarget"),
    ),
    E64WsSensorDescription(
        key="active_errors",
        translation_key="active_errors",
        icon="mdi:alert-circle-outline",
        entity_category=EntityCategory.DIAGNOSTIC,
        state_class=SensorStateClass.MEASUREMENT,
        requires_cloud=True,
        value_fn=lambda d: d.active_error_count,
    ),
    E64WsSensorDescription(
        key="last_error",
        translation_key="last_error",
        icon="mdi:alert-outline",
        entity_category=EntityCategory.DIAGNOSTIC,
        requires_cloud=True,
        value_fn=lambda d: d.last_error_text or "none",
    ),
    E64WsSensorDescription(
        key="unread_notifications",
        translation_key="unread_notifications",
        icon="mdi:bell-badge-outline",
        entity_category=EntityCategory.DIAGNOSTIC,
        state_class=SensorStateClass.MEASUREMENT,
        requires_cloud=True,
        value_fn=lambda d: d.unread_notifications,
    ),
    # ── Local Grind-by-Sync (Xenia M2M Server) ───────────────────────────────
    E64WsSensorDescription(
        key="gbs_phase",
        translation_key="gbs_phase",
        device_class=SensorDeviceClass.ENUM,
        options=["idle", "running", "finishing", "disabled"],
        requires_gbs=True,
        value_fn=lambda d: d.gbs.get("phase", "idle") if d.gbs_enabled else "disabled",
        attrs_fn=_gbs_phase_attributes,
    ),
    E64WsSensorDescription(
        key="gbs_target_weight",
        translation_key="gbs_target_weight",
        icon="mdi:weight-gram",
        native_unit_of_measurement=UnitOfMass.GRAMS,
        device_class=SensorDeviceClass.WEIGHT,
        state_class=SensorStateClass.MEASUREMENT,
        requires_gbs=True,
        value_fn=lambda d: d.gbs.get("target_weight_g"),
    ),
    E64WsSensorDescription(
        key="gbs_filter",
        translation_key="gbs_filter",
        icon="mdi:filter-outline",
        entity_category=EntityCategory.DIAGNOSTIC,
        requires_gbs=True,
        value_fn=lambda d: d.gbs.get("filter_id"),
    ),
    E64WsSensorDescription(
        key="gbs_last_reported_time",
        translation_key="gbs_last_reported_time",
        icon="mdi:timer-play-outline",
        native_unit_of_measurement=UnitOfTime.SECONDS,
        device_class=SensorDeviceClass.DURATION,
        state_class=SensorStateClass.MEASUREMENT,
        requires_gbs=True,
        value_fn=lambda d: d.gbs.get("last_reported_time_s"),
    ),
    E64WsSensorDescription(
        key="gbs_last_reported_weight",
        translation_key="gbs_last_reported_weight",
        icon="mdi:cup-water",
        native_unit_of_measurement=UnitOfMass.GRAMS,
        device_class=SensorDeviceClass.WEIGHT,
        state_class=SensorStateClass.MEASUREMENT,
        requires_gbs=True,
        value_fn=lambda d: d.gbs.get("last_reported_weight_g"),
    ),
    E64WsSensorDescription(
        key="gbs_grinder_ip",
        translation_key="gbs_grinder_ip",
        icon="mdi:ip-network-outline",
        entity_category=EntityCategory.DIAGNOSTIC,
        requires_gbs=True,
        value_fn=lambda d: d.gbs.get("grinder_ip"),
    ),
    E64WsSensorDescription(
        key="gbs_last_poll",
        translation_key="gbs_last_poll",
        icon="mdi:lan-check",
        entity_category=EntityCategory.DIAGNOSTIC,
        device_class=SensorDeviceClass.TIMESTAMP,
        requires_gbs=True,
        value_fn=lambda d: (
            dt_util.parse_datetime(d.gbs["last_poll"])
            if isinstance(d.gbs.get("last_poll"), str)
            else None
        ),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry[MahlkoenigE64WsCoordinator],
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Mahlkönig E64 WS sensors for all enabled paths."""
    coordinator = entry.runtime_data
    entities: list[MahlkoenigE64WsSensor] = []
    for desc in SENSORS:
        if desc.requires_cloud and not coordinator.cloud_enabled:
            continue
        if desc.requires_gbs and not coordinator.gbs_enabled:
            continue
        if desc.requires_local_wss and not coordinator.local_wss_enabled:
            continue
        entities.append(MahlkoenigE64WsSensor(coordinator, desc))
    async_add_entities(entities)


class MahlkoenigE64WsSensor(MahlkoenigE64WsEntity, SensorEntity):
    """Sensor entity backed by the unified E64 WS coordinator."""

    entity_description: E64WsSensorDescription
    _unrecorded_attributes = frozenset({"poll_count", "elapsed_s"})

    def __init__(
        self,
        coordinator: MahlkoenigE64WsCoordinator,
        description: E64WsSensorDescription,
    ) -> None:
        super().__init__(coordinator, f"sensor_{description.key}")
        self.entity_description = description

    @property
    def native_value(self) -> Any:
        if not self.coordinator.data:
            return None
        return self.entity_description.value_fn(self.coordinator.data)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        if not self.coordinator.data or not self.entity_description.attrs_fn:
            return None
        return self.entity_description.attrs_fn(self.coordinator.data)
