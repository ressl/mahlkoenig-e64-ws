"""Config flow, reconfigure flow, TOFU TLS pinning, reauth flow, and options flow for Mahlkönig E64 WS."""

from __future__ import annotations

from collections.abc import Mapping
import logging
from typing import Any

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
    OptionsFlowWithReload,
)
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo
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
    CONF_ENABLE_LOCAL_DEV_CONTROL,
    CONF_ENABLE_LOCAL_WSS,
    CONF_GBS_ACCEPT_BROWSER_HEADERS,
    CONF_GBS_BIND_HOST,
    CONF_GBS_FINISHING_HOLD,
    CONF_GBS_MACHINE_SERIAL,
    CONF_GBS_PORT,
    CONF_GBS_SHOT_WINDOW,
    CONF_LOCAL_CERTIFICATE,
    CONF_LOCAL_HOST,
    CONF_LOCAL_PASSWORD,
    CONF_LOCAL_ROLE,
    CONF_LOCAL_VERIFY_SSL,
    CONF_LOCAL_WSS_LIVE_POLL,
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
    DEFAULT_LOCAL_WSS_LIVE_POLL,
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_STATS_SCAN_INTERVAL,
    DOMAIN,
    LOCAL_DEFAULT_ROLE,
    LOCAL_WSS_DEFAULT_PORT,
)
from .local_host import sanitize_local_host
from .local_session import local_flow_session
from .local_wss import (
    E64WsLocalWssClient,
    LocalWssAuthError,
    LocalWssCertificateError,
    LocalWssError,
    LocalWssSnapshot,
)
from .sync_api import (
    MahlkoenigApiError,
    MahlkoenigAuthError,
    MahlkoenigSyncApiClient,
    SyncDiscoveryResult,
    device_store_id,
    parse_store_id,
)
from .tls import (
    E64CertificateError,
    async_fetch_grinder_certificates,
    bundle_fingerprints,
    create_ssl_context,
    format_certificate_list,
    join_pem_bundle,
    validate_certificate,
)

_LOGGER = logging.getLogger(__name__)
_PASSWORD_SELECTOR = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))

_CLOUD_DATA_KEYS = (
    CONF_CLOUD_USERNAME,
    CONF_CLOUD_PASSWORD,
    CONF_STORE_ID,
    CONF_STORE_NAME,
    CONF_COMPANY_ID,
    CONF_DEVICE_ID,
)

_LOCAL_WSS_DATA_KEYS = (
    CONF_LOCAL_HOST,
    CONF_LOCAL_WSS_PORT,
    CONF_LOCAL_ROLE,
    CONF_LOCAL_PASSWORD,
    CONF_LOCAL_VERIFY_SSL,
    CONF_LOCAL_CERTIFICATE,
)


def _entry_path_count(data: Mapping[str, Any], options: Mapping[str, Any]) -> int:
    cloud = bool(data.get(CONF_ENABLE_CLOUD))
    gbs = bool(options.get(CONF_ENABLE_GBS, data.get(CONF_ENABLE_GBS, False)))
    wss = bool(data.get(CONF_ENABLE_LOCAL_WSS) and data.get(CONF_LOCAL_HOST))
    return int(cloud) + int(gbs) + int(wss)


async def _async_grinder_serial(client: E64WsLocalWssClient, snap: LocalWssSnapshot) -> str:
    """Prefer the grinder serial shared with Sync Cloud, then the board serial."""
    for response, key in ((snap.driver_config, "grinderSn"), (snap.machine_info, "serial")):
        data = response.get("data")
        if not isinstance(data, dict):
            data = response
        if serial := str(data.get(key) or "").strip():
            return serial
    try:
        version = await client.async_get_version_info()
    except LocalWssError:
        return ""
    return str(version.get("board_serial") or "").strip()


class MahlkoenigE64WsConfigFlow(ConfigFlow, domain=DOMAIN):
    """Multi-path setup, reconfigure, TOFU TLS pinning, and reauth flow for Mahlkönig E64 WS."""

    VERSION = 1

    def __init__(self) -> None:
        self._data: dict[str, Any] = {}
        self._discovery: SyncDiscoveryResult | None = None
        self._reconfigure_entry: ConfigEntry | None = None
        self._reauth_entry: ConfigEntry | None = None
        self._pending_tofu: dict[str, Any] | None = None
        self._local_wss_retry_error: tuple[str, str] | None = None
        self._local_wss_prefill: dict[str, Any] | None = None
        self._discovered_host: str | None = None
        self._discovered_serial: str | None = None
        self._discovered_name: str | None = None

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        """Return the options flow handler."""
        return MahlkoenigE64WsOptionsFlow()

    def _active_entry(self) -> ConfigEntry | None:
        return self._reconfigure_entry or self._reauth_entry

    # ── Zeroconf / mDNS Auto-Discovery ───────────────────────────────────────

    async def async_step_zeroconf(
        self, discovery_info: ZeroconfServiceInfo
    ) -> ConfigFlowResult:
        """Handle local mDNS/Zeroconf discovery of a Mahlkönig E64 WS grinder."""
        host = sanitize_local_host(str(discovery_info.host or ""))
        if not host:
            return self.async_abort(reason="unknown")

        props = discovery_info.properties or {}
        serial = str(props.get("serialno") or "").strip() or None
        grinder_name = str(props.get("grindername") or "").strip()

        # Check whether an existing entry already tracks this board serial, grinder S/N, or host
        for existing in self._async_current_entries():
            ex_host = str(existing.data.get(CONF_LOCAL_HOST) or "").strip()
            ex_serial = str(existing.data.get(CONF_DEVICE_SERIAL) or "").strip()
            ex_dev_id = str(existing.data.get(CONF_DEVICE_ID) or "").strip()
            ex_uid = str(existing.unique_id or "").strip()
            coord_data = getattr(getattr(existing, "runtime_data", None), "data", None)
            ex_board_sn = str(getattr(coord_data, "board_serial", "") or "").strip()
            ex_runtime_sn = str(getattr(coord_data, "serial", "") or "").strip()
            known_ids = {s for s in (ex_serial, ex_dev_id, ex_uid, ex_board_sn, ex_runtime_sn) if s}
            if (serial and serial in known_ids) or (ex_host and ex_host == host):
                if existing.data.get(CONF_ENABLE_LOCAL_WSS) and ex_host != host:
                    # Guard against unauthenticated mDNS spoofing: require a pinned TLS cert
                    # AND verify the new IP presents a matching fingerprint before repointing.
                    pinned_pem = str(existing.data.get(CONF_LOCAL_CERTIFICATE) or "").strip()
                    allow_update = False
                    if pinned_pem:
                        pinned_fps = bundle_fingerprints(pinned_pem)
                        wss_port = int(
                            existing.data.get(CONF_LOCAL_WSS_PORT, LOCAL_WSS_DEFAULT_PORT)
                        )
                        try:
                            probed = await async_fetch_grinder_certificates(host, wss_port)
                            allow_update = bool(probed) and all(
                                item.info.fingerprint in pinned_fps for item in probed
                            )
                        except Exception:  # noqa: BLE001
                            allow_update = False
                        if not allow_update:
                            _LOGGER.warning(
                                "Ignoring Zeroconf IP change to %s for %s: TLS certificate does not match pinned fingerprint",
                                host,
                                existing.title,
                            )
                    if allow_update:
                        self.hass.config_entries.async_update_entry(
                            existing,
                            data={**existing.data, CONF_LOCAL_HOST: host},
                        )
                        self.hass.config_entries.async_schedule_reload(existing.entry_id)
                return self.async_abort(reason="already_configured")

        unique = serial or host
        await self.async_set_unique_id(unique)
        self._abort_if_unique_id_configured()

        self._discovered_host = host
        self._discovered_serial = serial
        self._discovered_name = (
            f"Mahlkönig E64 WS ({serial})" if serial else (grinder_name or "Mahlkönig E64 WS")
        )
        self.context["title_placeholders"] = {
            "name": self._discovered_name,
            "host": host,
        }
        return await self.async_step_zeroconf_confirm()

    async def async_step_zeroconf_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm setting up the Zeroconf-discovered E64 WS grinder."""
        host = self._discovered_host or ""
        name = self._discovered_name or "Mahlkönig E64 WS"
        if user_input is not None:
            self._data = {
                CONF_DEVICE_NAME: str(user_input.get(CONF_DEVICE_NAME) or name).strip(),
                CONF_ENABLE_CLOUD: bool(user_input.get(CONF_ENABLE_CLOUD, False)),
                CONF_ENABLE_GBS: bool(user_input.get(CONF_ENABLE_GBS, True)),
                CONF_ENABLE_LOCAL_WSS: True,
                CONF_LOCAL_HOST: host,
            }
            if self._discovered_serial:
                self._data[CONF_DEVICE_SERIAL] = self._discovered_serial
            self._local_wss_prefill = {"host": host, "port": LOCAL_WSS_DEFAULT_PORT, "role": LOCAL_DEFAULT_ROLE}
            return await self._async_next_step("user")

        schema = vol.Schema(
            {
                vol.Required(CONF_DEVICE_NAME, default=name): str,
                vol.Required(CONF_ENABLE_GBS, default=True): bool,
                vol.Required(CONF_ENABLE_CLOUD, default=False): bool,
            }
        )
        return self.async_show_form(
            step_id="zeroconf_confirm",
            data_schema=schema,
            description_placeholders={
                "name": name,
                "host": host,
                "serial": self._discovered_serial or "—",
            },
        )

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
        """Route sequentially through setup, or apply updates for reconfigure/reauth."""
        if self._reconfigure_entry is not None:
            previous = self._reconfigure_entry.data
            merged = dict(previous)
            if completed_step == "cloud":
                # A different account may have no company or named store.
                for key in _CLOUD_DATA_KEYS:
                    merged.pop(key, None)
                if not previous.get(CONF_ENABLE_LOCAL_WSS):
                    merged.pop(CONF_DEVICE_SERIAL, None)
            merged.update(self._data)
            return self.async_update_reload_and_abort(
                self._reconfigure_entry,
                data=merged,
                reason="reconfigure_successful",
            )
        if self._reauth_entry is not None:
            merged = {**self._reauth_entry.data, **self._data}
            return self.async_update_reload_and_abort(
                self._reauth_entry,
                data=merged,
                reason="reauth_successful",
            )

        # Configure the grinder once, then reuse its verified WSS host for GbS.
        order = ["user", "cloud", "local_wss", "gbs"]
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
        """Configure or update Mahlkönig Sync Cloud credentials with automatic discovery."""
        errors: dict[str, str] = {}
        active = self._active_entry()
        default_user = str(active.data.get(CONF_CLOUD_USERNAME) or "") if active else ""
        default_store = (
            str(active.data.get(CONF_STORE_ID))
            if active and active.data.get(CONF_STORE_ID) is not None
            else ""
        )

        if user_input is not None:
            username = str(user_input[CONF_CLOUD_USERNAME]).strip()
            password = str(user_input[CONF_CLOUD_PASSWORD])
            raw_store = str(user_input.get(CONF_STORE_ID) or "").strip()
            manual_store_id = parse_store_id(raw_store)
            if raw_store and manual_store_id is None:
                errors[CONF_STORE_ID] = "invalid_store_id"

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
                    if active and (current_id := active.data.get(CONF_DEVICE_ID)):
                        # Reconfigure updates the existing grinder. Keep its identity
                        # even when another device is the only one listed.
                        discovery.devices = [
                            dev for dev in discovery.devices
                            if str(dev.get("deviceId")) == str(current_id)
                        ]
                        if not discovery.devices:
                            return self.async_abort(reason="grinder_not_found")
                    self._discovery = discovery
                    self._data[CONF_ENABLE_CLOUD] = True
                    self._data[CONF_CLOUD_USERNAME] = username
                    self._data[CONF_CLOUD_PASSWORD] = password
                    if discovery.company_id is not None:
                        self._data[CONF_COMPANY_ID] = discovery.company_id

                    if manual_store_id is not None:
                        self._data[CONF_STORE_ID] = manual_store_id

                    if len(discovery.stores) > 1 or len(discovery.devices) > 1:
                        return await self.async_step_cloud_select()

                    if len(discovery.stores) == 1:
                        st = discovery.stores[0]
                        self._data[CONF_STORE_ID] = int(st["storeId"])
                        info = st.get("info") if isinstance(st.get("info"), dict) else {}
                        if info.get("name"):
                            self._data[CONF_STORE_NAME] = str(info["name"])
                    if discovery.devices:
                        self._set_cloud_device(discovery.devices[0])
                    return await self._async_next_step("cloud")

        schema = vol.Schema(
            {
                vol.Required(CONF_CLOUD_USERNAME, default=default_user): str,
                vol.Required(CONF_CLOUD_PASSWORD): _PASSWORD_SELECTOR,
                vol.Optional(CONF_STORE_ID, default=default_store): str,
            }
        )
        return self.async_show_form(step_id="cloud", data_schema=schema, errors=errors)

    def _set_cloud_device(self, picked: dict[str, Any]) -> None:
        """Save the selected grinder while respecting a custom name."""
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
        errors: dict[str, str] = {}
        store_options: dict[str, str] = {}
        for st in discovery.stores:
            sid = str(st["storeId"])
            info = st.get("info") if isinstance(st.get("info"), dict) else {}
            label = info.get("name") or f"Store {sid}"
            store_options[sid] = f"{label} (#{sid})"

        device_options: dict[str, str] = {}
        devices: dict[str, dict[str, Any]] = {}
        for dev in discovery.devices:
            did = str(dev.get("deviceId") or "")
            if not did:
                continue
            name = dev.get("name") or dev.get("type") or "Grinder"
            serial = dev.get("serial") or did
            devices[did] = dev
            store = store_options.get(str(device_store_id(dev)))
            device_options[did] = f"{name} ({serial})"
            if store and len(store_options) > 1:
                device_options[did] += f" — {store}"

        if user_input is not None:
            store_id = parse_store_id(user_input.get(CONF_STORE_ID))
            picked = devices.get(str(user_input.get(CONF_DEVICE_ID)))
            if picked and store_id and device_store_id(picked) not in (None, store_id):
                errors[CONF_DEVICE_ID] = "store_device_mismatch"
            else:
                if store_id:
                    self._data[CONF_STORE_ID] = store_id
                    self._data[CONF_STORE_NAME] = store_options[str(store_id)]
                if picked:
                    self._set_cloud_device(picked)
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
        return self.async_show_form(
            step_id="cloud_select", data_schema=vol.Schema(fields), errors=errors
        )

    # ── Local Grind-by-Sync (Xenia M2M Server) ───────────────────────────────

    async def async_step_gbs(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Configure or update the embedded local Grind-by-Sync ('Xenia') HTTP server."""
        active = self._active_entry()
        opts = active.options if active else {}
        data = active.data if active else self._data
        host = sanitize_local_host(str(data.get(CONF_LOCAL_HOST) or ""))
        reuse_wss_host = bool(data.get(CONF_ENABLE_LOCAL_WSS) and host)
        errors: dict[str, str] = {}
        if user_input is not None and not reuse_wss_host:
            host = sanitize_local_host(str(user_input.get(CONF_LOCAL_HOST) or ""))
            if not host:
                errors[CONF_LOCAL_HOST] = "invalid_host"

        if user_input is not None and not errors:
            gbs_updates = {
                CONF_ENABLE_GBS: True,
                CONF_LOCAL_HOST: host,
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
            if self._reconfigure_entry is not None:
                merged_data = {**self._reconfigure_entry.data, **gbs_updates}
                merged_opts = {
                    **opts,
                    CONF_ENABLE_GBS: True,
                    CONF_GBS_PORT: gbs_updates[CONF_GBS_PORT],
                    CONF_MARO_AUTO_SYNC: gbs_updates[CONF_MARO_AUTO_SYNC],
                    CONF_GBS_FINISHING_HOLD: gbs_updates[CONF_GBS_FINISHING_HOLD],
                    CONF_GBS_SHOT_WINDOW: gbs_updates[CONF_GBS_SHOT_WINDOW],
                }
                # An older bind address in options must not override the new one.
                merged_opts.pop(CONF_GBS_BIND_HOST, None)
                return self.async_update_reload_and_abort(
                    self._reconfigure_entry,
                    data=merged_data,
                    options=merged_opts,
                    reason="reconfigure_successful",
                )
            self._data.update(gbs_updates)
            return await self._async_next_step("gbs")

        host_fields = {} if reuse_wss_host else {vol.Required(CONF_LOCAL_HOST, default=host): str}
        schema = vol.Schema(
            {
                **host_fields,
                vol.Required(
                    CONF_GBS_BIND_HOST,
                    default=opts.get(
                        CONF_GBS_BIND_HOST, data.get(CONF_GBS_BIND_HOST, DEFAULT_GBS_BIND_HOST)
                    ),
                ): str,
                vol.Required(
                    CONF_GBS_PORT,
                    default=opts.get(CONF_GBS_PORT, data.get(CONF_GBS_PORT, DEFAULT_GBS_PORT)),
                ): vol.All(vol.Coerce(int), vol.Range(min=1, max=65535)),
                vol.Required(
                    CONF_MARO_AUTO_SYNC,
                    default=opts.get(
                        CONF_MARO_AUTO_SYNC, data.get(CONF_MARO_AUTO_SYNC, True)
                    ),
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
                vol.Optional(
                    CONF_GBS_MACHINE_SERIAL,
                    default=data.get(CONF_GBS_MACHINE_SERIAL, DEFAULT_GBS_MACHINE_SERIAL),
                ): str,
            }
        )
        if user_input:
            schema = self.add_suggested_values_to_schema(schema, user_input)
        return self.async_show_form(step_id="gbs", data_schema=schema, errors=errors)

    # ── Local On-Grinder HTTPS / WSS Live Telemetry + TOFU Pinning ───────────

    async def _async_test_and_store_local_wss(
        self,
        *,
        host: str,
        port: int,
        role: str,
        password: str,
        pem_bundle: str | None,
    ) -> tuple[str | None, str]:
        """Verify Local WSS login & snapshot with pinned (or system-CA) TLS."""
        ssl_ctx = None
        if pem_bundle:
            try:
                ssl_ctx = await self.hass.async_add_executor_job(create_ssl_context, pem_bundle)
            except E64CertificateError as err:
                return "invalid_certificate", str(err)[:220]

        try:
            with local_flow_session(self.hass) as session:
                client = E64WsLocalWssClient(
                    session,
                    host,
                    password,
                    role=role,
                    wss_port=port,
                    verify_ssl=True,
                    ssl_context=ssl_ctx,
                )
                snap = await client.async_fetch_snapshot(include_config=True)
                if not self._data.get(CONF_DEVICE_SERIAL) and (
                    serial := await _async_grinder_serial(client, snap)
                ):
                    self._data[CONF_DEVICE_SERIAL] = serial
        except LocalWssAuthError as err:
            _LOGGER.warning("E64 WS local auth failed for %s:%s: %s", host, port, err)
            return "invalid_local_auth", str(err)[:220]
        except LocalWssCertificateError as err:
            _LOGGER.warning("E64 WS local TLS failed for %s:%s: %s", host, port, err)
            return "invalid_certificate", str(err)[:220]
        except LocalWssError as err:
            _LOGGER.warning("E64 WS local connection failed for %s:%s: %s", host, port, err)
            return "cannot_connect_local", str(err)[:220]

        self._data.update(
            {
                CONF_ENABLE_LOCAL_WSS: True,
                CONF_LOCAL_HOST: host,
                CONF_LOCAL_WSS_PORT: port,
                CONF_LOCAL_ROLE: role,
                CONF_LOCAL_PASSWORD: password,
                CONF_LOCAL_VERIFY_SSL: True,
            }
        )
        if pem_bundle:
            self._data[CONF_LOCAL_CERTIFICATE] = pem_bundle
        else:
            self._data.pop(CONF_LOCAL_CERTIFICATE, None)

        return None, ""

    async def async_step_local_wss(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Configure direct LAN HTTPS/WSS telemetry with TLS certificate pinning (TOFU)."""
        errors: dict[str, str] = {}
        error_detail = ""
        if self._local_wss_retry_error is not None:
            err_key, error_detail = self._local_wss_retry_error
            errors["base"] = err_key
            self._local_wss_retry_error = None

        active = self._active_entry()
        prefill = self._local_wss_prefill or {}
        self._local_wss_prefill = None
        existing_password = str(active.data.get(CONF_LOCAL_PASSWORD) or "") if active else ""
        existing_cert = str(active.data.get(CONF_LOCAL_CERTIFICATE) or "").strip() if active else ""
        prev_host = str(
            prefill.get("host") or (active.data.get(CONF_LOCAL_HOST) if active else "") or ""
        )
        prev_port = int(
            prefill.get("port")
            or (active.data.get(CONF_LOCAL_WSS_PORT, LOCAL_WSS_DEFAULT_PORT) if active else LOCAL_WSS_DEFAULT_PORT)
        )
        prev_role = str(
            prefill.get("role")
            or (active.data.get(CONF_LOCAL_ROLE, LOCAL_DEFAULT_ROLE) if active else LOCAL_DEFAULT_ROLE)
        )

        if user_input is not None:
            host = sanitize_local_host(str(user_input[CONF_LOCAL_HOST]))
            port = int(user_input[CONF_LOCAL_WSS_PORT])
            role = str(user_input.get(CONF_LOCAL_ROLE) or LOCAL_DEFAULT_ROLE).strip()
            entered_password = str(user_input.get(CONF_LOCAL_PASSWORD) or "")
            password = entered_password or existing_password
            prev_host, prev_port, prev_role = host, port, role

            if not host:
                errors["base"] = "invalid_host"
            elif not password:
                errors["base"] = "invalid_local_auth"
                error_detail = "Owner password is required."
            else:
                try:
                    fetched = await async_fetch_grinder_certificates(host, port)
                except (OSError, TimeoutError, ValueError) as err:
                    _LOGGER.warning("Could not fetch E64 WS TLS cert from %s:%s: %s", host, port, err)
                    errors["base"] = "cannot_connect_local"
                    error_detail = str(err)[:220]
                except E64CertificateError as err:
                    errors["base"] = "invalid_certificate"
                    error_detail = str(err)[:220]
                else:
                    try:
                        for item in fetched:
                            validate_certificate(item.info)
                    except E64CertificateError as err:
                        errors["base"] = "invalid_certificate"
                        error_detail = str(err)[:220]
                    else:
                        new_fps = {item.info.fingerprint for item in fetched}
                        old_fps = bundle_fingerprints(existing_cert)

                        # Skip TOFU ONLY when every live cert is already in the pinned bundle;
                        # keep existing_cert untouched so no unshown certificate is ever pinned.
                        if old_fps and new_fps.issubset(old_fps):
                            err_key, error_detail = await self._async_test_and_store_local_wss(
                                host=host,
                                port=port,
                                role=role,
                                password=password,
                                pem_bundle=existing_cert,
                            )
                            if err_key is None:
                                return await self._async_next_step("local_wss")
                            errors["base"] = err_key
                        else:
                            # Show explicit TOFU confirmation listing EVERY fetched certificate
                            self._pending_tofu = {
                                "host": host,
                                "port": port,
                                "role": role,
                                "password": password,
                                "fetched": fetched,
                                "pem": join_pem_bundle(fetched),
                                "old_fingerprints": old_fps,
                            }
                            if old_fps:
                                return await self.async_step_certificate_changed()
                            return await self.async_step_trust_certificate()

        pw_field = (
            vol.Optional(CONF_LOCAL_PASSWORD)
            if existing_password
            else vol.Required(CONF_LOCAL_PASSWORD)
        )
        schema = vol.Schema(
            {
                vol.Required(CONF_LOCAL_HOST, default=prev_host): str,
                vol.Required(CONF_LOCAL_WSS_PORT, default=prev_port): vol.All(
                    vol.Coerce(int), vol.Range(min=1, max=65535)
                ),
                vol.Required(CONF_LOCAL_ROLE, default=prev_role): str,
                pw_field: _PASSWORD_SELECTOR,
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

    async def async_step_trust_certificate(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm and pin newly discovered E64 WS TLS certificate(s) (TOFU)."""
        return await self._async_handle_tofu_step("trust_certificate", user_input)

    async def async_step_certificate_changed(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm and pin changed E64 WS TLS certificate(s) showing old & new SHA-256."""
        return await self._async_handle_tofu_step("certificate_changed", user_input)

    async def _async_handle_tofu_step(
        self,
        step_id: str,
        user_input: dict[str, Any] | None,
    ) -> ConfigFlowResult:
        if not self._pending_tofu:
            return await self.async_step_local_wss()

        pending = self._pending_tofu
        fetched = pending["fetched"]
        old_fps: set[str] = pending.get("old_fingerprints") or set()
        errors: dict[str, str] = {}
        error_detail = ""

        if user_input is not None:
            err_key, error_detail = await self._async_test_and_store_local_wss(
                host=pending["host"],
                port=pending["port"],
                role=pending["role"],
                password=pending["password"],
                pem_bundle=pending["pem"],
            )
            if err_key is None:
                self._pending_tofu = None
                return await self._async_next_step("local_wss")
            if err_key == "invalid_local_auth":
                # Return to local_wss form so the user can fix the Owner password!
                self._local_wss_prefill = {
                    "host": pending["host"],
                    "port": pending["port"],
                    "role": pending["role"],
                }
                self._local_wss_retry_error = (err_key, error_detail)
                self._pending_tofu = None
                return await self.async_step_local_wss()
            errors["base"] = err_key

        old_fp_str = ", ".join(sorted(old_fps)) if old_fps else "—"
        return self.async_show_form(
            step_id=step_id,
            data_schema=vol.Schema({}),
            errors=errors,
            description_placeholders={
                "host": pending["host"],
                "old_fingerprint": old_fp_str,
                "cert_details": format_certificate_list(fetched, old_fps),
                "error_detail": f"\n\nDetails: {error_detail}" if error_detail else "",
            },
        )

    async def _async_finish_entry(self) -> ConfigFlowResult:
        """Assign unique ID and create the ConfigEntry."""
        if not self.unique_id:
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

    # ── Reconfigure Flow ─────────────────────────────────────────────────────

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Allow enabling, updating, or disabling any of the 3 E64 WS paths in-place."""
        self._reconfigure_entry = self._get_reconfigure_entry()
        self._data = {}
        data = self._reconfigure_entry.data
        opts = self._reconfigure_entry.options
        active_paths = _entry_path_count(data, opts)

        menu_options = ["cloud", "gbs", "local_wss"]
        if data.get(CONF_ENABLE_CLOUD) and active_paths > 1:
            menu_options.append("disable_cloud")
        if opts.get(CONF_ENABLE_GBS, data.get(CONF_ENABLE_GBS, False)) and active_paths > 1:
            menu_options.append("disable_gbs")
        if data.get(CONF_ENABLE_LOCAL_WSS) and active_paths > 1:
            menu_options.append("disable_local_wss")

        return self.async_show_menu(step_id="reconfigure", menu_options=menu_options)

    async def async_step_disable_cloud(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Disable Mahlkönig Sync Cloud while keeping Local GbS / Local WSS."""
        if self._reconfigure_entry is None:
            return self.async_abort(reason="unknown")
        if user_input is not None:
            updated = {
                k: v for k, v in self._reconfigure_entry.data.items() if k not in _CLOUD_DATA_KEYS
            }
            updated[CONF_ENABLE_CLOUD] = False
            if not updated.get(CONF_ENABLE_LOCAL_WSS):
                updated.pop(CONF_DEVICE_SERIAL, None)
            return self.async_update_reload_and_abort(
                self._reconfigure_entry,
                data=updated,
                reason="reconfigure_successful",
            )
        return self.async_show_form(step_id="disable_cloud", data_schema=vol.Schema({}))

    async def async_step_disable_gbs(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Disable Local Grind-by-Sync server while keeping other paths."""
        if self._reconfigure_entry is None:
            return self.async_abort(reason="unknown")
        if user_input is not None:
            updated_data = {**self._reconfigure_entry.data, CONF_ENABLE_GBS: False}
            updated_opts = {**self._reconfigure_entry.options, CONF_ENABLE_GBS: False}
            return self.async_update_reload_and_abort(
                self._reconfigure_entry,
                data=updated_data,
                options=updated_opts,
                reason="reconfigure_successful",
            )
        return self.async_show_form(step_id="disable_gbs", data_schema=vol.Schema({}))

    async def async_step_disable_local_wss(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Disable Local On-Grinder WSS while keeping Sync Cloud / Local GbS."""
        if self._reconfigure_entry is None:
            return self.async_abort(reason="unknown")
        if user_input is not None:
            updated = {
                k: v
                for k, v in self._reconfigure_entry.data.items()
                if k not in _LOCAL_WSS_DATA_KEYS
            }
            updated[CONF_ENABLE_LOCAL_WSS] = False
            entry = self._reconfigure_entry
            if entry.options.get(CONF_ENABLE_GBS, entry.data.get(CONF_ENABLE_GBS)) and (
                host := entry.data.get(CONF_LOCAL_HOST)
            ):
                updated[CONF_LOCAL_HOST] = host
            return self.async_update_reload_and_abort(
                self._reconfigure_entry,
                data=updated,
                reason="reconfigure_successful",
            )
        return self.async_show_form(step_id="disable_local_wss", data_schema=vol.Schema({}))

    # ── Reauth Flow (Sync Cloud & Local WSS credentials / TLS rotation) ──────

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Handle Sync Cloud or Local WSS re-authentication."""
        self._reauth_entry = self._get_reauth_entry()
        self._data = {}
        ctx = self.context or {}
        if ctx.get("mk_tls_reauth") or ctx.get("mk_local_wss_reauth"):
            return await self.async_step_local_wss()

        has_cloud = bool(self._reauth_entry.data.get(CONF_ENABLE_CLOUD))
        has_wss = bool(
            self._reauth_entry.data.get(CONF_ENABLE_LOCAL_WSS)
            and self._reauth_entry.data.get(CONF_LOCAL_HOST)
        )
        if has_cloud and has_wss:
            return self.async_show_menu(
                step_id="reauth_menu",
                menu_options=["reauth_confirm", "local_wss"],
            )
        if has_wss and not has_cloud:
            return await self.async_step_local_wss()
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for updated Sync Cloud password and validate it."""
        errors: dict[str, str] = {}
        reauth_entry = self._reauth_entry or self._get_reauth_entry()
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
            data_schema=vol.Schema({vol.Required(CONF_CLOUD_PASSWORD): _PASSWORD_SELECTOR}),
            errors=errors,
            description_placeholders={"username": username},
        )


class MahlkoenigE64WsOptionsFlow(OptionsFlowWithReload):
    """Runtime options for polling, GbS server, MARO Auto-Sync, and burr thresholds."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Edit integration options."""
        opts = self.config_entry.options
        data = self.config_entry.data
        errors: dict[str, str] = {}
        if user_input is not None:
            if not _entry_path_count(data, user_input):
                errors["base"] = "no_mode_selected"
            elif user_input.get(CONF_ENABLE_GBS) and not sanitize_local_host(
                str(data.get(CONF_LOCAL_HOST) or "")
            ):
                errors[CONF_ENABLE_GBS] = "gbs_host_required"
            else:
                return self.async_create_entry(title="", data=user_input)
            opts = user_input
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
                vol.Optional(
                    CONF_LOCAL_WSS_LIVE_POLL,
                    default=opts.get(CONF_LOCAL_WSS_LIVE_POLL, DEFAULT_LOCAL_WSS_LIVE_POLL),
                ): vol.All(vol.Coerce(int), vol.Range(min=0, max=60)),
                vol.Optional(
                    CONF_ENABLE_LOCAL_DEV_CONTROL,
                    default=opts.get(CONF_ENABLE_LOCAL_DEV_CONTROL, False),
                ): bool,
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
        return self.async_show_form(step_id="init", data_schema=schema, errors=errors)
