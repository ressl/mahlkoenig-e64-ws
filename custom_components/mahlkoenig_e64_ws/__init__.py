"""The Mahlkönig E64 WS integration for Home Assistant."""

from __future__ import annotations

from datetime import datetime, timedelta
import logging
from pathlib import Path
import ssl

from homeassistant.components.frontend import add_extra_js_url
from homeassistant.components.http import StaticPathConfig
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers import config_validation as cv, issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_track_time_change, async_track_time_interval
from homeassistant.helpers.typing import ConfigType

from .const import (
    CONF_CLOUD_PASSWORD,
    CONF_CLOUD_USERNAME,
    CONF_COMPANY_ID,
    CONF_DEVICE_ID,
    CONF_ENABLE_CLOUD,
    CONF_ENABLE_LOCAL_DEV_CONTROL,
    CONF_ENABLE_LOCAL_WSS,
    CONF_LOCAL_CERTIFICATE,
    CONF_LOCAL_HOST,
    CONF_LOCAL_PASSWORD,
    CONF_LOCAL_ROLE,
    CONF_LOCAL_VERIFY_SSL,
    CONF_LOCAL_WSS_PORT,
    CONF_STORE_ID,
    DOMAIN,
    FRONTEND_CARD_URL,
    FRONTEND_URL_BASE,
    LOCAL_CERTIFICATE_WARNING_DAYS,
    LOCAL_DEFAULT_ROLE,
    LOCAL_WSS_DEFAULT_PORT,
)
from .coordinator import MahlkoenigE64WsCoordinator
from .local_session import async_create_local_session
from .local_wss import E64WsLocalWssClient
from .services import async_register_services, async_unregister_services
from .sync_api import MahlkoenigSyncApiClient
from .tls import E64CertificateError, bundle_expiry_summary, create_ssl_context
from .websocket_api import async_register_websocket_commands

_LOGGER = logging.getLogger(__name__)

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

PLATFORMS: list[Platform] = [
    Platform.SENSOR,
    Platform.BINARY_SENSOR,
    Platform.EVENT,
    Platform.SWITCH,
    Platform.BUTTON,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.UPDATE,
]

type MahlkoenigE64WsConfigEntry = ConfigEntry[MahlkoenigE64WsCoordinator]


def _cert_expiring_issue_id(entry: ConfigEntry) -> str:
    return f"local_wss_certificate_expiring_{entry.entry_id}"


def _cert_mismatch_issue_id(entry: ConfigEntry) -> str:
    return f"local_wss_certificate_mismatch_{entry.entry_id}"


def _unpinned_issue_id(entry: ConfigEntry) -> str:
    return f"local_wss_tls_unpinned_{entry.entry_id}"


def _gbs_bind_issue_id(entry: ConfigEntry) -> str:
    return f"gbs_port_bind_failed_{entry.entry_id}"


def _gbs_host_issue_id(entry: ConfigEntry) -> str:
    return f"gbs_host_required_{entry.entry_id}"


def _clear_local_wss_issues(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Clear all local WSS Repair issues for this config entry."""
    ir.async_delete_issue(hass, DOMAIN, _cert_expiring_issue_id(entry))
    ir.async_delete_issue(hass, DOMAIN, _cert_mismatch_issue_id(entry))
    ir.async_delete_issue(hass, DOMAIN, _unpinned_issue_id(entry))


def _clear_all_entry_issues(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Remove all Repair issues belonging to this config entry."""
    _clear_local_wss_issues(hass, entry)
    ir.async_delete_issue(hass, DOMAIN, _gbs_bind_issue_id(entry))
    ir.async_delete_issue(hass, DOMAIN, _gbs_host_issue_id(entry))


@callback
def async_check_certificate_repair(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Create or clear Repair warning/error when the pinned E64 WS TLS cert expires soon."""
    issue_id = _cert_expiring_issue_id(entry)
    pinned_cert = str(entry.data.get(CONF_LOCAL_CERTIFICATE) or "").strip()
    if not pinned_cert:
        ir.async_delete_issue(hass, DOMAIN, issue_id)
        return
    try:
        info, remaining = bundle_expiry_summary(pinned_cert)
    except E64CertificateError:
        ir.async_delete_issue(hass, DOMAIN, issue_id)
        return

    if remaining > LOCAL_CERTIFICATE_WARNING_DAYS:
        ir.async_delete_issue(hass, DOMAIN, issue_id)
        return

    expired = remaining < 0
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        is_fixable=False,
        severity=ir.IssueSeverity.ERROR if expired else ir.IssueSeverity.WARNING,
        translation_key=(
            "local_wss_certificate_expired" if expired else "local_wss_certificate_expiring"
        ),
        translation_placeholders={
            "name": entry.title,
            "date": info.not_after.date().isoformat(),
        },
    )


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

    sync_api: MahlkoenigSyncApiClient | None = None
    if entry.data.get(CONF_ENABLE_CLOUD):
        sync_api = MahlkoenigSyncApiClient(
            async_get_clientsession(hass),
            str(entry.data[CONF_CLOUD_USERNAME]),
            str(entry.data[CONF_CLOUD_PASSWORD]),
            store_id=entry.data.get(CONF_STORE_ID),
            company_id=entry.data.get(CONF_COMPANY_ID),
            device_id=entry.data.get(CONF_DEVICE_ID),
        )

    local_wss: E64WsLocalWssClient | None = None
    has_local_wss = bool(entry.data.get(CONF_ENABLE_LOCAL_WSS) and entry.data.get(CONF_LOCAL_HOST))
    pinned_cert = str(entry.data.get(CONF_LOCAL_CERTIFICATE) or "").strip()
    if has_local_wss:
        local_host = str(entry.data[CONF_LOCAL_HOST]).strip()
        verify_local_ssl = bool(entry.data.get(CONF_LOCAL_VERIFY_SSL, False))
        ssl_context: ssl.SSLContext | None = None

        if pinned_cert:
            ir.async_delete_issue(hass, DOMAIN, _unpinned_issue_id(entry))
            try:
                ssl_context = await hass.async_add_executor_job(create_ssl_context, pinned_cert)
                async_check_certificate_repair(hass, entry)
            except (E64CertificateError, ssl.SSLError, ValueError) as err:
                raise ConfigEntryAuthFailed(
                    translation_domain=DOMAIN,
                    translation_key="local_wss_certificate_mismatch",
                    translation_placeholders={"host": local_host},
                ) from err
            verify_local_ssl = True
        elif not verify_local_ssl:
            ir.async_delete_issue(hass, DOMAIN, _cert_expiring_issue_id(entry))
            _LOGGER.warning(
                "Mahlkönig E64 WS (%s) has no pinned TLS certificate; refusing unverified TLS "
                "until pinned via Home Assistant Repairs or Reconfigure",
                local_host,
            )
            ir.async_create_issue(
                hass,
                DOMAIN,
                _unpinned_issue_id(entry),
                is_fixable=True,
                severity=ir.IssueSeverity.WARNING,
                translation_key="local_wss_tls_unpinned",
                translation_placeholders={"name": entry.title},
                data={"entry_id": entry.entry_id},
            )
        else:
            ir.async_delete_issue(hass, DOMAIN, _cert_expiring_issue_id(entry))
            ir.async_delete_issue(hass, DOMAIN, _unpinned_issue_id(entry))

        local_wss = E64WsLocalWssClient(
            async_create_local_session(hass),
            local_host,
            str(entry.data.get(CONF_LOCAL_PASSWORD, "")),
            role=str(entry.data.get(CONF_LOCAL_ROLE, LOCAL_DEFAULT_ROLE)),
            wss_port=int(entry.data.get(CONF_LOCAL_WSS_PORT, LOCAL_WSS_DEFAULT_PORT)),
            verify_ssl=verify_local_ssl,
            ssl_context=ssl_context,
            dev_control_enabled=bool(
                entry.options.get(CONF_ENABLE_LOCAL_DEV_CONTROL, False)
            ),
        )
    else:
        _clear_local_wss_issues(hass, entry)

    coordinator = MahlkoenigE64WsCoordinator(
        hass,
        entry,
        sync_api=sync_api,
        local_wss=local_wss,
    )

    if coordinator.gbs_requires_host:
        ir.async_create_issue(
            hass,
            DOMAIN,
            _gbs_host_issue_id(entry),
            is_fixable=True,
            severity=ir.IssueSeverity.WARNING,
            translation_key="gbs_host_required",
            translation_placeholders={"name": entry.title},
            data={"entry_id": entry.entry_id},
        )
    else:
        ir.async_delete_issue(hass, DOMAIN, _gbs_host_issue_id(entry))
    if not coordinator.gbs_enabled:
        ir.async_delete_issue(hass, DOMAIN, _gbs_bind_issue_id(entry))

    await coordinator.async_config_entry_first_refresh()
    # Register stop callback BEFORE starting background tasks so partial startup always cleans up
    entry.async_on_unload(coordinator.async_stop_background)
    await coordinator.async_start_background()

    entry.runtime_data = coordinator
    hass.data[DOMAIN].setdefault("coordinators", {})[entry.entry_id] = coordinator

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    async_register_services(hass)

    # Named @callback timers running strictly on the HA event loop
    if has_local_wss and pinned_cert:

        @callback
        def _async_daily_cert_check(_now: datetime) -> None:
            async_check_certificate_repair(hass, entry)

        entry.async_on_unload(
            async_track_time_interval(hass, _async_daily_cert_check, timedelta(hours=24))
        )

    if coordinator.cloud_enabled or coordinator.local_wss_enabled:

        @callback
        def _async_midnight_rollover(_now: datetime) -> None:
            coordinator.async_handle_midnight_rollover()

        entry.async_on_unload(
            async_track_time_change(
                hass, _async_midnight_rollover, hour=0, minute=0, second=5
            )
        )

    return True


async def async_unload_entry(hass: HomeAssistant, entry: MahlkoenigE64WsConfigEntry) -> bool:
    """Unload a Mahlkönig E64 WS config entry (preserving active Repair issues across reloads)."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        coordinators: dict[str, MahlkoenigE64WsCoordinator] = hass.data.get(DOMAIN, {}).get(
            "coordinators", {}
        )
        coordinators.pop(entry.entry_id, None)
        if not coordinators:
            async_unregister_services(hass)
    return unload_ok


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Clean up all Repair issues when a config entry is permanently removed."""
    _clear_all_entry_issues(hass, entry)
