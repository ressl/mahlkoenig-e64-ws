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
    REVOLUTIONS_PER_MINUTE,
    SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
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
    requires_cloud_or_local_wss: bool = False


def _seconds_to_hours(val: Any) -> float | None:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return None
    return round(float(val) / 3600.0, 2)


def _wss_driver_data(data: E64WsCoordinatorData) -> dict[str, Any]:
    raw = data.local_wss.driver_state
    if isinstance(raw, dict) and isinstance(raw.get("data"), dict):
        return raw["data"]
    return {}


def _wss_driver_config(data: E64WsCoordinatorData) -> dict[str, Any]:
    raw = data.local_wss.driver_config
    if isinstance(raw, dict) and isinstance(raw.get("data"), dict):
        return raw["data"]
    return {}


def _best_grind_setting(data: E64WsCoordinatorData) -> float | None:
    """Prefer real-time local WSS burr distance (µm) when available, else latest grind."""
    if data.local_wss.connected and data.local_wss.live_dd_um is not None:
        return data.local_wss.live_dd_um
    if data.latest_grind and data.latest_grind.grind_setting_um is not None:
        return float(data.latest_grind.grind_setting_um)
    return None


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


def _best_motor_on_hours(data: E64WsCoordinatorData) -> float | None:
    """Monotonic motor runtime (hours) across Sync Cloud motorOnTime and Local DB total grind time."""
    cloud_s = data.device_status.get("motorOnTime")
    cloud_valid = (
        float(cloud_s)
        if isinstance(cloud_s, (int, float)) and not isinstance(cloud_s, bool) and float(cloud_s) > 0
        else None
    )
    local_valid = (
        float(data.local_db.total_grind_time_s)
        if data.local_db is not None and data.local_db.total_grind_time_s > 0
        else None
    )
    if cloud_valid is not None and local_valid is not None:
        return round(max(cloud_valid, local_valid) / 3600.0, 2)
    if local_valid is not None:
        return round(local_valid / 3600.0, 2)
    if cloud_valid is not None:
        return _seconds_to_hours(cloud_valid)
    return _seconds_to_hours(cloud_s)


def _best_total_grinds(data: E64WsCoordinatorData) -> int | None:
    """Monotonic total grinds across Local SQLite DB and Cloud quick-stats (avoids TOTAL_INCREASING dips)."""
    local_cnt = data.local_db.total_grinds if data.local_db is not None else None
    raw_cloud = data.quick_stats.get("totalGrinds")
    cloud_cnt = (
        int(raw_cloud)
        if isinstance(raw_cloud, (int, float)) and not isinstance(raw_cloud, bool)
        else None
    )
    if local_cnt is not None and cloud_cnt is not None:
        return max(local_cnt, cloud_cnt)
    if local_cnt is not None:
        return local_cnt
    return cloud_cnt


def _best_recipe_index(data: E64WsCoordinatorData) -> int | None:
    if data.local_db is not None and data.local_db.selected_recipe_index is not None:
        return data.local_db.selected_recipe_index
    if data.latest_grind and data.latest_grind.recipe_index is not None:
        return data.latest_grind.recipe_index
    return None


def _best_overshoot_weight(data: E64WsCoordinatorData) -> float | None:
    wss = _wss_driver_data(data)
    val = wss.get("overshootWeightGr")
    if data.local_wss.connected and isinstance(val, (int, float)) and not isinstance(val, bool):
        return round(float(val), 3)
    if data.local_db is not None and data.local_db.overshoot_weight_g is not None:
        return data.local_db.overshoot_weight_g
    return None


def _best_calibration_date(data: E64WsCoordinatorData) -> str | None:
    if data.local_db is not None and data.local_db.last_gbw_calibration_date:
        return data.local_db.last_gbw_calibration_date
    val = data.device_settings.get("Gbw.LastGbwCalibrationDate")
    return str(val).strip() if isinstance(val, str) and val.strip() else None


def _dose_attributes(data: E64WsCoordinatorData) -> dict[str, Any] | None:
    g = data.latest_grind
    if not g:
        return None
    return {
        "source": g.source,
        "event_uuid": g.event_uuid,
        "recipe_index": g.recipe_index,
        "recipe_mode": g.recipe_mode,
        "recipe_type": g.recipe_type,
        "filter_type": g.filter_type,
        "trigger_mode": g.trigger_mode,
        "successful": g.successful,
        "m2m_linked": g.m2m_linked,
        "cloud_recipe_id": g.cloud_recipe_id,
        "grind_time_noload_s": g.grind_time_noload_s,
    }


def _grind_setting_attributes(data: E64WsCoordinatorData) -> dict[str, Any] | None:
    if data.local_wss.connected and data.local_wss.live_dd_um is not None:
        source = "local_wss"
    elif data.latest_grind and data.latest_grind.source:
        source = data.latest_grind.source
    else:
        source = "sync_cloud"
    return {
        "source": source,
        "live_wss_um": data.local_wss.live_dd_um,
        "last_cloud_grind_um": (
            data.cloud_latest_grind.grind_setting_um
            if data.cloud_latest_grind
            else (data.latest_grind.grind_setting_um if data.latest_grind else None)
        ),
        "target_um": data.latest_grind.grind_setting_target_um if data.latest_grind else None,
        "gbs_predicted_um": data.local_db.gbs_predicted_um if data.local_db else None,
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
        "start_source": data.gbs.get("start_source"),
        "target_weight_g": data.gbs.get("target_weight_g"),
        "filter_id": data.gbs.get("filter_id"),
        "last_reported_source": data.gbs.get("last_reported_source"),
        "last_reported_in_range": data.gbs.get("last_reported_in_range"),
        "maro_sync_status": data.gbs.get("maro_sync_status"),
    }


def _best_disc_health(data: E64WsCoordinatorData) -> float | int | None:
    """Prefer positive Sync Cloud discHealth, falling back to Local DB 250h wear estimate."""
    cloud_val = data.device_status.get("discHealth")
    if (
        isinstance(cloud_val, (int, float))
        and not isinstance(cloud_val, bool)
        and float(cloud_val) > 0
    ):
        return cloud_val
    if data.local_db is not None and data.local_db.disc_health_pct is not None:
        return data.local_db.disc_health_pct
    return cloud_val if isinstance(cloud_val, (int, float)) and not isinstance(cloud_val, bool) else None


def _best_disc_usage_hours(data: E64WsCoordinatorData) -> float | None:
    """Prefer Sync Cloud discUsageTime when Cloud discHealth is active, else Local DB grind duration."""
    cloud_health = data.device_status.get("discHealth")
    cloud_s = data.device_status.get("discUsageTime")
    uses_cloud = (
        isinstance(cloud_health, (int, float))
        and not isinstance(cloud_health, bool)
        and float(cloud_health) > 0
        and isinstance(cloud_s, (int, float))
        and not isinstance(cloud_s, bool)
        and float(cloud_s) > 0
    )
    if uses_cloud:
        return _seconds_to_hours(cloud_s)
    if data.local_db is not None and data.local_db.disc_usage_s > 0:
        return round(data.local_db.disc_usage_s / 3600.0, 2)
    return _seconds_to_hours(cloud_s)


def _disc_health_attributes(data: E64WsCoordinatorData) -> dict[str, Any] | None:
    st = data.device_status
    cloud_val = st.get("discHealth")
    uses_cloud = (
        isinstance(cloud_val, (int, float))
        and not isinstance(cloud_val, bool)
        and float(cloud_val) > 0
    )
    source = (
        "sync_cloud"
        if uses_cloud
        else ("local_db_estimate" if data.local_db is not None else "sync_cloud")
    )
    attrs: dict[str, Any] = {
        "source": source,
        "disc_usage_seconds": (
            st.get("discUsageTime")
            if uses_cloud
            else (data.local_db.disc_usage_s if data.local_db is not None else st.get("discUsageTime"))
        ),
        "motor_on_seconds": st.get("motorOnTime"),
        "hmi_sw_version": data.hmi_sw_version or st.get("hmiSwVersion"),
        "esp_sw_version": data.esp_sw_version or st.get("espSwVersion"),
        "bundle_version": data.bundle_version or st.get("bundleVersion"),
    }
    if data.board_revision:
        attrs["board_revision"] = data.board_revision
    if data.rootfs_type:
        attrs["rootfs_type"] = data.rootfs_type
    return attrs


def _recipe_index_attributes(data: E64WsCoordinatorData) -> dict[str, Any] | None:
    if data.local_db is None or not data.local_db.recipes:
        return None
    return {
        "active_recipes": [
            {
                "slot": r.get("slot"),
                "mode": r.get("mode"),
                "type": r.get("type"),
                "dose_target_g": r.get("dose_target_g"),
                "grind_time_target_s": r.get("grind_time_target_s"),
                "coarseness_um": r.get("coarseness_um"),
                "gbs_target_um": r.get("gbs_target_um"),
            }
            for r in data.local_db.recipes
            if r.get("active")
        ]
    }


def _portafilter_attributes(data: E64WsCoordinatorData) -> dict[str, Any] | None:
    wss = _wss_driver_data(data)
    attrs: dict[str, Any] = {}
    final_w = wss.get("grindFinalWeightGr")
    if isinstance(final_w, (int, float)) and not isinstance(final_w, bool):
        attrs["grind_final_weight_g"] = round(float(final_w), 1)
    if data.local_db is not None:
        attrs["taught_portafilters"] = data.local_db.portafilters
        attrs["detection_enabled"] = data.local_db.portafilter_detection_enabled
    return attrs or None


def _agsa_attributes(data: E64WsCoordinatorData) -> dict[str, Any] | None:
    wss = _wss_driver_data(data)
    cfg = _wss_driver_config(data)
    attrs: dict[str, Any] = {}
    if "agsaHallSensorCounts" in wss:
        attrs["hall_sensor_counts"] = wss.get("agsaHallSensorCounts")
    if "ddSensorAngle" in wss:
        attrs["dd_sensor_angle"] = wss.get("ddSensorAngle")
    if cfg.get("gbsAlgorithm"):
        attrs["gbs_algorithm"] = cfg.get("gbsAlgorithm")
    if data.local_db is not None and data.local_db.agsa_upon_recipe_change is not None:
        attrs["agsa_upon_recipe_change"] = data.local_db.agsa_upon_recipe_change
    return attrs or None


def _fan_attributes(data: E64WsCoordinatorData, idx: int) -> dict[str, Any] | None:
    wss = _wss_driver_data(data)
    if not wss:
        return None
    attrs: dict[str, Any] = {
        "duty": wss.get(f"fan{idx}Duty"),
        "failed": wss.get(f"fan{idx}Failed"),
    }
    if idx == 1 and "fanTemperatureCtrlEnabled" in wss:
        attrs["temperature_ctrl_enabled"] = wss.get("fanTemperatureCtrlEnabled")
    return attrs


def _local_recipes_attributes(data: E64WsCoordinatorData) -> dict[str, Any] | None:
    if data.local_db is None:
        return None
    active_slots = [r["slot"] for r in data.local_db.recipes if r.get("active")]
    return {
        "active_slots": active_slots,
        "selected_slot": data.local_db.selected_recipe_index,
        "portafilters_count": len(data.local_db.portafilters),
        "last_db_sync": (
            data.local_db_last_sync.isoformat() if data.local_db_last_sync else None
        ),
    }


def _active_errors_attributes(data: E64WsCoordinatorData) -> dict[str, Any] | None:
    if data.local_db is not None:
        return {
            "source": "local_db",
            "active_alerts": [
                {
                    "alert_type": a.get("alert_type"),
                    "timestamp": a.get("timestamp"),
                }
                for a in data.local_db.active_alerts[:10]
            ],
            "total_logged_alerts": len(data.local_db.alerts),
        }
    return {"source": "sync_cloud"} if data.cloud_enabled else None


SENSORS: tuple[E64WsSensorDescription, ...] = (
    # ── Core Grinding Telemetry (Unified: Local WSS + Local DB + Sync Cloud) ─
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
        key="portafilter_weight",
        translation_key="portafilter_weight",
        icon="mdi:weight",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        native_unit_of_measurement=UnitOfMass.GRAMS,
        device_class=SensorDeviceClass.WEIGHT,
        state_class=SensorStateClass.MEASUREMENT,
        requires_local_wss=True,
        value_fn=lambda d: (
            round(float(_wss_driver_data(d)["grindStartWeightGr"]), 1)
            if d.local_wss.connected
            and isinstance(_wss_driver_data(d).get("grindStartWeightGr"), (int, float))
            and float(_wss_driver_data(d)["grindStartWeightGr"]) > 0
            else None
        ),
        attrs_fn=_portafilter_attributes,
    ),
    E64WsSensorDescription(
        key="portafilter_final_weight",
        translation_key="portafilter_final_weight",
        icon="mdi:weight-gram",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        native_unit_of_measurement=UnitOfMass.GRAMS,
        device_class=SensorDeviceClass.WEIGHT,
        state_class=SensorStateClass.MEASUREMENT,
        requires_local_wss=True,
        value_fn=lambda d: (
            round(float(_wss_driver_data(d)["grindFinalWeightGr"]), 1)
            if d.local_wss.connected
            and isinstance(_wss_driver_data(d).get("grindFinalWeightGr"), (int, float))
            and float(_wss_driver_data(d)["grindFinalWeightGr"]) > 0
            else None
        ),
    ),
    E64WsSensorDescription(
        key="local_gbs_state",
        translation_key="local_gbs_state",
        icon="mdi:sync",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        requires_local_wss=True,
        value_fn=lambda d: (
            str(_wss_driver_data(d)["gbsState"])
            if d.local_wss.connected and _wss_driver_data(d).get("gbsState")
            else None
        ),
        attrs_fn=lambda d: (
            {
                "gbs_dose_index": _wss_driver_data(d).get("gbsDoseIndex"),
                "gbs_grind_uuid": _wss_driver_data(d).get("gbsGrindUuid"),
            }
            if d.local_wss.connected and _wss_driver_data(d)
            else None
        ),
    ),
    E64WsSensorDescription(
        key="grind_failure",
        translation_key="grind_failure",
        icon="mdi:alert-circle-check-outline",
        entity_category=EntityCategory.DIAGNOSTIC,
        requires_local_wss=True,
        value_fn=lambda d: (
            str(_wss_driver_data(d)["grindFailure"])
            if d.local_wss.connected and _wss_driver_data(d).get("grindFailure") is not None
            else None
        ),
    ),
    E64WsSensorDescription(
        key="overshoot_weight",
        translation_key="overshoot_weight",
        icon="mdi:scale-balance",
        entity_category=EntityCategory.DIAGNOSTIC,
        native_unit_of_measurement=UnitOfMass.GRAMS,
        device_class=SensorDeviceClass.WEIGHT,
        state_class=SensorStateClass.MEASUREMENT,
        requires_local_wss=True,
        value_fn=_best_overshoot_weight,
    ),
    E64WsSensorDescription(
        key="gbs_predicted_grind_size",
        translation_key="gbs_predicted_grind_size",
        icon="mdi:auto-fix",
        native_unit_of_measurement="µm",
        state_class=SensorStateClass.MEASUREMENT,
        requires_local_wss=True,
        value_fn=lambda d: d.local_db.gbs_predicted_um if d.local_db else None,
    ),
    E64WsSensorDescription(
        key="agsa_status",
        translation_key="agsa_status",
        icon="mdi:cog-transfer-outline",
        entity_category=EntityCategory.DIAGNOSTIC,
        requires_local_wss=True,
        value_fn=lambda d: (
            str(_wss_driver_data(d)["agsaStatus"])
            if d.local_wss.connected and _wss_driver_data(d).get("agsaStatus")
            else None
        ),
        attrs_fn=_agsa_attributes,
    ),
    E64WsSensorDescription(
        key="fan1_rpm",
        translation_key="fan1_rpm",
        icon="mdi:fan",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        native_unit_of_measurement=REVOLUTIONS_PER_MINUTE,
        state_class=SensorStateClass.MEASUREMENT,
        requires_local_wss=True,
        value_fn=lambda d: (
            int(_wss_driver_data(d)["fan1TachoRpm"])
            if d.local_wss.connected
            and isinstance(_wss_driver_data(d).get("fan1TachoRpm"), (int, float))
            and not isinstance(_wss_driver_data(d).get("fan1TachoRpm"), bool)
            else None
        ),
        attrs_fn=lambda d: _fan_attributes(d, 1),
    ),
    E64WsSensorDescription(
        key="fan2_rpm",
        translation_key="fan2_rpm",
        icon="mdi:fan",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        native_unit_of_measurement=REVOLUTIONS_PER_MINUTE,
        state_class=SensorStateClass.MEASUREMENT,
        requires_local_wss=True,
        value_fn=lambda d: (
            int(_wss_driver_data(d)["fan2TachoRpm"])
            if d.local_wss.connected
            and isinstance(_wss_driver_data(d).get("fan2TachoRpm"), (int, float))
            and not isinstance(_wss_driver_data(d).get("fan2TachoRpm"), bool)
            else None
        ),
        attrs_fn=lambda d: _fan_attributes(d, 2),
    ),
    E64WsSensorDescription(
        key="wifi_rssi",
        translation_key="wifi_rssi",
        icon="mdi:wifi",
        entity_category=EntityCategory.DIAGNOSTIC,
        native_unit_of_measurement=SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
        device_class=SensorDeviceClass.SIGNAL_STRENGTH,
        state_class=SensorStateClass.MEASUREMENT,
        requires_local_wss=True,
        value_fn=lambda d: d.local_wss.wifi_rssi_dbm,
        attrs_fn=lambda d: (
            {
                "channel": d.local_wss.wifi_channel,
                "mode": d.local_wss.wifi_info.get("mode"),
            }
            if d.local_wss.wifi_rssi_dbm is not None
            else None
        ),
    ),
    E64WsSensorDescription(
        key="wifi_mode",
        translation_key="wifi_mode",
        icon="mdi:wifi-cog",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        requires_local_wss=True,
        value_fn=lambda d: d.local_wss.wifi_info.get("mode") if d.local_wss.wifi_info else None,
        attrs_fn=lambda d: (
            {
                "hostname": d.local_wss.wifi_info.get("hostname"),
                "sta_ip": d.local_wss.wifi_info.get("staIp"),
                "ap_ip": d.local_wss.wifi_info.get("apIp"),
                "sta_mac": d.local_wss.wifi_info.get("staMacAddress"),
            }
            if d.local_wss.wifi_info
            else None
        ),
    ),
    E64WsSensorDescription(
        key="fw_update_state",
        translation_key="fw_update_state",
        icon="mdi:update",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        requires_local_wss=True,
        value_fn=lambda d: (
            str(d.local_wss.fw_update_state["state"])
            if d.local_wss.fw_update_state.get("state")
            else None
        ),
        attrs_fn=lambda d: (
            {
                "progress": d.local_wss.fw_update_state.get("progress"),
                "error_reason": d.local_wss.fw_update_state.get("errorReason"),
            }
            if d.local_wss.fw_update_state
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
        requires_cloud_or_local_wss=True,
        value_fn=lambda d: d.latest_grind.dose_g if d.latest_grind else None,
        attrs_fn=_dose_attributes,
    ),
    E64WsSensorDescription(
        key="dose_deviation",
        translation_key="dose_deviation",
        icon="mdi:scale-unbalanced",
        native_unit_of_measurement=UnitOfMass.GRAMS,
        state_class=SensorStateClass.MEASUREMENT,
        requires_cloud_or_local_wss=True,
        value_fn=lambda d: d.latest_grind.dose_deviation_g if d.latest_grind else None,
    ),
    E64WsSensorDescription(
        key="grind_setting_deviation",
        translation_key="grind_setting_deviation",
        icon="mdi:delta",
        native_unit_of_measurement="µm",
        state_class=SensorStateClass.MEASUREMENT,
        requires_cloud_or_local_wss=True,
        value_fn=lambda d: d.latest_grind.grind_setting_deviation_um if d.latest_grind else None,
    ),
    E64WsSensorDescription(
        key="grind_time",
        translation_key="grind_time",
        icon="mdi:timer-outline",
        native_unit_of_measurement=UnitOfTime.SECONDS,
        device_class=SensorDeviceClass.DURATION,
        state_class=SensorStateClass.MEASUREMENT,
        requires_cloud_or_local_wss=True,
        value_fn=lambda d: d.latest_grind.grind_time_s if d.latest_grind else None,
    ),
    E64WsSensorDescription(
        key="last_grind",
        translation_key="last_grind",
        icon="mdi:clock-check-outline",
        device_class=SensorDeviceClass.TIMESTAMP,
        requires_cloud_or_local_wss=True,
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
    E64WsSensorDescription(
        key="shot_quality_grind_time",
        translation_key="shot_quality_grind_time",
        icon="mdi:timer-cog-outline",
        entity_category=EntityCategory.DIAGNOSTIC,
        requires_cloud=True,
        value_fn=lambda d: d.latest_grind.shot_quality_grind_time if d.latest_grind else None,
    ),
    # ── Recipe Context & Targets ─────────────────────────────────────────────
    E64WsSensorDescription(
        key="dose_target",
        translation_key="dose_target",
        icon="mdi:bullseye-arrow",
        entity_category=EntityCategory.DIAGNOSTIC,
        native_unit_of_measurement=UnitOfMass.GRAMS,
        device_class=SensorDeviceClass.WEIGHT,
        requires_cloud_or_local_wss=True,
        value_fn=lambda d: d.latest_grind.dose_target_g if d.latest_grind else None,
    ),
    E64WsSensorDescription(
        key="grind_setting_target",
        translation_key="grind_setting_target",
        icon="mdi:target",
        entity_category=EntityCategory.DIAGNOSTIC,
        native_unit_of_measurement="µm",
        requires_cloud_or_local_wss=True,
        value_fn=lambda d: d.latest_grind.grind_setting_target_um if d.latest_grind else None,
    ),
    E64WsSensorDescription(
        key="brew_time_target",
        translation_key="brew_time_target",
        icon="mdi:timer-sand-complete",
        entity_category=EntityCategory.DIAGNOSTIC,
        native_unit_of_measurement=UnitOfTime.SECONDS,
        device_class=SensorDeviceClass.DURATION,
        requires_cloud_or_local_wss=True,
        value_fn=lambda d: d.latest_grind.brew_time_target_s if d.latest_grind else None,
    ),
    E64WsSensorDescription(
        key="brew_weight_target",
        translation_key="brew_weight_target",
        icon="mdi:cup-water",
        entity_category=EntityCategory.DIAGNOSTIC,
        native_unit_of_measurement=UnitOfMass.GRAMS,
        device_class=SensorDeviceClass.WEIGHT,
        requires_cloud_or_local_wss=True,
        value_fn=lambda d: d.latest_grind.brew_weight_target_g if d.latest_grind else None,
    ),
    E64WsSensorDescription(
        key="grind_time_target",
        translation_key="grind_time_target",
        icon="mdi:timer-cog-outline",
        entity_category=EntityCategory.DIAGNOSTIC,
        native_unit_of_measurement=UnitOfTime.SECONDS,
        device_class=SensorDeviceClass.DURATION,
        requires_cloud_or_local_wss=True,
        value_fn=lambda d: d.latest_grind.grind_time_target_s if d.latest_grind else None,
    ),
    E64WsSensorDescription(
        key="recipe_mode",
        translation_key="recipe_mode",
        icon="mdi:cog-sync-outline",
        entity_category=EntityCategory.DIAGNOSTIC,
        requires_cloud_or_local_wss=True,
        value_fn=lambda d: d.latest_grind.recipe_mode if d.latest_grind else None,
    ),
    E64WsSensorDescription(
        key="recipe_index",
        translation_key="recipe_index",
        icon="mdi:format-list-numbered",
        entity_category=EntityCategory.DIAGNOSTIC,
        requires_cloud_or_local_wss=True,
        value_fn=_best_recipe_index,
        attrs_fn=_recipe_index_attributes,
    ),
    E64WsSensorDescription(
        key="local_recipes_count",
        translation_key="local_recipes_count",
        icon="mdi:book-open-variant",
        entity_category=EntityCategory.DIAGNOSTIC,
        state_class=SensorStateClass.MEASUREMENT,
        requires_local_wss=True,
        value_fn=lambda d: (
            sum(1 for r in d.local_db.recipes if r.get("active"))
            if d.local_db is not None
            else None
        ),
        attrs_fn=_local_recipes_attributes,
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
        requires_cloud_or_local_wss=True,
        value_fn=_best_disc_health,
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
        requires_cloud_or_local_wss=True,
        value_fn=_best_disc_usage_hours,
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
        requires_cloud_or_local_wss=True,
        value_fn=_best_motor_on_hours,
    ),
    E64WsSensorDescription(
        key="last_loadcell_calibration",
        translation_key="last_loadcell_calibration",
        icon="mdi:scale-off",
        entity_category=EntityCategory.DIAGNOSTIC,
        requires_cloud_or_local_wss=True,
        value_fn=_best_calibration_date,
    ),
    E64WsSensorDescription(
        key="grinds_today",
        translation_key="grinds_today",
        icon="mdi:counter",
        state_class=SensorStateClass.TOTAL_INCREASING,
        requires_cloud_or_local_wss=True,
        value_fn=lambda d: d.grinds_today,
    ),
    E64WsSensorDescription(
        key="coffee_ground_today",
        translation_key="coffee_ground_today",
        icon="mdi:seed-outline",
        native_unit_of_measurement=UnitOfMass.GRAMS,
        device_class=SensorDeviceClass.WEIGHT,
        state_class=SensorStateClass.TOTAL_INCREASING,
        requires_cloud_or_local_wss=True,
        value_fn=lambda d: d.coffee_ground_today_g,
    ),
    E64WsSensorDescription(
        key="total_grinds",
        translation_key="total_grinds",
        icon="mdi:sigma",
        state_class=SensorStateClass.TOTAL_INCREASING,
        requires_cloud_or_local_wss=True,
        value_fn=_best_total_grinds,
    ),
    E64WsSensorDescription(
        key="successful_grinds",
        translation_key="successful_grinds",
        icon="mdi:check-all",
        entity_category=EntityCategory.DIAGNOSTIC,
        state_class=SensorStateClass.TOTAL_INCREASING,
        requires_local_wss=True,
        value_fn=lambda d: d.local_db.successful_grinds if d.local_db is not None else None,
    ),
    E64WsSensorDescription(
        key="total_coffee_ground",
        translation_key="total_coffee_ground",
        icon="mdi:sack",
        native_unit_of_measurement=UnitOfMass.KILOGRAMS,
        device_class=SensorDeviceClass.WEIGHT,
        state_class=SensorStateClass.TOTAL_INCREASING,
        requires_local_wss=True,
        value_fn=lambda d: (
            round(d.local_db.total_coffee_ground_g / 1000.0, 3)
            if d.local_db is not None
            else None
        ),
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
        requires_cloud_or_local_wss=True,
        value_fn=lambda d: d.active_error_count,
        attrs_fn=_active_errors_attributes,
    ),
    E64WsSensorDescription(
        key="last_error",
        translation_key="last_error",
        icon="mdi:alert-outline",
        entity_category=EntityCategory.DIAGNOSTIC,
        requires_cloud_or_local_wss=True,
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
        if desc.requires_cloud_or_local_wss and not (
            coordinator.cloud_enabled or coordinator.local_wss_enabled
        ):
            continue
        entities.append(MahlkoenigE64WsSensor(coordinator, desc))
    async_add_entities(entities)


class MahlkoenigE64WsSensor(MahlkoenigE64WsEntity, SensorEntity):
    """Sensor entity backed by the unified E64 WS coordinator."""

    entity_description: E64WsSensorDescription
    _unrecorded_attributes = frozenset({"poll_count", "elapsed_s", "last_db_sync"})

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
