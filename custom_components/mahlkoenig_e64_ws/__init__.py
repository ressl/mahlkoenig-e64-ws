"""The Mahlkönig E64 WS integration for Home Assistant."""

from __future__ import annotations

import logging
from pathlib import Path

from homeassistant.components.frontend import add_extra_js_url
from homeassistant.components.http import StaticPathConfig
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.typing import ConfigType

from .const import (
    CONF_CLOUD_PASSWORD,
    CONF_CLOUD_USERNAME,
    CONF_COMPANY_ID,
    CONF_DEVICE_ID,
    CONF_ENABLE_CLOUD,
    CONF_ENABLE_LOCAL_WSS,
    CONF_LOCAL_HOST,
    CONF_LOCAL_PASSWORD,
    CONF_LOCAL_ROLE,
    CONF_LOCAL_VERIFY_SSL,
    CONF_LOCAL_WSS_PORT,
    CONF_STORE_ID,
    DOMAIN,
    FRONTEND_CARD_URL,
    FRONTEND_URL_BASE,
    LOCAL_DEFAULT_ROLE,
    LOCAL_WSS_DEFAULT_PORT,
)
from .coordinator import MahlkoenigE64WsCoordinator
from .local_wss import E64WsLocalWssClient
from .services import async_register_services, async_unregister_services
from .sync_api import MahlkoenigSyncApiClient
from .websocket_api import async_register_websocket_commands

_LOGGER = logging.getLogger(__name__)

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

PLATFORMS: list[Platform] = [
    Platform.SENSOR,
    Platform.BINARY_SENSOR,
    Platform.SWITCH,
    Platform.BUTTON,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.UPDATE,
]

type MahlkoenigE64WsConfigEntry = ConfigEntry[MahlkoenigE64WsCoordinator]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up domain-level frontend assets and WebSocket commands."""
    hass.data.setdefault(DOMAIN, {})
    await _async_register_frontend(hass)
    async_register_websocket_commands(hass)
    return True


async def _async_register_frontend(hass: HomeAssistant) -> None:
    """Serve bundled Lovelace custom cards and auto-register as extra JS resource."""
    domain_data = hass.data.setdefault(DOMAIN, {})
    if domain_data.get("frontend_registered"):
        return

    frontend_dir = Path(__file__).parent / "frontend"
    if not frontend_dir.exists():
        return

    if getattr(hass, "http", None) is not None:
        try:
            await hass.http.async_register_static_paths(
                [
                    StaticPathConfig(
                        FRONTEND_URL_BASE,
                        str(frontend_dir),
                        cache_headers=False,
                    )
                ]
            )
            add_extra_js_url(hass, FRONTEND_CARD_URL)
            domain_data["frontend_registered"] = True
            _LOGGER.debug("Registered Mahlkönig E64 WS Lovelace cards at %s", FRONTEND_CARD_URL)
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("Could not register Mahlkönig E64 WS frontend assets: %s", err)


async def async_setup_entry(hass: HomeAssistant, entry: MahlkoenigE64WsConfigEntry) -> bool:
    """Set up Mahlkönig E64 WS from a config entry."""
    hass.data.setdefault(DOMAIN, {})
    await _async_register_frontend(hass)
    async_register_websocket_commands(hass)

    session = async_get_clientsession(hass)

    sync_api: MahlkoenigSyncApiClient | None = None
    if entry.data.get(CONF_ENABLE_CLOUD):
        sync_api = MahlkoenigSyncApiClient(
            session,
            str(entry.data[CONF_CLOUD_USERNAME]),
            str(entry.data[CONF_CLOUD_PASSWORD]),
            store_id=entry.data.get(CONF_STORE_ID),
            company_id=entry.data.get(CONF_COMPANY_ID),
            device_id=entry.data.get(CONF_DEVICE_ID),
        )

    local_wss: E64WsLocalWssClient | None = None
    if entry.data.get(CONF_ENABLE_LOCAL_WSS) and entry.data.get(CONF_LOCAL_HOST):
        verify_local_ssl = bool(entry.data.get(CONF_LOCAL_VERIFY_SSL, False))
        local_session = async_get_clientsession(hass, verify_ssl=verify_local_ssl)
        local_wss = E64WsLocalWssClient(
            local_session,
            str(entry.data[CONF_LOCAL_HOST]),
            str(entry.data.get(CONF_LOCAL_PASSWORD, "")),
            role=str(entry.data.get(CONF_LOCAL_ROLE, LOCAL_DEFAULT_ROLE)),
            wss_port=int(entry.data.get(CONF_LOCAL_WSS_PORT, LOCAL_WSS_DEFAULT_PORT)),
            verify_ssl=verify_local_ssl,
        )

    coordinator = MahlkoenigE64WsCoordinator(
        hass,
        entry,
        sync_api=sync_api,
        local_wss=local_wss,
    )

    await coordinator.async_config_entry_first_refresh()
    await coordinator.async_start_background()

    entry.runtime_data = coordinator
    hass.data[DOMAIN].setdefault("coordinators", {})[entry.entry_id] = coordinator

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    async_register_services(hass)

    entry.async_on_unload(entry.add_update_listener(_async_update_listener))
    return True


async def _async_update_listener(hass: HomeAssistant, entry: MahlkoenigE64WsConfigEntry) -> None:
    """Reload entry when options change."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: MahlkoenigE64WsConfigEntry) -> bool:
    """Unload a Mahlkönig E64 WS config entry."""
    coordinator = entry.runtime_data
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    await coordinator.async_stop_background()
    if unload_ok:
        coordinators: dict[str, MahlkoenigE64WsCoordinator] = hass.data.get(DOMAIN, {}).get(
            "coordinators", {}
        )
        coordinators.pop(entry.entry_id, None)
        if not coordinators:
            async_unregister_services(hass)
    return unload_ok
