"""Minimal allowlist-only diagnostics for Mahlkönig E64 WS.

Only strictly non-personal technical troubleshooting metadata is exported:
no credentials, emails, tokens, store/company/device IDs, device/store names,
serial numbers, IP/host addresses, or raw cloud/grind payloads.
"""

from __future__ import annotations

from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import (
    CONF_BURR_HEALTH_THRESHOLD,
    CONF_ENABLE_CLOUD,
    CONF_ENABLE_GBS,
    CONF_ENABLE_LOCAL_DEV_CONTROL,
    CONF_ENABLE_LOCAL_WSS,
    CONF_GBS_ACCEPT_BROWSER_HEADERS,
    CONF_GBS_FINISHING_HOLD,
    CONF_GBS_PORT,
    CONF_GBS_SHOT_WINDOW,
    CONF_LOCAL_CERTIFICATE,
    CONF_LOCAL_VERIFY_SSL,
    CONF_LOCAL_WSS_LIVE_POLL,
    CONF_LOCAL_WSS_PORT,
    CONF_MARO_AUTO_SYNC,
    CONF_SCAN_INTERVAL,
    CONF_STATS_SCAN_INTERVAL,
)
from .coordinator import MahlkoenigE64WsCoordinator
from .tls import E64CertificateError, bundle_expiry_summary

_CONFIG_ALLOWLIST_KEYS = (
    CONF_ENABLE_CLOUD,
    CONF_ENABLE_GBS,
    CONF_ENABLE_LOCAL_DEV_CONTROL,
    CONF_ENABLE_LOCAL_WSS,
    CONF_MARO_AUTO_SYNC,
    CONF_GBS_PORT,
    CONF_GBS_FINISHING_HOLD,
    CONF_GBS_SHOT_WINDOW,
    CONF_GBS_ACCEPT_BROWSER_HEADERS,
    CONF_LOCAL_WSS_PORT,
    CONF_LOCAL_WSS_LIVE_POLL,
    CONF_LOCAL_VERIFY_SSL,
    CONF_SCAN_INTERVAL,
    CONF_STATS_SCAN_INTERVAL,
    CONF_BURR_HEALTH_THRESHOLD,
)


def _extract_allowlisted_config(entry: ConfigEntry[MahlkoenigE64WsCoordinator]) -> dict[str, Any]:
    """Return only safe boolean/numeric configuration flags (no names, IDs, IPs, or secrets)."""
    merged = {**entry.data, **entry.options}
    return {
        key: merged[key]
        for key in _CONFIG_ALLOWLIST_KEYS
        if key in merged and isinstance(merged[key], (bool, int, float))
    }


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry[MahlkoenigE64WsCoordinator]
) -> dict[str, Any]:
    """Return minimal, privacy-preserving diagnostic snapshot across Cloud, GbS, and Local WSS."""
    coordinator: MahlkoenigE64WsCoordinator | None = getattr(entry, "runtime_data", None)
    data = coordinator.data if coordinator is not None else None
    gbs = data.gbs if data and isinstance(data.gbs, dict) else {}
    status = data.device_status if data and isinstance(data.device_status, dict) else {}
    driver_data = (
        data.local_wss.driver_state.get("data")
        if data
        and isinstance(data.local_wss.driver_state, dict)
        and isinstance(data.local_wss.driver_state.get("data"), dict)
        else {}
    )

    pinned_cert = str(entry.data.get(CONF_LOCAL_CERTIFICATE) or "").strip()
    tls_info: dict[str, Any] = {"pinned": bool(pinned_cert)}
    if pinned_cert:
        try:
            cert_info, days_left = bundle_expiry_summary(pinned_cert)
            tls_info["expires"] = cert_info.not_after.date().isoformat()
            tls_info["days_until_expiry"] = days_left
        except E64CertificateError:
            tls_info["parse_error"] = True

    return {
        "config": _extract_allowlisted_config(entry),
        "local_wss_tls": tls_info,
        "paths": {
            "cloud_enabled": coordinator.cloud_enabled if coordinator else False,
            "cloud_connected": data.cloud_connected if data else False,
            "gbs_enabled": coordinator.gbs_enabled if coordinator else False,
            "gbs_requires_host": coordinator.gbs_requires_host if coordinator else False,
            "gbs_server_running": coordinator.gbs_server.running if coordinator else False,
            "gbs_has_error": bool(coordinator.gbs_server.last_error) if coordinator else False,
            "local_wss_enabled": coordinator.local_wss_enabled if coordinator else False,
            "local_wss_connected": data.local_wss.connected if data else False,
            "local_wss_stream_active": data.local_wss.stream_active if data else False,
            "local_db_synced": bool(data and data.local_db is not None),
            "local_wss_has_error": bool(data.local_wss.last_error) if data else False,
        },
        "firmware": {
            "model": data.model if data else None,
            "board_revision": data.board_revision if data else None,
            "rootfs_type": data.rootfs_type if data else None,
            "hmi_sw_version": data.hmi_sw_version if data else None,
            "esp_sw_version": data.esp_sw_version if data else None,
            "bundle_version": data.bundle_version if data else None,
            "latest_firmware_version": data.latest_firmware_version if data else None,
        },
        "gbs_state": {
            "connected": bool(gbs.get("connected", False)),
            "phase": gbs.get("phase"),
            "shot_running": bool(gbs.get("shot_running", False)),
            "machine_ready": bool(gbs.get("machine_ready", False)),
            "base_status": gbs.get("base_status"),
            "tank_full": gbs.get("tank_full"),
            "poll_count": gbs.get("poll_count"),
            "last_reported_in_range": gbs.get("last_reported_in_range"),
            "last_reported_source": gbs.get("last_reported_source"),
            "maro_sync_status": (
                coordinator.get_maro_sync_status() if coordinator else None
            ),
        },
        "telemetry_summary": {
            "has_latest_grind": bool(data and data.latest_grind is not None),
            "latest_grind_source": (
                data.latest_grind.source if data and data.latest_grind else None
            ),
            "recent_grinds_count": len(data.recent_grinds) if data else 0,
            "local_db_total_grinds": (
                data.local_db.total_grinds if data and data.local_db else None
            ),
            "local_recipes_count": (
                len(data.local_db.recipes) if data and data.local_db else 0
            ),
            "local_portafilters_count": (
                len(data.local_db.portafilters) if data and data.local_db else 0
            ),
            "gbs_predicted_um": (
                data.local_db.gbs_predicted_um if data and data.local_db else None
            ),
            "active_error_count": data.active_error_count if data else 0,
            "hardware_fault_count": len(data.hardware_faults) if data else 0,
            "standby": status.get("standbyActive"),
            "disc_health_pct": (
                status.get("discHealth")
                if isinstance(status.get("discHealth"), (int, float))
                and not isinstance(status.get("discHealth"), bool)
                and float(status["discHealth"]) > 0
                else (
                    data.local_db.disc_health_pct
                    if data and data.local_db is not None
                    else status.get("discHealth")
                )
            ),
            "motor_temp_c": (
                round(float(driver_data["ntc1TempDegC"]), 1)
                if data
                and data.local_wss.connected
                and isinstance(driver_data.get("ntc1TempDegC"), (int, float))
                and not isinstance(driver_data.get("ntc1TempDegC"), bool)
                and -20.0 < float(driver_data["ntc1TempDegC"]) < 150.0
                else status.get("motorTemperature")
            ),
            "local_wss_live_dd_um": data.local_wss.live_dd_um if data else None,
            "local_wss_grind_state": driver_data.get("grindState"),
            "local_wss_agsa_status": driver_data.get("agsaStatus"),
            "local_wifi_rssi_dbm": data.local_wss.wifi_rssi_dbm if data else None,
        },
    }
