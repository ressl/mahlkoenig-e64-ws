"""Config flow, reauth flow, and options flow for Mahlkönig E64 WS."""

from __future__ import annotations

from collections.abc import Mapping
import logging
from typing import Any

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
import voluptuous as vol

from .const import (
    CONF_BURR_HEALTH_THRESHOLD,
    CONF_CLOUD_PASSWORD,
    CONF_CLOUD_USERNAME,
    CONF_COMPANY_ID,
    CONF_DEVICE_ID,
    CONF_DEVICE_NAME,
    CONF_DEVICE_SERIAL,
    CONF_ENABLE_CLOUD,
    CONF_ENABLE_GBS,
    CONF_ENABLE_LOCAL_WSS,
    CONF_GBS_ACCEPT_BROWSER_HEADERS,
    CONF_GBS_BIND_HOST,
    CONF_GBS_FINISHING_HOLD,
    CONF_GBS_MACHINE_SERIAL,
    CONF_GBS_PORT,
    CONF_GBS_SHOT_WINDOW,
    CONF_LOCAL_HOST,
    CONF_LOCAL_PASSWORD,
    CONF_LOCAL_ROLE,
    CONF_LOCAL_VERIFY_SSL,
    CONF_LOCAL_WSS_PORT,
    CONF_MARO_AUTO_SYNC,
    CONF_SCAN_INTERVAL,
    CONF_STATS_SCAN_INTERVAL,
    CONF_STORE_ID,
    CONF_STORE_NAME,
    DEFAULT_BURR_HEALTH_THRESHOLD,
    DEFAULT_GBS_BIND_HOST,
    DEFAULT_GBS_FINISHING_HOLD,
    DEFAULT_GBS_MACHINE_SERIAL,
    DEFAULT_GBS_PORT,
    DEFAULT_GBS_SHOT_WINDOW,
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_STATS_SCAN_INTERVAL,
    DOMAIN,
    LOCAL_DEFAULT_ROLE,
    LOCAL_WSS_DEFAULT_PORT,
)
from .local_wss import E64WsLocalWssClient, LocalWssAuthError, LocalWssError, sanitize_local_host
from .sync_api import (
    MahlkoenigApiError,
    MahlkoenigAuthError,
    MahlkoenigSyncApiClient,
    SyncDiscoveryResult,
)

_LOGGER = logging.getLogger(__name__)


class MahlkoenigE64WsConfigFlow(ConfigFlow, domain=DOMAIN):
    """Multi-path setup flow for Mahlkönig E64 WS (Sync Cloud + Local GbS + Local WSS)."""

    VERSION = 1

    def __init__(self) -> None:
        self._data: dict[str, Any] = {}
        self._discovery: SyncDiscoveryResult | None = None

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        """Return the options flow handler."""
        return MahlkoenigE64WsOptionsFlow(config_entry)

    # ── Step 1: Choose enabled communication paths ───────────────────────────

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose which E64 WS communication paths to activate."""
        errors: dict[str, str] = {}
        if user_input is not None:
            enable_cloud = bool(user_input.get(CONF_ENABLE_CLOUD))
            enable_gbs = bool(user_input.get(CONF_ENABLE_GBS))
            enable_wss = bool(user_input.get(CONF_ENABLE_LOCAL_WSS))
            if not (enable_cloud or enable_gbs or enable_wss):
                errors["base"] = "no_mode_selected"
            else:
                self._data = {
                    CONF_DEVICE_NAME: str(
                        user_input.get(CONF_DEVICE_NAME) or "Mahlkönig E64 WS"
                    ).strip(),
                    CONF_ENABLE_CLOUD: enable_cloud,
                    CONF_ENABLE_GBS: enable_gbs,
                    CONF_ENABLE_LOCAL_WSS: enable_wss,
                }
                return await self._async_next_step("user")

        schema = vol.Schema(
            {
                vol.Required(CONF_DEVICE_NAME, default="Mahlkönig E64 WS"): str,
                vol.Required(CONF_ENABLE_CLOUD, default=True): bool,
                vol.Required(CONF_ENABLE_GBS, default=True): bool,
                vol.Required(CONF_ENABLE_LOCAL_WSS, default=False): bool,
            }
        )
        return self.async_show_form(step_id="user", data_schema=schema, errors=errors)

    async def _async_next_step(self, completed_step: str) -> ConfigFlowResult:
        """Route sequentially through user -> cloud -> cloud_select -> gbs -> local_wss -> create."""
        order = ["user", "cloud", "gbs", "local_wss"]
        start_idx = order.index(completed_step) + 1 if completed_step in order else len(order)

        for step in order[start_idx:]:
            if step == "cloud" and self._data.get(CONF_ENABLE_CLOUD):
                return await self.async_step_cloud()
            if step == "gbs" and self._data.get(CONF_ENABLE_GBS):
                return await self.async_step_gbs()
            if step == "local_wss" and self._data.get(CONF_ENABLE_LOCAL_WSS):
                return await self.async_step_local_wss()

        return await self._async_finish_entry()

    # ── Step 2: Mahlkönig Sync Cloud login + Auto-Discovery ──────────────────

    async def async_step_cloud(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Configure Mahlkönig Sync Cloud credentials with automatic store/grinder discovery."""
        errors: dict[str, str] = {}
        if user_input is not None:
            username = str(user_input[CONF_CLOUD_USERNAME]).strip()
            password = str(user_input[CONF_CLOUD_PASSWORD])
            raw_store = str(user_input.get(CONF_STORE_ID) or "").strip()
            manual_store_id: int | None = None
            if raw_store:
                if not raw_store.isdigit():
                    errors[CONF_STORE_ID] = "invalid_store_id"
                else:
                    manual_store_id = int(raw_store)

            if not errors:
                session = async_get_clientsession(self.hass)
                api = MahlkoenigSyncApiClient(
                    session, username, password, store_id=manual_store_id
                )
                try:
                    discovery = await api.async_discover_account()
                except MahlkoenigAuthError:
                    errors["base"] = "invalid_auth"
                except MahlkoenigApiError:
                    errors["base"] = "cannot_connect"
                else:
                    self._discovery = discovery
                    self._data[CONF_CLOUD_USERNAME] = username
                    self._data[CONF_CLOUD_PASSWORD] = password
                    if discovery.company_id is not None:
                        self._data[CONF_COMPANY_ID] = discovery.company_id

                    if manual_store_id is not None:
                        self._data[CONF_STORE_ID] = manual_store_id
                        self._pick_default_device(discovery.devices)
                        return await self._async_next_step("cloud")

                    if len(discovery.stores) > 1 or len(discovery.devices) > 1:
                        return await self.async_step_cloud_select()

                    if len(discovery.stores) == 1:
                        st = discovery.stores[0]
                        self._data[CONF_STORE_ID] = int(st["storeId"])
                        info = st.get("info") if isinstance(st.get("info"), dict) else {}
                        if info.get("name"):
                            self._data[CONF_STORE_NAME] = str(info["name"])
                    self._pick_default_device(discovery.devices)
                    return await self._async_next_step("cloud")

        schema = vol.Schema(
            {
                vol.Required(CONF_CLOUD_USERNAME): str,
                vol.Required(CONF_CLOUD_PASSWORD): str,
                vol.Optional(CONF_STORE_ID, default=""): str,
            }
        )
        return self.async_show_form(step_id="cloud", data_schema=schema, errors=errors)

    def _pick_default_device(self, devices: list[dict[str, Any]]) -> None:
        if not devices:
            return
        picked = devices[0]
        for dev in devices:
            if "E64" in str(dev.get("type") or "").upper():
                picked = dev
                break
        if picked.get("deviceId"):
            self._data[CONF_DEVICE_ID] = str(picked["deviceId"])
        if picked.get("serial"):
            self._data[CONF_DEVICE_SERIAL] = str(picked["serial"])
        if picked.get("name") and self._data.get(CONF_DEVICE_NAME) == "Mahlkönig E64 WS":
            self._data[CONF_DEVICE_NAME] = str(picked["name"])

    async def async_step_cloud_select(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Let user pick Store & Grinder when multiple exist on the Sync account."""
        discovery = self._discovery or SyncDiscoveryResult()
        store_options: dict[str, str] = {}
        for st in discovery.stores:
            sid = str(st["storeId"])
            info = st.get("info") if isinstance(st.get("info"), dict) else {}
            label = info.get("name") or f"Store {sid}"
            store_options[sid] = f"{label} (#{sid})"

        device_options: dict[str, str] = {}
        for dev in discovery.devices:
            did = str(dev.get("deviceId") or "")
            if not did:
                continue
            name = dev.get("name") or dev.get("type") or "Grinder"
            serial = dev.get("serial") or did
            device_options[did] = f"{name} ({serial})"

        if user_input is not None:
            if CONF_STORE_ID in user_input and user_input[CONF_STORE_ID]:
                sid_int = int(user_input[CONF_STORE_ID])
                self._data[CONF_STORE_ID] = sid_int
                self._data[CONF_STORE_NAME] = store_options.get(str(sid_int), str(sid_int))
            if CONF_DEVICE_ID in user_input and user_input[CONF_DEVICE_ID]:
                did = str(user_input[CONF_DEVICE_ID])
                self._data[CONF_DEVICE_ID] = did
                for dev in discovery.devices:
                    if str(dev.get("deviceId")) == did:
                        if dev.get("serial"):
                            self._data[CONF_DEVICE_SERIAL] = str(dev["serial"])
                        if dev.get("name"):
                            self._data[CONF_DEVICE_NAME] = str(dev["name"])
                        break
            return await self._async_next_step("cloud")

        fields: dict[Any, Any] = {}
        if store_options:
            fields[vol.Required(CONF_STORE_ID, default=next(iter(store_options)))] = vol.In(
                store_options
            )
        if device_options:
            fields[vol.Required(CONF_DEVICE_ID, default=next(iter(device_options)))] = vol.In(
                device_options
            )
        return self.async_show_form(step_id="cloud_select", data_schema=vol.Schema(fields))

    # ── Step 3: Local Grind-by-Sync (Xenia M2M Server) ───────────────────────

    async def async_step_gbs(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Configure the embedded local Grind-by-Sync ('Xenia') HTTP server."""
        if user_input is not None:
            self._data.update(
                {
                    CONF_GBS_BIND_HOST: str(
                        user_input.get(CONF_GBS_BIND_HOST) or DEFAULT_GBS_BIND_HOST
                    ).strip(),
                    CONF_GBS_PORT: int(user_input[CONF_GBS_PORT]),
                    CONF_MARO_AUTO_SYNC: bool(user_input[CONF_MARO_AUTO_SYNC]),
                    CONF_GBS_FINISHING_HOLD: float(user_input[CONF_GBS_FINISHING_HOLD]),
                    CONF_GBS_SHOT_WINDOW: int(user_input[CONF_GBS_SHOT_WINDOW]),
                    CONF_GBS_MACHINE_SERIAL: str(
                        user_input.get(CONF_GBS_MACHINE_SERIAL) or DEFAULT_GBS_MACHINE_SERIAL
                    ).strip(),
                }
            )
            return await self._async_next_step("gbs")

        schema = vol.Schema(
            {
                vol.Required(CONF_GBS_BIND_HOST, default=DEFAULT_GBS_BIND_HOST): str,
                vol.Required(CONF_GBS_PORT, default=DEFAULT_GBS_PORT): vol.All(
                    vol.Coerce(int), vol.Range(min=1, max=65535)
                ),
                vol.Required(CONF_MARO_AUTO_SYNC, default=True): bool,
                vol.Required(
                    CONF_GBS_FINISHING_HOLD, default=DEFAULT_GBS_FINISHING_HOLD
                ): vol.All(vol.Coerce(float), vol.Range(min=3.0, max=60.0)),
                vol.Required(CONF_GBS_SHOT_WINDOW, default=DEFAULT_GBS_SHOT_WINDOW): vol.All(
                    vol.Coerce(int), vol.Range(min=0, max=3600)
                ),
                vol.Optional(
                    CONF_GBS_MACHINE_SERIAL, default=DEFAULT_GBS_MACHINE_SERIAL
                ): str,
            }
        )
        return self.async_show_form(step_id="gbs", data_schema=schema)

    # ── Step 4: Local On-Grinder HTTPS / WSS Live Telemetry ──────────────────

    async def async_step_local_wss(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Configure direct LAN HTTPS/WSS telemetry using the grinder's Owner password."""
        errors: dict[str, str] = {}
        error_detail = ""
        prev_host = ""
        prev_port = LOCAL_WSS_DEFAULT_PORT
        prev_role = LOCAL_DEFAULT_ROLE
        prev_verify = False

        if user_input is not None:
            host = sanitize_local_host(str(user_input[CONF_LOCAL_HOST]))
            port = int(user_input[CONF_LOCAL_WSS_PORT])
            role = str(user_input.get(CONF_LOCAL_ROLE) or LOCAL_DEFAULT_ROLE).strip()
            password = str(user_input[CONF_LOCAL_PASSWORD])
            verify_ssl = bool(user_input.get(CONF_LOCAL_VERIFY_SSL, False))
            prev_host, prev_port, prev_role, prev_verify = host, port, role, verify_ssl

            session = async_get_clientsession(self.hass, verify_ssl=verify_ssl)
            client = E64WsLocalWssClient(
                session,
                host,
                password,
                role=role,
                wss_port=port,
                verify_ssl=verify_ssl,
            )
            try:
                snap = await client.async_fetch_snapshot()
            except LocalWssAuthError as err:
                _LOGGER.warning("E64 WS local auth failed for %s:%s: %s", host, port, err)
                errors["base"] = "invalid_local_auth"
                error_detail = str(err)
            except LocalWssError as err:
                _LOGGER.warning("E64 WS local connection failed for %s:%s: %s", host, port, err)
                errors["base"] = "cannot_connect_local"
                error_detail = str(err)
            else:
                self._data.update(
                    {
                        CONF_LOCAL_HOST: host,
                        CONF_LOCAL_WSS_PORT: port,
                        CONF_LOCAL_ROLE: role,
                        CONF_LOCAL_PASSWORD: password,
                        CONF_LOCAL_VERIFY_SSL: verify_ssl,
                    }
                )
                mi = (
                    snap.machine_info.get("data")
                    if isinstance(snap.machine_info.get("data"), dict)
                    else snap.machine_info
                )
                if isinstance(mi, dict) and mi.get("serial") and not self._data.get(CONF_DEVICE_SERIAL):
                    self._data[CONF_DEVICE_SERIAL] = str(mi["serial"])
                return await self._async_next_step("local_wss")

        schema = vol.Schema(
            {
                vol.Required(CONF_LOCAL_HOST, default=prev_host): str,
                vol.Required(CONF_LOCAL_WSS_PORT, default=prev_port): vol.All(
                    vol.Coerce(int), vol.Range(min=1, max=65535)
                ),
                vol.Required(CONF_LOCAL_ROLE, default=prev_role): str,
                vol.Required(CONF_LOCAL_PASSWORD): str,
                vol.Required(CONF_LOCAL_VERIFY_SSL, default=prev_verify): bool,
            }
        )
        return self.async_show_form(
            step_id="local_wss",
            data_schema=schema,
            errors=errors,
            description_placeholders={
                "error_detail": f"\n\nDetails: {error_detail}" if error_detail else ""
            },
        )

    async def _async_finish_entry(self) -> ConfigFlowResult:
        """Assign unique ID and create the ConfigEntry."""
        unique_id = (
            self._data.get(CONF_DEVICE_ID)
            or self._data.get(CONF_DEVICE_SERIAL)
            or self._data.get(CONF_LOCAL_HOST)
            or (
                f"cloud_{self._data.get(CONF_CLOUD_USERNAME)}_{self._data.get(CONF_STORE_ID)}"
                if self._data.get(CONF_ENABLE_CLOUD)
                else f"gbs_{self._data.get(CONF_GBS_PORT, DEFAULT_GBS_PORT)}"
            )
        )
        await self.async_set_unique_id(str(unique_id))
        self._abort_if_unique_id_configured()

        title = str(self._data.get(CONF_DEVICE_NAME) or "Mahlkönig E64 WS")
        return self.async_create_entry(title=title, data=self._data)

    # ── Reauth Flow (Sync Cloud credentials) ─────────────────────────────────

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Handle Sync Cloud re-authentication."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for updated Sync Cloud password and validate it."""
        errors: dict[str, str] = {}
        reauth_entry = self._get_reauth_entry()
        username = str(reauth_entry.data.get(CONF_CLOUD_USERNAME, ""))

        if user_input is not None:
            new_password = str(user_input[CONF_CLOUD_PASSWORD])
            session = async_get_clientsession(self.hass)
            api = MahlkoenigSyncApiClient(
                session,
                username,
                new_password,
                store_id=reauth_entry.data.get(CONF_STORE_ID),
                company_id=reauth_entry.data.get(CONF_COMPANY_ID),
            )
            try:
                await api.async_login()
            except MahlkoenigAuthError:
                errors["base"] = "invalid_auth"
            except MahlkoenigApiError:
                errors["base"] = "cannot_connect"
            else:
                return self.async_update_reload_and_abort(
                    reauth_entry,
                    data_updates={CONF_CLOUD_PASSWORD: new_password},
                )

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema({vol.Required(CONF_CLOUD_PASSWORD): str}),
            errors=errors,
            description_placeholders={"username": username},
        )


class MahlkoenigE64WsOptionsFlow(OptionsFlow):
    """Runtime options for polling, GbS server, MARO Auto-Sync, and burr thresholds."""

    def __init__(self, config_entry: ConfigEntry) -> None:
        self._entry = config_entry

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Edit integration options."""
        if user_input is not None:
            return self.async_create_entry(title="", data=user_input)

        opts = self._entry.options
        data = self._entry.data
        schema = vol.Schema(
            {
                vol.Required(
                    CONF_SCAN_INTERVAL,
                    default=opts.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL),
                ): vol.All(vol.Coerce(int), vol.Range(min=15, max=900)),
                vol.Required(
                    CONF_STATS_SCAN_INTERVAL,
                    default=opts.get(CONF_STATS_SCAN_INTERVAL, DEFAULT_STATS_SCAN_INTERVAL),
                ): vol.All(vol.Coerce(int), vol.Range(min=60, max=3600)),
                vol.Required(
                    CONF_BURR_HEALTH_THRESHOLD,
                    default=opts.get(CONF_BURR_HEALTH_THRESHOLD, DEFAULT_BURR_HEALTH_THRESHOLD),
                ): vol.All(vol.Coerce(int), vol.Range(min=5, max=50)),
                vol.Required(
                    CONF_ENABLE_GBS,
                    default=opts.get(CONF_ENABLE_GBS, data.get(CONF_ENABLE_GBS, False)),
                ): bool,
                vol.Required(
                    CONF_GBS_PORT,
                    default=opts.get(CONF_GBS_PORT, data.get(CONF_GBS_PORT, DEFAULT_GBS_PORT)),
                ): vol.All(vol.Coerce(int), vol.Range(min=1, max=65535)),
                vol.Required(
                    CONF_MARO_AUTO_SYNC,
                    default=opts.get(CONF_MARO_AUTO_SYNC, data.get(CONF_MARO_AUTO_SYNC, True)),
                ): bool,
                vol.Required(
                    CONF_GBS_FINISHING_HOLD,
                    default=opts.get(
                        CONF_GBS_FINISHING_HOLD,
                        data.get(CONF_GBS_FINISHING_HOLD, DEFAULT_GBS_FINISHING_HOLD),
                    ),
                ): vol.All(vol.Coerce(float), vol.Range(min=3.0, max=60.0)),
                vol.Required(
                    CONF_GBS_SHOT_WINDOW,
                    default=opts.get(
                        CONF_GBS_SHOT_WINDOW,
                        data.get(CONF_GBS_SHOT_WINDOW, DEFAULT_GBS_SHOT_WINDOW),
                    ),
                ): vol.All(vol.Coerce(int), vol.Range(min=0, max=3600)),
                vol.Required(
                    CONF_GBS_ACCEPT_BROWSER_HEADERS,
                    default=opts.get(CONF_GBS_ACCEPT_BROWSER_HEADERS, False),
                ): bool,
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema)
