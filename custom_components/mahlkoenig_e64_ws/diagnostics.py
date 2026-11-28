"""Diagnostics support for Mahlkönig E64 WS with strict secret/PII redaction."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import (
    CONF_CLOUD_PASSWORD,
    CONF_CLOUD_USERNAME,
    CONF_LOCAL_PASSWORD,
)
from .coordinator import MahlkoenigE64WsCoordinator

TO_REDACT = {
    CONF_CLOUD_USERNAME,
    CONF_CLOUD_PASSWORD,
    CONF_LOCAL_PASSWORD,
    "username",
    "password",
    "token",
    "access_token",
    "serial",
    "storeId",
    "companyId",
    "regionId",
    "deviceId",
    "grinderId",
    "brewerId",
    "bindingCode",
    "hmiHwProductId",
    "user",
    "grinder_ip",
}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry[MahlkoenigE64WsCoordinator]
) -> dict[str, Any]:
    """Return redacted diagnostic snapshot across Cloud, GbS, and Local WSS."""
    coordinator = entry.runtime_data
    data = coordinator.data
    payload: dict[str, Any] = {
        "entry_data": async_redact_data(dict(entry.data), TO_REDACT),
        "entry_options": dict(entry.options),
        "paths": {
            "cloud_enabled": coordinator.cloud_enabled,
            "cloud_connected": data.cloud_connected if data else False,
            "gbs_enabled": coordinator.gbs_enabled,
            "gbs_server_running": coordinator.gbs_server.running,
            "gbs_server_error": coordinator.gbs_server.last_error,
            "local_wss_enabled": coordinator.local_wss_enabled,
            "local_wss_connected": data.local_wss.connected if data else False,
        },
        "device_status": async_redact_data(data.device_status if data else {}, TO_REDACT),
        "gbs_snapshot": async_redact_data(data.gbs if data else {}, TO_REDACT),
        "local_wss_driver_state": async_redact_data(
            data.local_wss.driver_state if data else {}, TO_REDACT
        ),
        "latest_cloud_grind": async_redact_data(
            data.recent_grinds[0] if data and data.recent_grinds else {}, TO_REDACT
        ),
    }
    return payload
