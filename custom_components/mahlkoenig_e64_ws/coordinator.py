"""Unified multi-path DataUpdateCoordinator for Mahlkönig E64 WS.

Coordinates all three stock-firmware communication paths:
1. Mahlkönig Sync Cloud API (multi-tier fast/medium/slow polling + writes)
2. Local Grind-by-Sync ('Xenia' M2M HTTP server + MARO Model 1 auto-sync)
3. Local On-Grinder HTTPS REST + persistent WSS telemetry (live burr µm,
   real-time scale & state stream, local SQLite database & Wi-Fi metadata)
"""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
import inspect
import logging
import time
from typing import Any

from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntry, ConfigEntryState
from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .analytics import (
    GrindSummary,
    compute_today_grind_stats,
    extract_cloud_error_summary,
    extract_device_status,
    extract_hardware_faults,
    nested_get,
    parse_timestamp,
    summarize_grind_record,
    summarize_local_grind_record,
    summarize_wss_driver_state,
)
from .const import (
    CONF_BURR_HEALTH_THRESHOLD,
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
    CONF_LOCAL_WSS_LIVE_POLL,
    CONF_MARO_AUTO_SYNC,
    CONF_SCAN_INTERVAL,
    CONF_STATS_SCAN_INTERVAL,
    DEFAULT_BURR_HEALTH_THRESHOLD,
    DEFAULT_GBS_BIND_HOST,
    DEFAULT_GBS_FINISHING_HOLD,
    DEFAULT_GBS_MACHINE_SERIAL,
    DEFAULT_GBS_PORT,
    DEFAULT_GBS_SHOT_WINDOW,
    DEFAULT_LOCAL_WSS_LIVE_POLL,
    DEFAULT_MODEL,
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_STATS_SCAN_INTERVAL,
    DOMAIN,
    EVENT_GBS_BREW_START,
    EVENT_GBS_GRIND,
    EVENT_GBS_SHOT_REPORTED,
    EVENT_MARO_NEW_SHOT,
    EVENT_MARO_STATUS_CHANGED,
    EVENT_NEW_GRIND,
    GBS_MARO_FAST_POLL_INITIAL_DELAY_S,
    GBS_MARO_FAST_POLL_INTERVAL_S,
    GBS_MARO_FAST_POLL_MAX_ATTEMPTS,
    LOCAL_DB_MIN_REFRESH_INTERVAL_S,
    LOCAL_DB_PERIODIC_INTERVAL_S,
    LOCAL_WIFI_SCAN_INTERVAL_S,
    LOCAL_WSS_ACTIVE_POLL_S,
    LOCAL_WSS_TOLERATED_FAILURES,
    RECENT_GRINDS_LIMIT,
    SLOW_TIER_INTERVAL,
)
from .gbs_server import GbsGrindResult, GbsShotRecord, GbsStateMachine, LocalGbsHttpServer
from .local_db import (
    LocalDatabaseError,
    LocalDatabaseSnapshot,
    parse_local_database_bytes,
)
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
    MahlkoenigForbiddenError,
    MahlkoenigSyncApiClient,
)
from .tls import E64CertificateError, bundle_expiry_summary, is_certificate_expired

_LOGGER = logging.getLogger(__name__)

_MARO_READY = ("ready_hybrid", "ready_cloud")
_MARO_STATUS_PRIORITY = (
    *_MARO_READY,
    "maro_cloud_unavailable",
    "maro_cloud_paused",
    "maro_local_only",
)


def _maro_coordinator_status(coord: Any) -> str:
    """Read the optional MARO integration's capabilities, including older cloud-only versions."""
    if not getattr(coord, "cloud_enabled", True):
        if getattr(coord, "cloud_configured", False):
            return "maro_cloud_paused"
        return "maro_local_only"
    if not getattr(coord, "cloud_available", getattr(coord, "last_update_success", True)):
        return "maro_cloud_unavailable"
    return "ready_hybrid" if getattr(coord, "local_enabled", False) else "ready_cloud"


@dataclass(slots=True)
class E64WsCoordinatorData:
    """Unified snapshot across Sync Cloud, Local GbS, and Local HTTPS/WSS."""

    # Device identity
    device_name: str = "Mahlkönig E64 WS"
    device_id: str | None = None
    model: str = DEFAULT_MODEL
    serial: str | None = None
    board_serial: str | None = None
    board_revision: str | None = None
    rootfs_version: str | None = None
    rootfs_type: str | None = None
    mac_address: str | None = None
    hostname: str | None = None
    hmi_sw_version: str | None = None
    esp_sw_version: str | None = None
    bundle_version: str | None = None

    # Path 1: Sync Cloud
    cloud_enabled: bool = False
    cloud_connected: bool = False
    device: dict[str, Any] | None = None
    device_status: dict[str, Any] = field(default_factory=dict)
    device_settings: dict[str, Any] = field(default_factory=dict)
    latest_grind: GrindSummary | None = None
    cloud_latest_grind: GrindSummary | None = None
    recent_grinds: list[dict[str, Any]] = field(default_factory=list)
    shot_history: list[dict[str, Any]] = field(default_factory=list)
    grinds_today: int = 0
    coffee_ground_today_g: float = 0.0
    quick_stats: dict[str, Any] = field(default_factory=dict)
    error_events: list[dict[str, Any]] = field(default_factory=list)
    active_error_count: int = 0
    last_error_text: str | None = None
    unread_notifications: int = 0
    notifications: list[dict[str, Any]] = field(default_factory=list)
    cloud_recipes: list[dict[str, Any]] = field(default_factory=list)
    recipe_slots: list[dict[str, Any]] = field(default_factory=list)
    recipe_threshold: dict[str, Any] | None = None
    latest_firmware_version: str | None = None
    latest_firmware_notes: str = ""
    latest_firmware_url: str | None = None

    # Path 2: Local Grind-by-Sync (Xenia M2M)
    gbs_enabled: bool = False
    gbs_server_running: bool = False
    gbs_server_error: str | None = None
    gbs_port: int = DEFAULT_GBS_PORT
    gbs: dict[str, Any] = field(default_factory=dict)
    last_maro_shot: dict[str, Any] | None = None

    # Path 3: Local On-Grinder HTTPS / REST / WSS
    local_wss_enabled: bool = False
    local_wss: LocalWssSnapshot = field(default_factory=LocalWssSnapshot)
    local_db: LocalDatabaseSnapshot | None = None
    local_db_last_sync: datetime | None = None
    hardware_faults: list[str] = field(default_factory=list)


class MahlkoenigE64WsCoordinator(DataUpdateCoordinator[E64WsCoordinatorData]):
    """Coordinate Sync Cloud, Local GbS M2M server, and Local HTTPS/WSS for E64 WS."""

    config_entry: ConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: ConfigEntry,
        *,
        sync_api: MahlkoenigSyncApiClient | None = None,
        local_wss: E64WsLocalWssClient | None = None,
    ) -> None:
        scan_interval = int(
            config_entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
        )
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=f"{DOMAIN}_{config_entry.entry_id}",
            update_interval=timedelta(seconds=scan_interval),
        )
        self.sync_api = sync_api
        self.local_wss = local_wss
        self._grind_event_listeners: list[Callable[[str, dict[str, Any]], None]] = []
        self._pending_grind_events: list[tuple[str, dict[str, Any]]] = []
        self._local_wss_consecutive_failures: int = 0
        self._local_wss_tls_verified_once: bool = False
        self._local_wss_cert_reauth_started: bool = False
        self._local_wss_auth_reauth_started: bool = False

        self.cloud_enabled = (
            bool(config_entry.data.get(CONF_ENABLE_CLOUD, False)) and sync_api is not None
        )
        gbs_requested = bool(
            config_entry.options.get(
                CONF_ENABLE_GBS, config_entry.data.get(CONF_ENABLE_GBS, False)
            )
        )
        self.local_wss_enabled = (
            bool(config_entry.data.get(CONF_ENABLE_LOCAL_WSS, False))
            and local_wss is not None
        )
        self.local_dev_control_enabled = bool(
            config_entry.options.get(CONF_ENABLE_LOCAL_DEV_CONTROL, False)
        )

        self._stats_interval_s = int(
            config_entry.options.get(CONF_STATS_SCAN_INTERVAL, DEFAULT_STATS_SCAN_INTERVAL)
        )
        self._local_wss_live_poll_s = int(
            config_entry.options.get(CONF_LOCAL_WSS_LIVE_POLL, DEFAULT_LOCAL_WSS_LIVE_POLL)
        )
        self._last_medium_update: float = 0.0
        self._last_slow_update: float = 0.0
        self._last_local_db_sync_mono: float = 0.0
        self._last_local_wifi_sync_mono: float = 0.0
        self._last_local_wifi_scan_mono: float = 0.0
        self._last_local_version_sync_mono: float = 0.0
        self._initialized: bool = False
        self._last_seen_grind_uuid: str | None = None
        self._seen_grind_uuids: OrderedDict[str, None] = OrderedDict()
        self._local_db_uuids_seeded: bool = False
        self._cloud_uuids_seeded: bool = False
        self._last_seen_local_grind_id: int | None = None
        self._local_grind_observed_at: OrderedDict[int, datetime] = OrderedDict()
        self._grind_history_buffer: list[dict[str, Any]] = []
        self._cloud_brew_by_uuid: dict[str, dict[str, Any]] = {}
        self._cloud_ts_by_uuid: dict[str, datetime] = {}
        self._cloud_unavailable_logged: bool = False

        # Concurrency & monotonic sequence guards between stream, post-grind DB, and periodic poll
        self._local_db_lock = asyncio.Lock()
        self._latest_local_db: LocalDatabaseSnapshot | None = None
        self._latest_local_db_sync: datetime | None = None
        self._local_wss_stream_seq: int = 0
        self._stream_backoff_s: float = 5.0
        self._local_db_refresh_pending: bool = False

        # Persistent local WSS stream state
        self._local_wss_stream_task: asyncio.Task[None] | None = None
        self._local_wss_stop_event: asyncio.Event = asyncio.Event()
        self._local_db_refresh_task: asyncio.Task[None] | None = None
        self._last_stream_grind_state: str | None = None
        self._last_stream_result_weight: float | None = None
        self._last_stream_push_sig: tuple[Any, ...] | None = None

        # Runtime settings adjustable via HA Number/Switch/Select entities
        self.burr_health_threshold: int = int(
            config_entry.options.get(CONF_BURR_HEALTH_THRESHOLD, DEFAULT_BURR_HEALTH_THRESHOLD)
        )
        self.maro_auto_sync: bool = bool(
            config_entry.options.get(
                CONF_MARO_AUTO_SYNC, config_entry.data.get(CONF_MARO_AUTO_SYNC, True)
            )
        )
        self._selected_cloud_recipe_id: int | None = None
        self._selected_local_recipe_slot: int | None = None
        self._last_maro_shot: dict[str, Any] | None = None

        # Local Grind-by-Sync state machine & embedded server
        finishing_hold = float(
            config_entry.options.get(
                CONF_GBS_FINISHING_HOLD,
                config_entry.data.get(CONF_GBS_FINISHING_HOLD, DEFAULT_GBS_FINISHING_HOLD),
            )
        )
        shot_window = int(
            config_entry.options.get(
                CONF_GBS_SHOT_WINDOW,
                config_entry.data.get(CONF_GBS_SHOT_WINDOW, DEFAULT_GBS_SHOT_WINDOW),
            )
        )
        gbs_serial = str(
            config_entry.data.get(CONF_GBS_MACHINE_SERIAL, DEFAULT_GBS_MACHINE_SERIAL)
        )
        self.gbs_machine = GbsStateMachine(
            serial=gbs_serial,
            finishing_hold_s=finishing_hold,
            shot_window_s=shot_window,
        )
        self.gbs_port = int(
            config_entry.options.get(
                CONF_GBS_PORT, config_entry.data.get(CONF_GBS_PORT, DEFAULT_GBS_PORT)
            )
        )
        self.gbs_bind_host = str(
            config_entry.options.get(
                CONF_GBS_BIND_HOST,
                config_entry.data.get(CONF_GBS_BIND_HOST, DEFAULT_GBS_BIND_HOST),
            )
        )
        self.gbs_server = LocalGbsHttpServer(
            self.gbs_machine,
            grinder_host=str(config_entry.data.get(CONF_LOCAL_HOST) or ""),
            bind_host=self.gbs_bind_host,
            port=self.gbs_port,
            accept_browser_headers=bool(
                config_entry.options.get(CONF_GBS_ACCEPT_BROWSER_HEADERS, False)
            ),
            on_poll=self._handle_gbs_poll,
            on_grind_result=self._handle_gbs_grind,
            on_brew_start=self._handle_gbs_brew_start,
        )
        # Legacy GbS-only entries have no grinder address. Keep unrelated paths
        # available while the user supplies it through Repairs or Reconfigure.
        self.gbs_requires_host = gbs_requested and not self.gbs_server.grinder_host
        self.gbs_enabled = gbs_requested and not self.gbs_requires_host
        self._last_poll_notify_mono: float = 0.0
        self._unsub_maro_listener: CALLBACK_TYPE | None = None
        self._unsub_maro_status_listener: CALLBACK_TYPE | None = None
        self._maro_fast_poll_task: asyncio.Task[None] | None = None
        self._maro_waiting_for_cloud = False
        self._maro_fast_poll_initial_delay_s: float = GBS_MARO_FAST_POLL_INITIAL_DELAY_S
        self._maro_fast_poll_interval_s: float = GBS_MARO_FAST_POLL_INTERVAL_S
        self._maro_fast_poll_max_attempts: int = GBS_MARO_FAST_POLL_MAX_ATTEMPTS

    def add_grind_event_listener(
        self, listener: Callable[[str, dict[str, Any]], None]
    ) -> Callable[[], None]:
        """Subscribe to native EventEntity grind & GbS notifications."""
        self._grind_event_listeners.append(listener)

        def _remove() -> None:
            if listener in self._grind_event_listeners:
                self._grind_event_listeners.remove(listener)

        return _remove

    def _emit_grind_event(self, event_type: str, event_data: dict[str, Any]) -> None:
        clean = {
            k: v
            for k, v in event_data.items()
            if k not in ("entry_id", "grinder_ip") and v is not None
        }
        for listener in list(self._grind_event_listeners):
            listener(event_type, clean)

    def _queue_grind_event(self, event_type: str, event_data: dict[str, Any]) -> None:
        """Queue an EventEntity notification to flush right after coordinator listeners update."""
        self._pending_grind_events.append((event_type, dict(event_data)))

    @callback
    def async_update_listeners(self) -> None:
        """Notify all entity listeners first, then flush queued EventEntity events."""
        super().async_update_listeners()
        if self._pending_grind_events:
            queued = list(self._pending_grind_events)
            self._pending_grind_events.clear()
            for event_type, payload in queued:
                self._emit_grind_event(event_type, payload)

    @callback
    def update_option(self, key: str, value: Any) -> None:
        """Persist a runtime option change to entry.options (single source of truth)."""
        if self.config_entry.options.get(key) != value:
            self.hass.config_entries.async_update_entry(
                self.config_entry,
                options={**self.config_entry.options, key: value},
            )

    def _cert_mismatch_issue_id(self) -> str:
        return f"local_wss_certificate_mismatch_{self.config_entry.entry_id}"

    def _cert_expiring_issue_id(self) -> str:
        return f"local_wss_certificate_expiring_{self.config_entry.entry_id}"

    def _gbs_bind_issue_id(self) -> str:
        return f"gbs_port_bind_failed_{self.config_entry.entry_id}"

    def _abort_open_local_wss_reauth_flows(self) -> None:
        """Abort stale Local WSS / TLS reauth flows for this entry once Local WSS recovers."""
        for flow in self.hass.config_entries.flow.async_progress_by_handler(DOMAIN):
            ctx = flow.get("context") or {}
            if (
                ctx.get("source") == SOURCE_REAUTH
                and ctx.get("entry_id") == self.config_entry.entry_id
                and (ctx.get("mk_tls_reauth") is True or ctx.get("mk_local_wss_reauth") is True)
            ):
                self.hass.config_entries.flow.async_abort(flow["flow_id"])

    @callback
    def async_handle_midnight_rollover(self) -> None:
        """Recompute daily grind counters at local midnight so today's counters reset to 0."""
        if not self.data or not (self.cloud_enabled or self.local_wss_enabled):
            return
        self._recompute_today_totals(self.data)
        self.async_update_listeners()

    @property
    def selected_cloud_recipe_id(self) -> int | None:
        """Return currently selected Cloud Recipe ID (defaults to first available)."""
        if self._selected_cloud_recipe_id is not None:
            return self._selected_cloud_recipe_id
        if self.data and self.data.cloud_recipes:
            rid = self.data.cloud_recipes[0].get("cloudRecipeId")
            if isinstance(rid, int):
                return rid
        return None

    def set_selected_cloud_recipe_id(self, recipe_id: int | None) -> None:
        """Select a Cloud Recipe and notify entities."""
        self._selected_cloud_recipe_id = recipe_id
        self.async_update_listeners()

    @property
    def selected_local_recipe_slot(self) -> int | None:
        """Return currently selected local on-grinder recipe slot (1..6)."""
        if self._selected_local_recipe_slot is not None:
            return self._selected_local_recipe_slot
        if self.data and self.data.local_db:
            if self.data.local_db.selected_recipe_index is not None:
                return self.data.local_db.selected_recipe_index
            for rec in self.data.local_db.recipes:
                if rec.get("active") and isinstance(rec.get("slot"), int):
                    return rec["slot"]
            if self.data.local_db.recipes and isinstance(
                self.data.local_db.recipes[0].get("slot"), int
            ):
                return self.data.local_db.recipes[0]["slot"]
        return None

    def set_selected_local_recipe_slot(self, slot: int | None) -> None:
        """Select a local on-grinder recipe slot for inspection and notify entities."""
        self._selected_local_recipe_slot = slot
        self.async_update_listeners()

    async def async_start_background(self) -> None:
        """Start local GbS HTTP server, MARO listeners, and persistent local WSS stream."""
        if self.gbs_enabled:
            started = await self.gbs_server.async_start()
            if started:
                ir.async_delete_issue(self.hass, DOMAIN, self._gbs_bind_issue_id())
            else:
                ir.async_create_issue(
                    self.hass,
                    DOMAIN,
                    self._gbs_bind_issue_id(),
                    is_fixable=False,
                    severity=ir.IssueSeverity.WARNING,
                    translation_key="gbs_port_bind_failed",
                    translation_placeholders={
                        "name": self.config_entry.title,
                        "port": str(self.gbs_port),
                        "error": str(self.gbs_server.last_error or "port unavailable")[:200],
                    },
                )
            self._unsub_maro_listener = self.hass.bus.async_listen(
                EVENT_MARO_NEW_SHOT, self._handle_maro_new_shot
            )
            self._unsub_maro_status_listener = self.hass.bus.async_listen(
                EVENT_MARO_STATUS_CHANGED, self._handle_maro_status_changed
            )
            self._sync_gbs_into_data()

        if (
            self.local_wss_enabled
            and self.local_wss is not None
            and self._local_wss_live_poll_s > 0
            and getattr(self.local_wss, "verify_ssl", False) is True
            and inspect.iscoroutinefunction(
                getattr(self.local_wss, "async_stream_driver_state", None)
            )
        ):
            self._local_wss_stop_event.clear()
            self._local_wss_stream_task = self.config_entry.async_create_background_task(
                self.hass,
                self._async_run_local_wss_stream(),
                name=f"{DOMAIN}_local_wss_stream",
            )

    async def async_stop_background(self) -> None:
        """Cleanly stop local GbS HTTP server, persistent WSS stream, and subscriptions."""
        self._stop_maro_fast_poll()
        self._local_wss_stop_event.set()
        if self._unsub_maro_listener is not None:
            self._unsub_maro_listener()
            self._unsub_maro_listener = None
        if self._unsub_maro_status_listener is not None:
            self._unsub_maro_status_listener()
            self._unsub_maro_status_listener = None
        # Stop GbS server first so no incoming GbS HTTP callbacks spawn new tasks during teardown
        await self.gbs_server.async_stop()
        for task_attr in ("_local_wss_stream_task", "_local_db_refresh_task"):
            task = getattr(self, task_attr, None)
            if task is not None and not task.done():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
            setattr(self, task_attr, None)

    async def async_force_refresh(self, *, include_slow: bool = True) -> None:
        """Force an immediate non-debounced refresh across all tiers."""
        self._last_medium_update = 0.0
        self._last_local_db_sync_mono = 0.0
        if include_slow:
            self._last_slow_update = 0.0
            self._last_local_wifi_sync_mono = 0.0
            self._last_local_wifi_scan_mono = 0.0
            self._last_local_version_sync_mono = 0.0
        await self.async_refresh()

    # ── Persistent Local WSS Live Stream & Local SQLite Refresh ──────────────

    async def _async_run_local_wss_stream(self) -> None:
        """Keep a persistent LAN WSS session open for near-real-time scale/state/grind push."""
        assert self.local_wss is not None
        self._stream_backoff_s = 5.0
        try:
            # Brief yield so initial setup completes cleanly before opening the live stream
            await asyncio.sleep(0.5)
            while not self._local_wss_stop_event.is_set():
                try:
                    await self.local_wss.async_stream_driver_state(
                        self._handle_local_wss_stream_update,
                        idle_interval_s=float(self._local_wss_live_poll_s),
                        active_interval_s=LOCAL_WSS_ACTIVE_POLL_S,
                        stop_event=self._local_wss_stop_event,
                    )
                    self._stream_backoff_s = 5.0
                except asyncio.CancelledError:
                    raise
                except LocalWssCertificateError as err:
                    if self.data is not None:
                        self.data.local_wss.connected = False
                        self.data.local_wss.stream_active = False
                        self.data.local_wss.last_error = str(err)
                        self.async_update_listeners()
                    self._handle_local_wss_certificate_error()
                    return
                except LocalWssAuthError as err:
                    if self.data is not None:
                        self.data.local_wss.connected = False
                        self.data.local_wss.stream_active = False
                        self.data.local_wss.last_error = str(err)
                        self.async_update_listeners()
                    if not self._local_wss_auth_reauth_started:
                        self._local_wss_auth_reauth_started = True
                        self.config_entry.async_start_reauth(
                            self.hass, context={"mk_local_wss_reauth": True}
                        )
                    return
                except LocalWssError as err:
                    self._local_wss_consecutive_failures += 1
                    if self.data is not None:
                        self.data.local_wss.stream_active = False
                        if self._local_wss_consecutive_failures > LOCAL_WSS_TOLERATED_FAILURES:
                            self.data.local_wss.connected = False
                            self.data.local_wss.last_error = str(err)
                            self.async_update_listeners()
                    _LOGGER.debug(
                        "Local WSS stream reconnecting in %.0fs (%s): %s",
                        self._stream_backoff_s,
                        self.local_wss.host,
                        err,
                    )
                    try:
                        await asyncio.wait_for(
                            self._local_wss_stop_event.wait(), timeout=self._stream_backoff_s
                        )
                    except TimeoutError:
                        pass
                    self._stream_backoff_s = min(60.0, self._stream_backoff_s * 1.6)
                except Exception as err:  # noqa: BLE001
                    # Never let an unexpected callback/entity error permanently kill the stream
                    _LOGGER.warning(
                        "Unexpected error in local WSS stream (%s); reconnecting in %.0fs: %s",
                        self.local_wss.host,
                        self._stream_backoff_s,
                        err,
                    )
                    if self.data is not None:
                        self.data.local_wss.stream_active = False
                    try:
                        await asyncio.wait_for(
                            self._local_wss_stop_event.wait(), timeout=self._stream_backoff_s
                        )
                    except TimeoutError:
                        pass
                    self._stream_backoff_s = min(60.0, self._stream_backoff_s * 1.6)
        except asyncio.CancelledError:
            return
        finally:
            if self.data is not None:
                self.data.local_wss.stream_active = False

    def _handle_local_wss_stream_update(self, snap: LocalWssSnapshot) -> None:
        """Apply a live persistent-WSS snapshot and trigger immediate local DB sync on grind end."""
        if self.data is None:
            return

        self._local_wss_consecutive_failures = 0
        self._stream_backoff_s = 5.0
        was_reauth = (
            self._local_wss_auth_reauth_started
            or self._local_wss_cert_reauth_started
            or not self._local_wss_tls_verified_once
        )
        self._local_wss_auth_reauth_started = False
        if was_reauth:
            self._local_wss_tls_verified_once = True
            self._local_wss_cert_reauth_started = False
            ir.async_delete_issue(self.hass, DOMAIN, self._cert_mismatch_issue_id())
            self._abort_open_local_wss_reauth_flows()

        # Preserve already-fetched Wi-Fi metadata, version info, and SQLite DB snapshot
        snap.wifi_info = dict(self.data.local_wss.wifi_info)
        snap.version_info = dict(self.data.local_wss.version_info)
        snap.fw_update_state = dict(self.data.local_wss.fw_update_state)
        snap.wifi_rssi_dbm = self.data.local_wss.wifi_rssi_dbm
        snap.wifi_channel = self.data.local_wss.wifi_channel
        snap.local_db = self.data.local_db
        if not snap.driver_config and self.data.local_wss.driver_config:
            snap.driver_config = dict(self.data.local_wss.driver_config)
        self.data.local_wss = snap
        self._local_wss_stream_seq += 1
        self._apply_local_wss_metadata(self.data, snap)

        dd = (
            snap.driver_state.get("data")
            if isinstance(snap.driver_state.get("data"), dict)
            else {}
        )
        curr_state = str(dd.get("grindState") or "Idle")
        raw_res_w = dd.get("grindResultWeightGr")
        curr_res_w = (
            round(float(raw_res_w), 3)
            if isinstance(raw_res_w, (int, float)) and not isinstance(raw_res_w, bool)
            else None
        )

        # Trigger local DB sync ONLY when returning to Idle or when a new final result weight appears while Idle
        # (never mid-grind on motorRunTimeMs ticks)
        grind_finished = (
            self._last_stream_grind_state is not None
            and self._last_stream_grind_state.lower() != "idle"
            and curr_state.lower() == "idle"
        )
        idle_result_changed = (
            curr_state.lower() == "idle"
            and self._last_stream_result_weight is not None
            and curr_res_w is not None
            and curr_res_w != self._last_stream_result_weight
        )
        self._last_stream_grind_state = curr_state
        if curr_res_w is not None:
            self._last_stream_result_weight = curr_res_w

        if grind_finished or idle_result_changed:
            self._schedule_local_db_refresh()

        scale_raw = dd.get("grindCurrentWeightGr")
        scale_r = (
            round(float(scale_raw), 1)
            if isinstance(scale_raw, (int, float)) and not isinstance(scale_raw, bool)
            else None
        )
        ntc_raw = dd.get("ntc1TempDegC")
        ntc_r = (
            round(float(ntc_raw), 1)
            if isinstance(ntc_raw, (int, float)) and not isinstance(ntc_raw, bool)
            else None
        )
        push_sig = (
            snap.connected,
            snap.stream_active,
            snap.live_dd_um,
            curr_state,
            scale_r,
            ntc_r,
            dd.get("agsaStatus"),
            dd.get("fan1TachoRpm"),
            dd.get("fan2TachoRpm"),
            dd.get("grindStartWeightGr"),
            dd.get("grindResultWeightGr"),
            dd.get("motorRunTimeMs"),
            tuple(self.data.hardware_faults),
        )
        if push_sig != self._last_stream_push_sig:
            self._last_stream_push_sig = push_sig
            self._fuse_unified_telemetry(self.data)
            self.async_update_listeners()

    @callback
    def _schedule_local_db_refresh(self) -> None:
        """Trigger a serialized local SQLite DB download right after a grind completes (with trailing re-arm)."""
        if (
            self._local_db_refresh_task is not None
            and not self._local_db_refresh_task.done()
        ):
            self._local_db_refresh_pending = True
            return
        self._local_db_refresh_pending = False
        self._local_db_refresh_task = self.config_entry.async_create_background_task(
            self.hass,
            self._async_immediate_local_db_refresh(),
            name=f"{DOMAIN}_local_db_refresh",
        )

    async def _async_immediate_local_db_refresh(self) -> None:
        """Wait briefly for the grinder to commit SQLite, then download & push updates."""
        try:
            while True:
                self._local_db_refresh_pending = False
                prev_id = self._last_seen_local_grind_id
                await asyncio.sleep(0.8)
                if self.data is None:
                    return
                await self._async_refresh_local_db(self.data, force=True)
                # If grinder hadn't committed the new grind_id yet, retry once after 1.2 s
                if (
                    prev_id is not None
                    and self._last_seen_local_grind_id == prev_id
                    and not self._local_wss_stop_event.is_set()
                ):
                    await asyncio.sleep(1.2)
                    if self.data is None:
                        return
                    await self._async_refresh_local_db(self.data, force=True)
                if self.data is not None:
                    self._fuse_unified_telemetry(self.data)
                    self.async_update_listeners()
                if not self._local_db_refresh_pending:
                    break
        except asyncio.CancelledError:
            return
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug("Post-grind local SQLite refresh skipped: %s", err)
        finally:
            if self._local_db_refresh_task is asyncio.current_task():
                self._local_db_refresh_task = None

    # ── Local GbS Callbacks & MARO Model 1 Closed-Loop Integration ───────────

    @callback
    def _handle_gbs_poll(self) -> None:
        """Throttle HA entity pushes on 2 s grinder polls while reacting immediately on state change."""
        now = time.monotonic()
        was_connected = bool(self.data and self.data.gbs.get("connected"))
        prev_phase = self.data.gbs.get("phase") if self.data else None
        curr_phase = self.gbs_machine.phase(now)
        previous_sync = self.data.gbs.get("maro_sync_status") if self.data else None
        current_sync = self.get_maro_sync_status()
        # A periodic E64 refresh may already have published the recovery in data.gbs.
        if self._maro_waiting_for_cloud and curr_phase == "running" and current_sync in _MARO_READY:
            self._start_maro_fast_poll()
        if (
            not was_connected
            or prev_phase != curr_phase
            or previous_sync != current_sync
            or (now - self._last_poll_notify_mono) >= 15.0
        ):
            self._last_poll_notify_mono = now
            self._sync_gbs_into_data()

    @callback
    def _handle_gbs_grind(self, result: GbsGrindResult) -> None:
        """Handle incoming POST /api/v2/brewratio from E64 WS."""
        payload = {
            "entry_id": self.config_entry.entry_id,
            "target_weight_g": result.target_weight_g,
            "filter_id": result.filter_id,
            "grinder_ip": self.gbs_machine.grinder_ip,
        }
        self._queue_grind_event("gbs_grind", payload)
        self._sync_gbs_into_data()
        self.hass.bus.async_fire(EVENT_GBS_GRIND, payload)
        if self.local_wss_enabled and self.local_wss is not None:
            self._schedule_local_db_refresh()

    @callback
    def _handle_gbs_brew_start(self, script_id: int | None) -> None:
        """Handle incoming POST /api/v2/scripts/execute (knob press on grinder)."""
        payload = {
            "entry_id": self.config_entry.entry_id,
            "script_id": script_id,
            "target_weight_g": (
                self.gbs_machine.last_grind_result.target_weight_g
                if self.gbs_machine.last_grind_result
                else None
            ),
            "grinder_ip": self.gbs_machine.grinder_ip,
        }
        self._queue_grind_event("gbs_brew_started", payload)
        self._sync_gbs_into_data()
        self._start_maro_fast_poll()
        self.hass.bus.async_fire(EVENT_GBS_BREW_START, payload)

    @callback
    def _stop_maro_fast_poll(self) -> None:
        """Cancel any running MARO Model 1 fast-poll task (never self-cancelling mid-refresh)."""
        self._maro_waiting_for_cloud = False
        task = self._maro_fast_poll_task
        if task is not None and not task.done():
            try:
                current = asyncio.current_task()
            except RuntimeError:
                current = None
            if task is not current:
                task.cancel()
        self._maro_fast_poll_task = None

    def _maro_coordinators(self) -> dict[str, Any]:
        """Look up MARO entries afresh so a reload cannot leave a stale reference."""
        return (self.hass.data.get("maro_model_1") or {}).get("coordinators", {})

    @callback
    def set_maro_auto_sync(self, enabled: bool) -> None:
        """Apply a switch change immediately to polling and the published snapshot."""
        if enabled == self.maro_auto_sync:
            return
        self.maro_auto_sync = enabled
        self.update_option(CONF_MARO_AUTO_SYNC, enabled)
        if not enabled:
            self._stop_maro_fast_poll()
        elif self.gbs_machine.phase() == "running":
            self._start_maro_fast_poll()
        self._sync_gbs_into_data()

    def get_maro_sync_status(self) -> str:
        """Prefer a working source of shot weight across all loaded MARO entries."""
        if not self.gbs_enabled or not self.maro_auto_sync:
            return "disabled"
        maro_entries = self.hass.config_entries.async_entries("maro_model_1")
        all_coords = self._maro_coordinators()
        if maro_entries and not any(
            entry.state == ConfigEntryState.LOADED for entry in maro_entries
        ):
            return "maro_not_loaded"
        statuses = {_maro_coordinator_status(coord) for coord in all_coords.values()}
        for status in _MARO_STATUS_PRIORITY:
            if status in statuses:
                return status
        return "maro_not_loaded" if maro_entries else "maro_not_installed"

    def _build_gbs_snapshot(self) -> dict[str, Any]:
        """Return live GbS snapshot enriched with MARO Auto-Sync readiness status."""
        snap = self.gbs_machine.snapshot()
        snap["maro_sync_status"] = self.get_maro_sync_status()
        return snap

    @callback
    def _start_maro_fast_poll(self, *, initial_delay_s: float | None = None) -> None:
        """Start bounded shot checks when MARO Home can supply the yield."""
        self._stop_maro_fast_poll()
        sync_status = self.get_maro_sync_status()
        if sync_status == "maro_not_loaded":
            _LOGGER.warning(
                "E64 WS GbS shot started, but MARO Model 1 integration is not loaded "
                "(check MARO authentication in Home Assistant). Auto-Sync cannot receive shots"
            )
        elif sync_status == "maro_local_only":
            _LOGGER.warning(
                "E64 WS GbS shot started, but MARO Model 1 is running in Local-Only mode "
                "(the local APIs on firmware 2.2 and 2.2.1 do not report shot weight). "
                "Enable Hybrid mode (Local + MARO Home Cloud) in MARO Model 1 -> Reconfigure "
                "for automatic MARO -> E64 WS sync, or bridge a local Bluetooth scale via the "
                "generic_scale_or_machine_gbs_sync blueprint"
            )
        elif sync_status == "maro_cloud_paused":
            _LOGGER.info(
                "MARO Cloud is paused. Enable cloud in the MARO machine cockpit to resume Auto-Sync"
            )
        elif sync_status == "maro_cloud_unavailable":
            _LOGGER.warning(
                "MARO Cloud is unavailable. Check the MARO Home connection and account in Home Assistant"
            )

        if sync_status not in _MARO_READY:
            self._maro_waiting_for_cloud = sync_status in {
                "maro_cloud_paused",
                "maro_cloud_unavailable",
                "maro_not_loaded",
            }
            return

        delay = (
            self._maro_fast_poll_initial_delay_s
            if initial_delay_s is None
            else max(0.0, float(initial_delay_s))
        )
        task = self.config_entry.async_create_background_task(
            self.hass,
            self._async_fast_poll_maro(initial_delay_s=delay),
            name=f"{DOMAIN}_maro_fast_poll",
        )
        self._maro_fast_poll_task = None if task.done() else task

    @callback
    def _handle_maro_status_changed(self, event: Event) -> None:
        """React to MARO Model 1 Firmware 2.2+ local status transitions during an active GbS brew."""
        if not self.gbs_enabled or not self.maro_auto_sync:
            return
        if self.gbs_machine.phase() != "running":
            return
        data = event.data or {}
        old_status = data.get("old_status")
        new_status = data.get("new_status")
        if not isinstance(old_status, str) or not isinstance(new_status, str):
            return
        # Match MARO's completion rule for both REST polling and the 2.2.1 event stream.
        if old_status.strip().lower() != "brewing" or new_status.strip().lower() in {
            "",
            "brewing",
            "unknown",
            "offline",
            "panic",
        }:
            return
        # A paused or local-only entry must not accelerate checks on a different account.
        if isinstance(entry_id := data.get("entry_id"), str):
            source = self._maro_coordinators().get(entry_id)
            if source is None or _maro_coordinator_status(source) not in _MARO_READY:
                return
        self._start_maro_fast_poll(
            initial_delay_s=min(12.0, self._maro_fast_poll_initial_delay_s)
        )

    async def _async_fast_poll_maro(self, *, initial_delay_s: float | None = None) -> None:
        """Gently check MARO Model 1 for a completed shot during an active GbS brew."""
        try:
            delay = (
                self._maro_fast_poll_initial_delay_s
                if initial_delay_s is None
                else initial_delay_s
            )
            if delay > 0:
                await asyncio.sleep(delay)

            attempts = 0
            while (
                attempts < self._maro_fast_poll_max_attempts
                and self.gbs_machine.phase() == "running"
                and self.maro_auto_sync
            ):
                attempts += 1
                if self.get_maro_sync_status() not in _MARO_READY:
                    self._maro_waiting_for_cloud = True
                    break
                for entry_id in tuple(self._maro_coordinators()):
                    if self.gbs_machine.phase() != "running":
                        break
                    # A previous request may have yielded while another entry paused or unloaded.
                    coord = self._maro_coordinators().get(entry_id)
                    if coord is None or _maro_coordinator_status(coord) not in _MARO_READY:
                        continue
                    try:
                        if hasattr(coord, "async_check_for_new_shot"):
                            await coord.async_check_for_new_shot()
                        elif hasattr(coord, "async_refresh"):
                            await coord.async_refresh()
                    except Exception as err:  # noqa: BLE001
                        _LOGGER.debug("Checking MARO Model 1 during GbS brew failed: %s", err)

                if (
                    attempts >= self._maro_fast_poll_max_attempts
                    or self.gbs_machine.phase() != "running"
                ):
                    break
                await asyncio.sleep(self._maro_fast_poll_interval_s)
        except asyncio.CancelledError:
            return
        finally:
            if self._maro_fast_poll_task is asyncio.current_task():
                self._maro_fast_poll_task = None

    @callback
    def _handle_maro_new_shot(self, event: Event) -> None:
        """Automatically feed MARO Model 1 shot duration & yield to the E64 WS GbS server."""
        payload = dict(event.data or {})
        duration_s = payload.get("duration_s")
        yield_g = payload.get("yield_g")
        if not (
            isinstance(duration_s, (int, float))
            and not isinstance(duration_s, bool)
            and 0 < duration_s <= 600
            and isinstance(yield_g, (int, float))
            and not isinstance(yield_g, bool)
            and 0 <= yield_g <= 500
        ):
            _LOGGER.debug("Ignoring MARO shot with missing or invalid duration or yield")
            return

        self._last_maro_shot = payload
        if not self.gbs_enabled or not self.maro_auto_sync:
            self._sync_gbs_into_data()
            return

        if self.gbs_machine.phase() != "running":
            _LOGGER.debug(
                "Received maro_model_1_new_shot (%.1fs, %.1fg) while GbS phase is '%s' "
                "(no active GbS timer), storing as latest MARO shot",
                duration_s,
                yield_g,
                self.gbs_machine.phase(),
            )
            self._sync_gbs_into_data()
            return

        self.report_gbs_shot(
            duration_s=float(duration_s),
            weight_g=float(yield_g),
            aborted=False,
            source="maro_model_1",
        )

    def report_gbs_shot(
        self,
        *,
        duration_s: float,
        weight_g: float,
        aborted: bool = False,
        source: str = "manual",
    ) -> GbsShotRecord:
        """Report a shot result into the local GbS state machine and notify HA."""
        record = self.gbs_machine.report_shot(
            duration_s=duration_s,
            weight_g=weight_g,
            aborted=aborted,
            source=source,
        )
        self._stop_maro_fast_poll()
        payload = {
            "entry_id": self.config_entry.entry_id,
            "duration_s": round(record.duration_ms / 1000.0, 1),
            "weight_g": record.weight_g,
            "aborted": record.aborted,
            "in_grinder_range": record.in_grinder_range,
            "source": record.source,
            "target_weight_g": record.target_weight_g,
        }
        self._queue_grind_event("gbs_shot_reported", payload)
        self._sync_gbs_into_data()
        self.hass.bus.async_fire(EVENT_GBS_SHOT_REPORTED, payload)
        return record

    def abort_gbs_shot(self, *, source: str = "user_abort") -> GbsShotRecord:
        """Abort the active GbS shot so the grinder skips burr adjustment."""
        record = self.gbs_machine.abort_shot(source=source)
        self._stop_maro_fast_poll()
        self._sync_gbs_into_data()
        return record

    def arm_gbs_shot(self) -> None:
        """Start the local timer without simulating a request from the grinder."""
        self.gbs_machine.on_start_request(script_id=None, source="home_assistant")
        self._sync_gbs_into_data()
        self._start_maro_fast_poll()

    def _sync_gbs_into_data(self) -> None:
        """Push the live GbS state snapshot into coordinator.data and update listeners."""
        if self.data is None:
            return
        self.data.gbs_enabled = self.gbs_enabled
        self.data.gbs_server_running = self.gbs_server.running
        self.data.gbs_server_error = self.gbs_server.last_error
        self.data.gbs_port = self.gbs_port
        self.data.gbs = self._build_gbs_snapshot()
        self.data.last_maro_shot = self._last_maro_shot
        self.async_update_listeners()

    # ── Periodic Coordinator Poll ────────────────────────────────────────────

    async def _async_update_data(self) -> E64WsCoordinatorData:
        """Fetch latest state from Sync Cloud, Local HTTPS/WSS, and Local GbS state machine."""
        prev = self.data or E64WsCoordinatorData(
            device_name=str(self.config_entry.data.get(CONF_DEVICE_NAME) or "Mahlkönig E64 WS"),
            device_id=self.config_entry.data.get(CONF_DEVICE_ID),
            serial=self.config_entry.data.get(CONF_DEVICE_SERIAL),
        )
        now = time.monotonic()

        data = E64WsCoordinatorData(
            device_name=prev.device_name,
            device_id=prev.device_id,
            model=prev.model,
            serial=prev.serial,
            board_serial=prev.board_serial,
            board_revision=prev.board_revision,
            rootfs_version=prev.rootfs_version,
            rootfs_type=prev.rootfs_type,
            mac_address=prev.mac_address,
            hostname=prev.hostname,
            hmi_sw_version=prev.hmi_sw_version,
            esp_sw_version=prev.esp_sw_version,
            bundle_version=prev.bundle_version,
            cloud_enabled=self.cloud_enabled,
            cloud_connected=prev.cloud_connected,
            device=prev.device,
            device_status=dict(prev.device_status),
            device_settings=dict(prev.device_settings),
            latest_grind=prev.latest_grind,
            cloud_latest_grind=prev.cloud_latest_grind,
            recent_grinds=list(prev.recent_grinds),
            shot_history=list(prev.shot_history),
            grinds_today=prev.grinds_today,
            coffee_ground_today_g=prev.coffee_ground_today_g,
            quick_stats=dict(prev.quick_stats),
            error_events=list(prev.error_events),
            active_error_count=prev.active_error_count,
            last_error_text=prev.last_error_text,
            unread_notifications=prev.unread_notifications,
            notifications=list(prev.notifications),
            cloud_recipes=list(prev.cloud_recipes),
            recipe_slots=list(prev.recipe_slots),
            recipe_threshold=prev.recipe_threshold,
            latest_firmware_version=prev.latest_firmware_version,
            latest_firmware_notes=prev.latest_firmware_notes,
            latest_firmware_url=prev.latest_firmware_url,
            gbs_enabled=self.gbs_enabled,
            gbs_server_running=self.gbs_server.running,
            gbs_server_error=self.gbs_server.last_error,
            gbs_port=self.gbs_port,
            gbs=self._build_gbs_snapshot(),
            last_maro_shot=self._last_maro_shot,
            local_wss_enabled=self.local_wss_enabled,
            local_wss=prev.local_wss,
            local_db=prev.local_db,
            local_db_last_sync=prev.local_db_last_sync,
            hardware_faults=list(prev.hardware_faults),
        )

        start_stream_seq = self._local_wss_stream_seq

        # ── Path 1: Mahlkönig Sync Cloud ─────────────────────────────────────
        if self.cloud_enabled and self.sync_api is not None:
            await self._async_poll_cloud(data, now)

        # ── Path 3: Local On-Grinder HTTPS / REST / WSS ──────────────────────
        if self.local_wss_enabled and self.local_wss is not None:
            await self._async_poll_local_wss(data, now)

        # Re-adopt fresher live WSS stream snapshot if one arrived while this poll awaited I/O,
        # while unconditionally preserving any slow-tier metadata refreshed during this poll.
        if self.data is not None and self._local_wss_stream_seq > start_stream_seq:
            live_snap = self.data.local_wss
            if data.local_wss.version_info:
                live_snap.version_info = dict(data.local_wss.version_info)
            if data.local_wss.wifi_info:
                live_snap.wifi_info = dict(data.local_wss.wifi_info)
            if data.local_wss.fw_update_state:
                live_snap.fw_update_state = dict(data.local_wss.fw_update_state)
            if data.local_wss.wifi_rssi_dbm is not None or (
                self._last_local_wifi_scan_mono >= now
            ):
                live_snap.wifi_rssi_dbm = data.local_wss.wifi_rssi_dbm
                live_snap.wifi_channel = data.local_wss.wifi_channel
            data.local_wss = live_snap
            self._apply_local_wss_metadata(data, live_snap)

        # Always adopt the single authoritative locked local_db reference (whether updated by
        # THIS poll, a concurrent post-grind DB refresh, or the local DB summary service).
        if self._latest_local_db is not None:
            data.local_db = self._latest_local_db
            data.local_wss.local_db = self._latest_local_db
            data.local_db_last_sync = self._latest_local_db_sync

        # ── Unified Data Fusion across Cloud, Local DB, and Live WSS ─────────
        self._fuse_unified_telemetry(data)

        # Refresh GbS snapshot right before returning so knob presses during I/O are never lost
        data.gbs_server_running = self.gbs_server.running
        data.gbs_server_error = self.gbs_server.last_error
        data.gbs = self._build_gbs_snapshot()
        data.last_maro_shot = self._last_maro_shot

        self._initialized = True
        return data

    def _merge_grind_buffer(self, grinds: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Maintain a deduplicated newest-first rolling buffer (useful on Home accounts)."""
        seen: set[str] = set()
        merged: list[dict[str, Any]] = []
        for item in [*grinds, *self._grind_history_buffer]:
            if not isinstance(item, dict):
                continue
            uid = str(item.get("eventUuid") or "")
            if uid and uid in seen:
                continue
            if uid:
                seen.add(uid)
            merged.append(item)
            if len(merged) >= RECENT_GRINDS_LIMIT:
                break
        self._grind_history_buffer = merged
        return merged

    async def _async_poll_cloud(self, data: E64WsCoordinatorData, now: float) -> None:
        """Poll Sync Cloud across fast, medium, and slow tiers (Home & Commercial accounts)."""
        assert self.sync_api is not None
        try:
            devices = await self.sync_api.async_get_devices()
        except MahlkoenigAuthError as err:
            raise ConfigEntryAuthFailed(f"Mahlkönig Sync authentication failed: {err}") from err
        except MahlkoenigApiError as err:
            data.cloud_connected = False
            if not self.gbs_enabled and not self.local_wss_enabled:
                raise UpdateFailed(f"Mahlkönig Sync Cloud error: {err}") from err
            if not self._cloud_unavailable_logged:
                self._cloud_unavailable_logged = True
                _LOGGER.warning("Mahlkönig Sync Cloud temporarily unavailable: %s", err)
            else:
                _LOGGER.debug("Mahlkönig Sync Cloud still unavailable: %s", err)
            return

        if self._cloud_unavailable_logged:
            self._cloud_unavailable_logged = False
            _LOGGER.info("Mahlkönig Sync Cloud connection restored")
        data.cloud_connected = True
        selected_device = self._pick_device(devices)
        data.device = selected_device
        if selected_device:
            data.device_id = str(selected_device.get("deviceId") or data.device_id or "") or None
            if data.device_id and not self.sync_api.device_id:
                self.sync_api.device_id = data.device_id
            data.model = str(selected_device.get("type") or data.model or DEFAULT_MODEL)
            data.serial = str(selected_device.get("serial") or data.serial or "") or None
            if selected_device.get("name"):
                data.device_name = str(selected_device["name"])

        grinds: list[dict[str, Any]] = []
        try:
            grinds = await self.sync_api.async_get_grind_events(limit=RECENT_GRINDS_LIMIT)
        except MahlkoenigAuthError as err:
            raise ConfigEntryAuthFailed(f"Mahlkönig Sync authentication failed: {err}") from err
        except MahlkoenigApiError as err:
            _LOGGER.debug(
                "Bulk grind-event query unavailable (%s); using device-service latest", err
            )

        if not grinds and data.device_id:
            try:
                latest_ev = await self.sync_api.async_get_latest_grind_event(data.device_id)
                if latest_ev:
                    grinds = [latest_ev]
            except MahlkoenigApiError as err:
                _LOGGER.debug("device-service latest grind skipped: %s", err)

        grinds = self._merge_grind_buffer(grinds)

        shot_history: list[dict[str, Any]] = []
        device_brews: list[dict[str, Any]] = []
        if self.sync_api.store_id is not None:
            try:
                shot_history = await self.sync_api.async_get_shot_history(
                    limit=RECENT_GRINDS_LIMIT
                )
            except MahlkoenigApiError as err:
                _LOGGER.debug("Sync shot-history poll skipped: %s", err)
        if not shot_history and data.device_id:
            try:
                device_brews = await self.sync_api.async_find_device_brew_events(
                    data.device_id, limit=RECENT_GRINDS_LIMIT
                )
            except MahlkoenigApiError as err:
                _LOGGER.debug("device-service brew-event/find skipped: %s", err)

        latest_status_entity: dict[str, Any] | None = None
        if not nested_get(selected_device, "status.status"):
            try:
                latest_status_entity = await self.sync_api.async_get_latest_device_status(
                    data.device_id
                )
            except MahlkoenigApiError as err:
                _LOGGER.debug("Device status fallback skipped: %s", err)

        status = extract_device_status(selected_device, latest_status_entity)
        data.device_status = status
        if status.get("hmiSwVersion"):
            data.hmi_sw_version = str(status["hmiSwVersion"])
        if status.get("espSwVersion"):
            data.esp_sw_version = str(status["espSwVersion"])
        if status.get("bundleVersion"):
            data.bundle_version = str(status["bundleVersion"])

        data.recent_grinds = grinds
        data.shot_history = shot_history

        brew_by_grind_uuid: dict[str, dict[str, Any]] = {}
        ts_by_uuid: dict[str, datetime] = {}
        for gitem in grinds:
            uid = str(gitem.get("eventUuid") or "")
            ts = parse_timestamp(gitem.get("cloudDate") or gitem.get("deviceDate"))
            if uid and ts is not None:
                ts_by_uuid[uid] = ts
        for sh in shot_history:
            g = sh.get("grind") if isinstance(sh.get("grind"), dict) else None
            b = sh.get("brew") if isinstance(sh.get("brew"), dict) else None
            if g and g.get("eventUuid"):
                uid = str(g["eventUuid"])
                ts = parse_timestamp(g.get("cloudDate") or g.get("deviceDate"))
                if ts is not None and uid not in ts_by_uuid:
                    ts_by_uuid[uid] = ts
                if b:
                    brew_by_grind_uuid[uid] = b
        for b in device_brews:
            guuid = nested_get(b, "payload.grindEventUuid")
            if guuid and str(guuid) not in brew_by_grind_uuid:
                brew_by_grind_uuid[str(guuid)] = b
        self._cloud_brew_by_uuid = brew_by_grind_uuid
        self._cloud_ts_by_uuid = ts_by_uuid

        latest_grind_raw = grinds[0] if grinds else None
        latest_brew_raw: dict[str, Any] | None = None
        if latest_grind_raw and latest_grind_raw.get("eventUuid"):
            latest_brew_raw = brew_by_grind_uuid.get(str(latest_grind_raw["eventUuid"]))
        if latest_grind_raw is None and shot_history:
            latest_grind_raw = shot_history[0].get("grind")
            latest_brew_raw = shot_history[0].get("brew")
        elif (
            latest_brew_raw is None
            and shot_history
            and isinstance(shot_history[0].get("brew"), dict)
        ):
            sh0_grind = shot_history[0].get("grind")
            if not sh0_grind or sh0_grind.get("eventUuid") == (latest_grind_raw or {}).get(
                "eventUuid"
            ):
                latest_brew_raw = shot_history[0].get("brew")

        data.cloud_latest_grind = summarize_grind_record(latest_grind_raw, latest_brew_raw)

        # Medium tier: errors, store quick-stats, notifications
        if not self._initialized or (now - self._last_medium_update) >= self._stats_interval_s:
            await self._async_poll_cloud_medium(data)
            self._last_medium_update = now

        # Slow tier: cloud recipes, device recipe slots, thresholds, settings, firmware
        if not self._initialized or (now - self._last_slow_update) >= SLOW_TIER_INTERVAL:
            await self._async_poll_cloud_slow(data)
            self._last_slow_update = now

    async def _async_poll_cloud_medium(self, data: E64WsCoordinatorData) -> None:
        assert self.sync_api is not None
        try:
            errors = await self.sync_api.async_get_error_events(limit=20)
            data.error_events = errors
        except MahlkoenigApiError as err:
            _LOGGER.debug("Sync error-events poll skipped: %s", err)

        try:
            quick = await self.sync_api.async_get_quick_stats()
            if quick:
                data.quick_stats = quick
        except MahlkoenigApiError as err:
            _LOGGER.debug("Sync quick-stats poll skipped: %s", err)

        try:
            data.unread_notifications = await self.sync_api.async_get_unread_notification_count()
            data.notifications = await self.sync_api.async_get_notifications(
                unread_only=True, limit=15
            )
        except MahlkoenigApiError as err:
            _LOGGER.debug("Sync notifications poll skipped: %s", err)

    async def _async_poll_cloud_slow(self, data: E64WsCoordinatorData) -> None:
        assert self.sync_api is not None
        try:
            data.cloud_recipes = await self.sync_api.async_get_cloud_recipes()
        except MahlkoenigApiError as err:
            _LOGGER.debug("Sync cloud-recipes poll skipped: %s", err)

        if data.device_id:
            try:
                data.recipe_slots = await self.sync_api.async_get_device_recipe_slots(
                    data.device_id
                )
            except MahlkoenigApiError as err:
                _LOGGER.debug("Sync recipe-slots poll skipped: %s", err)

        try:
            data.recipe_threshold = await self.sync_api.async_get_recipe_threshold()
        except MahlkoenigApiError as err:
            _LOGGER.debug("Sync recipe-threshold poll skipped: %s", err)

        try:
            settings_entity = await self.sync_api.async_get_device_settings(data.device_id)
            cfg = nested_get(settings_entity, "payload.configuration")
            if isinstance(cfg, dict):
                # Strip any sensitive keys defensively
                data.device_settings = {
                    k: v
                    for k, v in cfg.items()
                    if not any(
                        frag in k.lower()
                        for frag in ("pass", "pwd", "secret", "token", "ssid", "login")
                    )
                }
        except MahlkoenigApiError as err:
            _LOGGER.debug("Sync device-settings poll skipped: %s", err)

        try:
            releases = await self.sync_api.async_get_firmware_releases(device_type=data.model)
            if releases:
                latest = releases[0]
                data.latest_firmware_version = (
                    latest.get("versionText") or str(latest.get("version") or "")
                ) or None
                data.latest_firmware_notes = str(latest.get("notes") or "")
                data.latest_firmware_url = latest.get("downloadUrl")
        except MahlkoenigForbiddenError:
            if data.device_id:
                try:
                    fw = await self.sync_api.async_check_firmware_update(
                        data.device_id, device_type=data.model
                    )
                    if fw:
                        data.latest_firmware_version = (
                            fw.get("versionText") or str(fw.get("version") or "")
                        ) or None
                        data.latest_firmware_notes = str(fw.get("notes") or "")
                        data.latest_firmware_url = fw.get("downloadUrl")
                except MahlkoenigApiError as err:
                    _LOGGER.debug("device-service firmware check skipped: %s", err)
        except MahlkoenigApiError as err:
            _LOGGER.debug("Sync firmware poll skipped: %s", err)

    async def _async_poll_local_wss(self, data: E64WsCoordinatorData, now: float) -> None:
        """Poll local on-grinder WSS snapshot (when stream isn't active) + local SQLite DB & Wi-Fi."""
        assert self.local_wss is not None

        # If persistent WSS stream is already actively feeding fresh live driver_state,
        # avoid opening a duplicate WSS socket; otherwise fetch a fresh WSS snapshot.
        stream_running = (
            self._local_wss_stream_task is not None
            and not self._local_wss_stream_task.done()
            and data.local_wss.stream_active
            and data.local_wss.connected
        )
        if not stream_running:
            include_config = not bool(data.local_wss.driver_config)
            try:
                snap = await self.local_wss.async_fetch_snapshot(include_config=include_config)
                self._local_wss_consecutive_failures = 0
                was_reauth = (
                    self._local_wss_auth_reauth_started
                    or self._local_wss_cert_reauth_started
                    or not self._local_wss_tls_verified_once
                )
                self._local_wss_auth_reauth_started = False
                if was_reauth:
                    self._local_wss_tls_verified_once = True
                    self._local_wss_cert_reauth_started = False
                    ir.async_delete_issue(self.hass, DOMAIN, self._cert_mismatch_issue_id())
                    self._abort_open_local_wss_reauth_flows()

                if not snap.driver_config and data.local_wss.driver_config:
                    snap.driver_config = dict(data.local_wss.driver_config)
                snap.wifi_info = dict(data.local_wss.wifi_info)
                snap.version_info = dict(data.local_wss.version_info)
                snap.fw_update_state = dict(data.local_wss.fw_update_state)
                snap.wifi_rssi_dbm = data.local_wss.wifi_rssi_dbm
                snap.wifi_channel = data.local_wss.wifi_channel
                snap.local_db = data.local_db
                data.local_wss = snap
                self._apply_local_wss_metadata(data, snap)
            except LocalWssCertificateError as err:
                data.local_wss = LocalWssSnapshot(connected=False, last_error=str(err))
                self._handle_local_wss_certificate_error()
                return
            except LocalWssAuthError as err:
                data.local_wss = LocalWssSnapshot(connected=False, last_error=str(err))
                if not self.cloud_enabled and not self.gbs_enabled:
                    raise ConfigEntryAuthFailed(
                        translation_domain=DOMAIN,
                        translation_key="invalid_local_auth",
                        translation_placeholders={"host": self.local_wss.host},
                    ) from err
                if not self._local_wss_auth_reauth_started:
                    self._local_wss_auth_reauth_started = True
                    self.config_entry.async_start_reauth(
                        self.hass, context={"mk_local_wss_reauth": True}
                    )
                return
            except LocalWssError as err:
                self._local_wss_consecutive_failures += 1
                if (
                    self._initialized
                    and data.local_wss.connected
                    and self._local_wss_consecutive_failures <= LOCAL_WSS_TOLERATED_FAILURES
                ):
                    _LOGGER.debug(
                        "Transient local WSS failure #%d on %s (keeping last snapshot): %s",
                        self._local_wss_consecutive_failures,
                        self.local_wss.host,
                        err,
                    )
                    return
                data.local_wss = LocalWssSnapshot(connected=False, last_error=str(err))
                if not self.cloud_enabled and not self.gbs_enabled and self._initialized:
                    raise UpdateFailed(f"Local E64 WS WSS error: {err}") from err
                _LOGGER.debug("Local E64 WS WSS unreachable: %s", err)
                return

        # Fetch local SQLite DB, version info, Wi-Fi info & periodic Wi-Fi RSSI scan
        if data.local_wss.connected:
            await self._async_refresh_local_db(data, force=False)
            await self._async_refresh_local_version_info(data, now)
            await self._async_refresh_local_wifi_info(data, now)
            await self._async_refresh_local_wifi_rssi(data, now)

    async def async_refresh_local_db(
        self, *, force: bool = True
    ) -> LocalDatabaseSnapshot | None:
        """Public locked entry point for services/actions to refresh and fuse the local SQLite DB."""
        if self.data is None:
            return None
        snap = await self._async_refresh_local_db(self.data, force=force, raise_on_error=True)
        if snap is not None and self.data is not None:
            self._fuse_unified_telemetry(self.data)
            self.async_update_listeners()
        return snap or (self.data.local_db if self.data else None)

    async def _async_refresh_local_db(
        self,
        data: E64WsCoordinatorData,
        *,
        force: bool = False,
        raise_on_error: bool = False,
    ) -> LocalDatabaseSnapshot | None:
        """Download and parse the local E64 WS SQLite database (serialized with asyncio.Lock)."""
        if self.local_wss is None:
            return None
        if not inspect.iscoroutinefunction(
            getattr(self.local_wss, "async_download_database", None)
        ):
            return None
        if getattr(self.local_wss, "verify_ssl", False) is not True:
            return None

        async with self._local_db_lock:
            now = time.monotonic()
            min_interval = LOCAL_DB_MIN_REFRESH_INTERVAL_S if force else LOCAL_DB_PERIODIC_INTERVAL_S
            if (
                not force
                and self._last_local_db_sync_mono > 0
                and (now - self._last_local_db_sync_mono) < min_interval
            ):
                return data.local_db

            try:
                raw_db = await self.local_wss.async_download_database()
                parsed = await self.hass.async_add_executor_job(
                    parse_local_database_bytes, raw_db
                )
            except (LocalWssError, LocalDatabaseError) as err:
                if raise_on_error:
                    raise
                _LOGGER.debug("Local SQLite database download/parse skipped: %s", err)
                return None

            self._last_local_db_sync_mono = time.monotonic()
            if (
                self._initialized
                and self._last_seen_local_grind_id is not None
                and parsed.latest_grind_id is not None
                and parsed.latest_grind_id > self._last_seen_local_grind_id
            ):
                # Record observation time for any newly detected grind (backfills empty NTP dates)
                self._local_grind_observed_at[parsed.latest_grind_id] = dt_util.utcnow()
                while len(self._local_grind_observed_at) > 100:
                    self._local_grind_observed_at.popitem(last=False)
            if parsed.latest_grind_id is not None and (
                self._last_seen_local_grind_id is None
                or parsed.latest_grind_id > self._last_seen_local_grind_id
            ):
                self._last_seen_local_grind_id = parsed.latest_grind_id

            synced_at = dt_util.utcnow()
            self._latest_local_db = parsed
            self._latest_local_db_sync = synced_at
            data.local_db = parsed
            data.local_wss.local_db = parsed
            data.local_db_last_sync = synced_at
            return parsed

    async def _async_refresh_local_version_info(
        self, data: E64WsCoordinatorData, now: float
    ) -> None:
        """Fetch `/includeVersionInfo.php` & `/rest_api/get_fw_update_state` on slow tier."""
        if self.local_wss is None:
            return
        if getattr(self.local_wss, "verify_ssl", False) is not True:
            return
        if (
            self._last_local_version_sync_mono > 0
            and (now - self._last_local_version_sync_mono) < SLOW_TIER_INTERVAL
        ):
            return

        synced_any = False
        if inspect.iscoroutinefunction(
            getattr(self.local_wss, "async_get_version_info", None)
        ):
            try:
                vinfo = await self.local_wss.async_get_version_info()
            except LocalWssError as err:
                _LOGGER.debug("Local /includeVersionInfo.php skipped: %s", err)
            else:
                synced_any = True
                if vinfo:
                    data.local_wss.version_info = vinfo
                    if vinfo.get("board_serial"):
                        data.board_serial = str(vinfo["board_serial"])
                        if not data.serial:
                            data.serial = data.board_serial
                    if vinfo.get("board_revision"):
                        data.board_revision = str(vinfo["board_revision"])
                    if vinfo.get("rootfs_version"):
                        data.rootfs_version = str(vinfo["rootfs_version"])
                    if vinfo.get("rootfs_type"):
                        data.rootfs_type = str(vinfo["rootfs_type"])
                    if not data.hmi_sw_version and vinfo.get("hmi_sw_version"):
                        data.hmi_sw_version = str(vinfo["hmi_sw_version"])
                    if not data.bundle_version and vinfo.get("bundle_version"):
                        data.bundle_version = str(vinfo["bundle_version"])

        if inspect.iscoroutinefunction(
            getattr(self.local_wss, "async_get_fw_update_state", None)
        ):
            try:
                fw_st = await self.local_wss.async_get_fw_update_state()
            except LocalWssError as err:
                _LOGGER.debug("Local /rest_api/get_fw_update_state skipped: %s", err)
            else:
                synced_any = True
                if fw_st:
                    data.local_wss.fw_update_state = fw_st

        if synced_any:
            self._last_local_version_sync_mono = now

    async def _async_refresh_local_wifi_info(
        self, data: E64WsCoordinatorData, now: float
    ) -> None:
        """Fetch sanitized local Wi-Fi metadata (/rest_api/get_wifi_info) on slow tier."""
        if self.local_wss is None:
            return
        if not inspect.iscoroutinefunction(
            getattr(self.local_wss, "async_get_wifi_info", None)
        ):
            return
        if getattr(self.local_wss, "verify_ssl", False) is not True:
            return
        if (
            self._last_local_wifi_sync_mono > 0
            and (now - self._last_local_wifi_sync_mono) < SLOW_TIER_INTERVAL
        ):
            return
        try:
            wifi = await self.local_wss.async_get_wifi_info()
        except LocalWssError as err:
            _LOGGER.debug("Local Wi-Fi info poll skipped: %s", err)
            return

        self._last_local_wifi_sync_mono = now
        if wifi:
            data.local_wss.wifi_info = wifi
            if wifi.get("staMacAddress"):
                data.mac_address = str(wifi["staMacAddress"])
            if wifi.get("hostname"):
                data.hostname = str(wifi["hostname"])

    async def _async_refresh_local_wifi_rssi(
        self, data: E64WsCoordinatorData, now: float
    ) -> None:
        """Match `/rest_api/scan_wifi` against connected SSID for live Wi-Fi RSSI (dBm)."""
        if self.local_wss is None or data.local_db is None:
            return
        target_ssid = data.local_db.connected_wifi_ssid
        if not target_ssid:
            return
        if not inspect.iscoroutinefunction(getattr(self.local_wss, "async_scan_wifi", None)):
            return
        if getattr(self.local_wss, "verify_ssl", False) is not True:
            return
        if (
            self._last_local_wifi_scan_mono > 0
            and (now - self._last_local_wifi_scan_mono) < LOCAL_WIFI_SCAN_INTERVAL_S
        ):
            return
        try:
            networks = await self.local_wss.async_scan_wifi()
        except LocalWssError as err:
            _LOGGER.debug("Local Wi-Fi RSSI scan skipped: %s", err)
            return

        self._last_local_wifi_scan_mono = now
        best_rssi: int | None = None
        best_ch: int | None = None
        for net in networks:
            if str(net.get("ssid") or "") != target_ssid:
                continue
            rssi = net.get("rssi")
            if isinstance(rssi, (int, float)) and not isinstance(rssi, bool):
                rssi_int = int(rssi)
                if best_rssi is None or rssi_int > best_rssi:
                    best_rssi = rssi_int
                    ch = net.get("channel")
                    best_ch = int(ch) if isinstance(ch, (int, float)) and not isinstance(ch, bool) else None
        # Update RSSI/channel (and clear stale RSSI when connected SSID is no longer visible)
        data.local_wss.wifi_rssi_dbm = best_rssi
        data.local_wss.wifi_channel = best_ch

    def _apply_local_wss_metadata(
        self, data: E64WsCoordinatorData, snap: LocalWssSnapshot
    ) -> None:
        """Enrich device identity and hardware fault list from Local WSS payloads."""
        data.hardware_faults = extract_hardware_faults(snap.driver_state)
        dd = (
            snap.driver_state.get("data")
            if isinstance(snap.driver_state.get("data"), dict)
            else {}
        )
        cfg = (
            snap.driver_config.get("data")
            if isinstance(snap.driver_config.get("data"), dict)
            else {}
        )
        mi = (
            snap.machine_info.get("data")
            if isinstance(snap.machine_info.get("data"), dict)
            else snap.machine_info
        )
        if isinstance(mi, dict):
            if not data.serial and mi.get("serial"):
                data.serial = str(mi["serial"])
            if not data.hmi_sw_version and mi.get("swVersion"):
                data.hmi_sw_version = str(mi["swVersion"])
            if mi.get("grinderType") and data.model == DEFAULT_MODEL:
                data.model = str(mi["grinderType"])
        if (
            isinstance(cfg, dict)
            and cfg.get("grinderSn")
            and (not data.serial or data.serial == data.board_serial)
        ):
            data.serial = str(cfg["grinderSn"])
        if isinstance(dd, dict):
            if not data.esp_sw_version and dd.get("espVersionNo"):
                data.esp_sw_version = f"V{dd['espVersionNo']}"
            if dd.get("grinderType") and data.model == DEFAULT_MODEL:
                data.model = str(dd["grinderType"])

    def _recompute_today_totals(self, data: E64WsCoordinatorData) -> None:
        """Compute grinds_today and coffee_ground_today_g from Local DB (preferred) or Cloud."""
        today_local = dt_util.now().date()
        if data.local_db is not None:
            same_day = (
                data.local_db.parsed_local_date is None
                or data.local_db.parsed_local_date == today_local
            )
            count = data.local_db.grinds_today if same_day else 0
            grams = data.local_db.coffee_ground_today_g if same_day else 0.0
            # Include untimestamped grinds (or post-midnight timestamped grinds if DB date is stale)
            for rec in data.local_db.recent_grinds:
                raw_ts = rec.get("timestamp")
                if raw_ts and same_day:
                    continue
                gid = rec.get("grind_id")
                uid = str(rec.get("event_uuid") or "")
                ts = (
                    parse_timestamp(raw_ts)
                    if raw_ts
                    else (
                        self._cloud_ts_by_uuid.get(uid)
                        or (
                            self._local_grind_observed_at.get(gid)
                            if isinstance(gid, int)
                            else None
                        )
                    )
                )
                if ts is not None and dt_util.as_local(ts).date() == today_local:
                    count += 1
                    dose = rec.get("dose_g")
                    if isinstance(dose, (int, float)) and not isinstance(dose, bool) and dose > 0:
                        grams = round(grams + float(dose), 1)
            data.grinds_today = count
            data.coffee_ground_today_g = round(grams, 1)
            return

        if self.cloud_enabled:
            grinds_for_today = data.recent_grinds or [
                sh["grind"] for sh in data.shot_history if isinstance(sh.get("grind"), dict)
            ]
            data.grinds_today, data.coffee_ground_today_g = compute_today_grind_stats(
                grinds_for_today
            )

    def _fuse_unified_telemetry(self, data: E64WsCoordinatorData) -> None:
        """Fuse Cloud, Local SQLite DB, and Live WSS into unified latest_grind, totals & alerts."""
        cloud_latest = data.cloud_latest_grind
        local_latest: GrindSummary | None = None

        if data.local_db is not None and data.local_db.recent_grinds:
            top = data.local_db.recent_grinds[0]
            uid = str(top.get("event_uuid") or "")
            gid = top.get("grind_id")
            fallback_ts = (
                self._cloud_ts_by_uuid.get(uid)
                or (self._local_grind_observed_at.get(gid) if isinstance(gid, int) else None)
            )
            local_latest = summarize_local_grind_record(
                top,
                fallback_timestamp=fallback_ts,
                cloud_brew=self._cloud_brew_by_uuid.get(uid),
            )

        # Pick and merge the freshest latest_grind across Local DB, Cloud, and Live WSS
        chosen: GrindSummary | None = None
        if local_latest is not None and cloud_latest is not None:
            if (
                local_latest.event_uuid
                and cloud_latest.event_uuid
                and local_latest.event_uuid == cloud_latest.event_uuid
            ):
                # Same grind: keep Local DB's 0.1 µm precision + brew_weight_target & enrich from Cloud
                chosen = GrindSummary(
                    event_uuid=local_latest.event_uuid,
                    timestamp=local_latest.timestamp or cloud_latest.timestamp,
                    dose_g=local_latest.dose_g if local_latest.dose_g is not None else cloud_latest.dose_g,
                    dose_target_g=(
                        local_latest.dose_target_g
                        if local_latest.dose_target_g is not None
                        else cloud_latest.dose_target_g
                    ),
                    dose_deviation_g=(
                        local_latest.dose_deviation_g
                        if local_latest.dose_deviation_g is not None
                        else cloud_latest.dose_deviation_g
                    ),
                    grind_setting_um=(
                        local_latest.grind_setting_um
                        if local_latest.grind_setting_um is not None
                        else cloud_latest.grind_setting_um
                    ),
                    grind_setting_target_um=(
                        local_latest.grind_setting_target_um
                        if local_latest.grind_setting_target_um is not None
                        else cloud_latest.grind_setting_target_um
                    ),
                    grind_setting_deviation_um=(
                        local_latest.grind_setting_deviation_um
                        if local_latest.grind_setting_deviation_um is not None
                        else cloud_latest.grind_setting_deviation_um
                    ),
                    grind_time_s=(
                        local_latest.grind_time_s
                        if local_latest.grind_time_s is not None
                        else cloud_latest.grind_time_s
                    ),
                    grind_time_noload_s=(
                        local_latest.grind_time_noload_s
                        if local_latest.grind_time_noload_s is not None
                        else cloud_latest.grind_time_noload_s
                    ),
                    grind_time_target_s=(
                        local_latest.grind_time_target_s
                        if local_latest.grind_time_target_s is not None
                        else cloud_latest.grind_time_target_s
                    ),
                    brew_time_target_s=(
                        local_latest.brew_time_target_s
                        if local_latest.brew_time_target_s is not None
                        else cloud_latest.brew_time_target_s
                    ),
                    brew_weight_target_g=(
                        local_latest.brew_weight_target_g
                        if local_latest.brew_weight_target_g is not None
                        else cloud_latest.brew_weight_target_g
                    ),
                    recipe_index=(
                        local_latest.recipe_index
                        if local_latest.recipe_index is not None
                        else cloud_latest.recipe_index
                    ),
                    recipe_mode=local_latest.recipe_mode or cloud_latest.recipe_mode,
                    recipe_type=local_latest.recipe_type or cloud_latest.recipe_type,
                    filter_type=cloud_latest.filter_type or local_latest.filter_type,
                    trigger_mode=local_latest.trigger_mode or cloud_latest.trigger_mode,
                    successful=(
                        local_latest.successful
                        if local_latest.successful is not None
                        else cloud_latest.successful
                    ),
                    m2m_linked=(
                        local_latest.m2m_linked
                        if local_latest.m2m_linked is not None
                        else cloud_latest.m2m_linked
                    ),
                    cloud_recipe_id=local_latest.cloud_recipe_id or cloud_latest.cloud_recipe_id,
                    source="local_db+cloud",
                    yield_g=local_latest.yield_g if local_latest.yield_g is not None else cloud_latest.yield_g,
                    shot_time_s=(
                        local_latest.shot_time_s
                        if local_latest.shot_time_s is not None
                        else cloud_latest.shot_time_s
                    ),
                    brew_ratio=(
                        local_latest.brew_ratio
                        if local_latest.brew_ratio is not None
                        else cloud_latest.brew_ratio
                    ),
                    shot_quality_overall=cloud_latest.shot_quality_overall,
                    shot_quality_brew_time=cloud_latest.shot_quality_brew_time,
                    shot_quality_grind_weight=cloud_latest.shot_quality_grind_weight,
                    shot_quality_grind_time=cloud_latest.shot_quality_grind_time,
                )
            else:
                cloud_uuids = {
                    str(g.get("eventUuid") or "") for g in data.recent_grinds if g.get("eventUuid")
                }
                if local_latest.event_uuid and local_latest.event_uuid not in cloud_uuids:
                    # Brand-new grind already committed locally before Cloud caught up!
                    chosen = local_latest
                elif (
                    local_latest.timestamp is not None
                    and cloud_latest.timestamp is not None
                    and local_latest.timestamp >= cloud_latest.timestamp
                ):
                    chosen = local_latest
                else:
                    chosen = cloud_latest
        elif local_latest is not None:
            chosen = local_latest
        elif cloud_latest is not None:
            chosen = cloud_latest
        elif data.local_wss.connected and data.local_wss.driver_state:
            chosen = summarize_wss_driver_state(data.local_wss.driver_state)

        data.latest_grind = chosen

        # Today's counters
        self._recompute_today_totals(data)

        # Unified active errors & human-readable last error text
        cloud_err_cnt, cloud_err_text = extract_cloud_error_summary(data.error_events)
        if data.local_db is not None:
            # Local alert_log has exact raised/cleared pairing (prevents false stale Cloud counts!)
            data.active_error_count = len(data.local_db.active_alerts)
            if data.local_db.active_alerts:
                data.last_error_text = str(data.local_db.active_alerts[0].get("alert_type") or "")
            elif cloud_err_text:
                data.last_error_text = cloud_err_text
            elif data.local_db.alerts:
                first_raised = next(
                    (a for a in data.local_db.alerts if a.get("raised")), data.local_db.alerts[0]
                )
                data.last_error_text = str(first_raised.get("alert_type") or "") or None
            else:
                data.last_error_text = None
        else:
            data.active_error_count = cloud_err_cnt
            data.last_error_text = cloud_err_text

        # Per-source monotonic grind_completed event deduplication across Local DB & Sync Cloud:
        # Each source seeds its historical UUIDs the FIRST time it delivers data (even if HA
        # started while the grinder was powered off), so historical grinds NEVER fire phantom events.
        seeded_just_now = False
        if not self._local_db_uuids_seeded and data.local_db is not None:
            for rec in data.local_db.recent_grinds:
                ruid = str(rec.get("event_uuid") or "")
                if ruid:
                    self._seen_grind_uuids[ruid] = None
            self._local_db_uuids_seeded = True
            seeded_just_now = True

        if not self._cloud_uuids_seeded and (data.recent_grinds or data.cloud_latest_grind):
            for rec in data.recent_grinds:
                if isinstance(rec, dict):
                    ruid = str(rec.get("eventUuid") or "")
                    if ruid:
                        self._seen_grind_uuids[ruid] = None
            if data.cloud_latest_grind and data.cloud_latest_grind.event_uuid:
                self._seen_grind_uuids[data.cloud_latest_grind.event_uuid] = None
            self._cloud_uuids_seeded = True
            seeded_just_now = True

        new_uuid = data.latest_grind.event_uuid if data.latest_grind else None
        if new_uuid:
            if (
                self._initialized
                and not seeded_just_now
                and new_uuid not in self._seen_grind_uuids
            ):
                self._fire_new_grind_event(data.latest_grind)
            self._seen_grind_uuids[new_uuid] = None
            self._seen_grind_uuids.move_to_end(new_uuid)
            while len(self._seen_grind_uuids) > 200:
                self._seen_grind_uuids.popitem(last=False)
            self._last_seen_grind_uuid = new_uuid

    def _handle_local_wss_certificate_error(self) -> None:
        """Distinguish legacy unpinned, expired pin, and rotated cert without leaking credentials."""
        assert self.local_wss is not None
        pinned_cert = str(self.config_entry.data.get(CONF_LOCAL_CERTIFICATE) or "").strip()
        if not pinned_cert:
            return

        pin_expired = False
        try:
            cert_info, _ = bundle_expiry_summary(pinned_cert)
            if is_certificate_expired(cert_info):
                pin_expired = True
                ir.async_create_issue(
                    self.hass,
                    DOMAIN,
                    self._cert_expiring_issue_id(),
                    is_fixable=False,
                    severity=ir.IssueSeverity.ERROR,
                    translation_key="local_wss_certificate_expired",
                    translation_placeholders={
                        "name": self.config_entry.title,
                        "date": cert_info.not_after.date().isoformat(),
                    },
                )
        except E64CertificateError:
            pass

        if not pin_expired:
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                self._cert_mismatch_issue_id(),
                is_fixable=True,
                severity=ir.IssueSeverity.ERROR,
                translation_key="local_wss_certificate_mismatch",
                translation_placeholders={
                    "name": self.config_entry.title,
                    "host": self.local_wss.host,
                },
                data={"entry_id": self.config_entry.entry_id},
            )
            if not self._local_wss_cert_reauth_started:
                self._local_wss_cert_reauth_started = True
                self.config_entry.async_start_reauth(
                    self.hass, context={"mk_tls_reauth": True}
                )

    def _pick_device(self, devices: list[dict[str, Any]]) -> dict[str, Any] | None:
        if not devices:
            return None
        target_id = self.config_entry.data.get(CONF_DEVICE_ID) or (
            self.sync_api.device_id if self.sync_api else None
        )
        if target_id:
            # A partial listing must never substitute a different grinder.
            return next(
                (dev for dev in devices if str(dev.get("deviceId")) == str(target_id)), None
            )
        for dev in devices:
            dtype = str(dev.get("type") or "").upper()
            if "E64" in dtype or "E65" in dtype or "E80" in dtype:
                return dev
        return devices[0]

    def _fire_new_grind_event(self, summary: GrindSummary | None) -> None:
        if summary is None:
            return
        payload = {
            "entry_id": self.config_entry.entry_id,
            "event_uuid": summary.event_uuid,
            "source": summary.source,
            "dose_g": summary.dose_g,
            "dose_target_g": summary.dose_target_g,
            "grind_setting_um": summary.grind_setting_um,
            "grind_setting_target_um": summary.grind_setting_target_um,
            "grind_time_s": summary.grind_time_s,
            "recipe_index": summary.recipe_index,
            "recipe_mode": summary.recipe_mode,
            "yield_g": summary.yield_g,
            "shot_time_s": summary.shot_time_s,
            "brew_ratio": summary.brew_ratio,
            "shot_quality": summary.shot_quality_overall,
            "successful": summary.successful,
        }
        self.hass.bus.async_fire(EVENT_NEW_GRIND, payload)
        self._queue_grind_event("grind_completed", payload)
