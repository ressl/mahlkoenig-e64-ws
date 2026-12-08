"""Unified multi-path DataUpdateCoordinator for Mahlkönig E64 WS.

Coordinates all three stock-firmware communication paths:
1. Mahlkönig Sync Cloud API (multi-tier fast/medium/slow polling + writes)
2. Local Grind-by-Sync ('Xenia' M2M HTTP server + MARO Model 1 auto-sync)
3. Local On-Grinder HTTPS/WSS live telemetry (live burr distance in µm)
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import timedelta
import logging
import time
from typing import Any

from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntry, ConfigEntryState
from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .analytics import (
    GrindSummary,
    compute_today_grind_stats,
    extract_device_status,
    nested_get,
    summarize_grind_record,
)
from .const import (
    CONF_BURR_HEALTH_THRESHOLD,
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
    CONF_LOCAL_CERTIFICATE,
    CONF_MARO_AUTO_SYNC,
    CONF_SCAN_INTERVAL,
    CONF_STATS_SCAN_INTERVAL,
    DEFAULT_BURR_HEALTH_THRESHOLD,
    DEFAULT_GBS_BIND_HOST,
    DEFAULT_GBS_FINISHING_HOLD,
    DEFAULT_GBS_MACHINE_SERIAL,
    DEFAULT_GBS_PORT,
    DEFAULT_GBS_SHOT_WINDOW,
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
    LOCAL_WSS_TOLERATED_FAILURES,
    RECENT_GRINDS_LIMIT,
    SLOW_TIER_INTERVAL,
)
from .gbs_server import GbsGrindResult, GbsShotRecord, GbsStateMachine, LocalGbsHttpServer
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


@dataclass(slots=True)
class E64WsCoordinatorData:
    """Unified snapshot across Sync Cloud, Local GbS, and Local WSS."""

    # Device identity
    device_name: str = "Mahlkönig E64 WS"
    device_id: str | None = None
    model: str = DEFAULT_MODEL
    serial: str | None = None
    hmi_sw_version: str | None = None
    esp_sw_version: str | None = None
    bundle_version: str | None = None

    # Path 1: Sync Cloud
    cloud_enabled: bool = False
    cloud_connected: bool = False
    device: dict[str, Any] | None = None
    device_status: dict[str, Any] = field(default_factory=dict)
    latest_grind: GrindSummary | None = None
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

    # Path 3: Local On-Grinder HTTPS/WSS
    local_wss_enabled: bool = False
    local_wss: LocalWssSnapshot = field(default_factory=LocalWssSnapshot)


class MahlkoenigE64WsCoordinator(DataUpdateCoordinator[E64WsCoordinatorData]):
    """Coordinate Sync Cloud, Local GbS M2M server, and Local WSS for Mahlkönig E64 WS."""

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

        self.cloud_enabled = bool(config_entry.data.get(CONF_ENABLE_CLOUD, False)) and sync_api is not None
        self.gbs_enabled = bool(
            config_entry.options.get(CONF_ENABLE_GBS, config_entry.data.get(CONF_ENABLE_GBS, False))
        )
        self.local_wss_enabled = (
            bool(config_entry.data.get(CONF_ENABLE_LOCAL_WSS, False)) and local_wss is not None
        )

        self._stats_interval_s = int(
            config_entry.options.get(CONF_STATS_SCAN_INTERVAL, DEFAULT_STATS_SCAN_INTERVAL)
        )
        self._last_medium_update: float = 0.0
        self._last_slow_update: float = 0.0
        self._initialized: bool = False
        self._last_seen_grind_uuid: str | None = None
        self._grind_history_buffer: list[dict[str, Any]] = []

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
            bind_host=self.gbs_bind_host,
            port=self.gbs_port,
            accept_browser_headers=bool(
                config_entry.options.get(CONF_GBS_ACCEPT_BROWSER_HEADERS, False)
            ),
            on_poll=self._handle_gbs_poll,
            on_grind_result=self._handle_gbs_grind,
            on_brew_start=self._handle_gbs_brew_start,
        )
        self._last_poll_notify_mono: float = 0.0
        self._unsub_maro_listener: CALLBACK_TYPE | None = None
        self._unsub_maro_status_listener: CALLBACK_TYPE | None = None
        self._maro_fast_poll_task: asyncio.Task[None] | None = None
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
        if not self.data or not self.cloud_enabled:
            return
        grinds_for_today = self.data.recent_grinds or [
            sh["grind"] for sh in self.data.shot_history if isinstance(sh.get("grind"), dict)
        ]
        count, grams = compute_today_grind_stats(grinds_for_today)
        self.data.grinds_today = count
        self.data.coffee_ground_today_g = grams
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

    async def async_start_background(self) -> None:
        """Start the local GbS HTTP server (if enabled) and MARO Model 1 event listeners."""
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

    async def async_stop_background(self) -> None:
        """Cleanly stop local GbS HTTP server and event subscriptions."""
        self._stop_maro_fast_poll()
        if self._unsub_maro_listener is not None:
            self._unsub_maro_listener()
            self._unsub_maro_listener = None
        if self._unsub_maro_status_listener is not None:
            self._unsub_maro_status_listener()
            self._unsub_maro_status_listener = None
        await self.gbs_server.async_stop()

    async def async_force_refresh(self, *, include_slow: bool = True) -> None:
        """Force an immediate non-debounced refresh across all tiers."""
        self._last_medium_update = 0.0
        if include_slow:
            self._last_slow_update = 0.0
        await self.async_refresh()

    # ── Local GbS Callbacks & MARO Model 1 Closed-Loop Integration ───────────

    @callback
    def _handle_gbs_poll(self) -> None:
        """Throttle HA entity pushes on 2 s grinder polls while reacting immediately on state change."""
        now = time.monotonic()
        was_connected = bool(self.data and self.data.gbs.get("connected"))
        prev_phase = self.data.gbs.get("phase") if self.data else None
        curr_phase = self.gbs_machine.phase(now)
        if not was_connected or prev_phase != curr_phase or (now - self._last_poll_notify_mono) >= 15.0:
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
        task = self._maro_fast_poll_task
        if task is not None and not task.done():
            try:
                current = asyncio.current_task()
            except RuntimeError:
                current = None
            if task is not current:
                task.cancel()
        self._maro_fast_poll_task = None

    def _get_maro_cloud_coordinators(self) -> list[Any]:
        """Return loaded MARO Model 1 coordinators that have MARO Home Cloud enabled."""
        coords = list(
            (self.hass.data.get("maro_model_1") or {}).get("coordinators", {}).values()
        )
        return [c for c in coords if getattr(c, "cloud_enabled", True)]

    @callback
    def _start_maro_fast_poll(self, *, initial_delay_s: float | None = None) -> None:
        """Fast-poll loaded Cloud-enabled MARO Model 1 coordinators while a GbS shot is running."""
        if not self.gbs_enabled or not self.maro_auto_sync:
            return

        maro_entries = self.hass.config_entries.async_entries("maro_model_1")
        maro_coordinators = self._get_maro_cloud_coordinators()
        if maro_entries and not any(
            entry.state == ConfigEntryState.LOADED for entry in maro_entries
        ):
            _LOGGER.warning(
                "E64 WS GbS shot started, but MARO Model 1 integration is not loaded "
                "(check MARO authentication in Home Assistant) — Auto-Sync cannot receive shots"
            )
            return
        if maro_coordinators and not any(
            getattr(coord, "last_update_success", True) for coord in maro_coordinators
        ):
            _LOGGER.warning(
                "E64 WS GbS shot started, but MARO Model 1 coordinator is currently unavailable "
                "(check MARO authentication/connection) — Auto-Sync may time out"
            )

        if not maro_coordinators:
            return

        delay = (
            self._maro_fast_poll_initial_delay_s
            if initial_delay_s is None
            else max(0.0, float(initial_delay_s))
        )
        self._stop_maro_fast_poll()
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
        old_status = str(data.get("old_status") or "").lower()
        new_status = str(data.get("new_status") or "").lower()
        # Once MARO's local API reports brewing finished, offset slightly past MARO's own +8s check
        if old_status == "brewing" and new_status not in ("brewing", "offline", "panic"):
            self._start_maro_fast_poll(initial_delay_s=min(12.0, self._maro_fast_poll_initial_delay_s))

    async def _async_fast_poll_maro(self, *, initial_delay_s: float | None = None) -> None:
        """Gently check MARO Model 1 for a completed shot during an active GbS brew.

        Uses MARO's lightweight single-call metadata probe (`async_check_for_new_shot`,
        without `x-force-refresh: true`) with a delayed start and strict attempt cap so
        MARO's servers are never hammered.
        """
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
                maro_coordinators = self._get_maro_cloud_coordinators()
                if not maro_coordinators:
                    break
                for coord in maro_coordinators:
                    if self.gbs_machine.phase() != "running":
                        break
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
        self._last_maro_shot = payload
        if not self.gbs_enabled or not self.maro_auto_sync:
            self._sync_gbs_into_data()
            return

        duration_s = payload.get("duration_s")
        yield_g = payload.get("yield_g")
        if not isinstance(duration_s, (int, float)) or not isinstance(yield_g, (int, float)):
            _LOGGER.debug("Ignoring maro_model_1_new_shot without numeric duration_s/yield_g")
            self._sync_gbs_into_data()
            return

        if self.gbs_machine.phase() != "running":
            _LOGGER.debug(
                "Received maro_model_1_new_shot (%.1fs, %.1fg) while GbS phase is '%s' "
                "(grinder knob not pressed); storing as latest MARO shot",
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
        """Manually arm a GbS shot (equivalent to pressing the rotary knob)."""
        self.gbs_machine.on_start_request(script_id=9)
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
        self.data.gbs = self.gbs_machine.snapshot()
        self.data.last_maro_shot = self._last_maro_shot
        self.async_update_listeners()

    # ── Periodic Coordinator Poll ────────────────────────────────────────────

    async def _async_update_data(self) -> E64WsCoordinatorData:
        """Fetch latest state from Sync Cloud, Local WSS, and Local GbS state machine."""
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
            hmi_sw_version=prev.hmi_sw_version,
            esp_sw_version=prev.esp_sw_version,
            bundle_version=prev.bundle_version,
            cloud_enabled=self.cloud_enabled,
            cloud_connected=prev.cloud_connected,
            device=prev.device,
            device_status=dict(prev.device_status),
            latest_grind=prev.latest_grind,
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
            gbs=self.gbs_machine.snapshot(),
            last_maro_shot=self._last_maro_shot,
            local_wss_enabled=self.local_wss_enabled,
            local_wss=prev.local_wss,
        )

        # ── Path 1: Mahlkönig Sync Cloud ─────────────────────────────────────
        if self.cloud_enabled and self.sync_api is not None:
            await self._async_poll_cloud(data, now)

        # ── Path 3: Local On-Grinder HTTPS/WSS ───────────────────────────────
        if self.local_wss_enabled and self.local_wss is not None:
            await self._async_poll_local_wss(data)

        # Refresh GbS snapshot right before returning so knob presses during I/O are never lost
        data.gbs_server_running = self.gbs_server.running
        data.gbs_server_error = self.gbs_server.last_error
        data.gbs = self.gbs_machine.snapshot()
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
            _LOGGER.warning("Mahlkönig Sync Cloud temporarily unavailable: %s", err)
            return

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

        # Fetch grinds: try bulk admin-service query first (Commercial), fall back seamlessly
        # to device-service/grind-event/latest (works on Home/Consumer accounts with HTTP 200).
        grinds: list[dict[str, Any]] = []
        try:
            grinds = await self.sync_api.async_get_grind_events(limit=RECENT_GRINDS_LIMIT)
        except MahlkoenigAuthError as err:
            raise ConfigEntryAuthFailed(f"Mahlkönig Sync authentication failed: {err}") from err
        except MahlkoenigApiError as err:
            _LOGGER.debug("Bulk grind-event query unavailable (%s); using device-service latest", err)

        if not grinds and data.device_id:
            try:
                latest_ev = await self.sync_api.async_get_latest_grind_event(data.device_id)
                if latest_ev:
                    grinds = [latest_ev]
            except MahlkoenigApiError as err:
                _LOGGER.debug("device-service latest grind skipped: %s", err)

        grinds = self._merge_grind_buffer(grinds)

        # Fetch paired Sync Scale brews (dashboard shot-history when storeId exists, else device-service)
        shot_history: list[dict[str, Any]] = []
        device_brews: list[dict[str, Any]] = []
        if self.sync_api.store_id is not None:
            try:
                shot_history = await self.sync_api.async_get_shot_history(limit=RECENT_GRINDS_LIMIT)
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

        # Correlate latest grind with matching Sync Scale brew record (by eventUuid or latest)
        data.recent_grinds = grinds
        data.shot_history = shot_history
        brew_by_grind_uuid: dict[str, dict[str, Any]] = {}
        for sh in shot_history:
            g = sh.get("grind") if isinstance(sh.get("grind"), dict) else None
            b = sh.get("brew") if isinstance(sh.get("brew"), dict) else None
            if g and b and g.get("eventUuid"):
                brew_by_grind_uuid[str(g["eventUuid"])] = b
        for b in device_brews:
            guuid = nested_get(b, "payload.grindEventUuid")
            if guuid and str(guuid) not in brew_by_grind_uuid:
                brew_by_grind_uuid[str(guuid)] = b

        latest_grind_raw = grinds[0] if grinds else None
        latest_brew_raw: dict[str, Any] | None = None
        if latest_grind_raw and latest_grind_raw.get("eventUuid"):
            latest_brew_raw = brew_by_grind_uuid.get(str(latest_grind_raw["eventUuid"]))
        if latest_grind_raw is None and shot_history:
            latest_grind_raw = shot_history[0].get("grind")
            latest_brew_raw = shot_history[0].get("brew")
        elif latest_brew_raw is None and shot_history and isinstance(shot_history[0].get("brew"), dict):
            # Keep the most recent Sync Scale brew if present for same shot or fallback
            sh0_grind = shot_history[0].get("grind")
            if not sh0_grind or sh0_grind.get("eventUuid") == (latest_grind_raw or {}).get("eventUuid"):
                latest_brew_raw = shot_history[0].get("brew")

        data.latest_grind = summarize_grind_record(latest_grind_raw, latest_brew_raw)

        # Compute today's grind totals in local HA timezone
        grinds_for_today = grinds or [
            sh["grind"] for sh in shot_history if isinstance(sh.get("grind"), dict)
        ]
        data.grinds_today, data.coffee_ground_today_g = compute_today_grind_stats(grinds_for_today)

        # Fire mahlkoenig_e64_ws_new_grind on newly detected cloud grinds (not on initial boot)
        new_uuid = data.latest_grind.event_uuid if data.latest_grind else None
        if new_uuid:
            if self._initialized and self._last_seen_grind_uuid and new_uuid != self._last_seen_grind_uuid:
                self._fire_new_grind_event(data.latest_grind)
            self._last_seen_grind_uuid = new_uuid

        # Medium tier: errors, store quick-stats, notifications
        if not self._initialized or (now - self._last_medium_update) >= self._stats_interval_s:
            await self._async_poll_cloud_medium(data)
            self._last_medium_update = now

        # Slow tier: cloud recipes, device recipe slots, thresholds, firmware
        if not self._initialized or (now - self._last_slow_update) >= SLOW_TIER_INTERVAL:
            await self._async_poll_cloud_slow(data)
            self._last_slow_update = now

    async def _async_poll_cloud_medium(self, data: E64WsCoordinatorData) -> None:
        assert self.sync_api is not None
        try:
            errors = await self.sync_api.async_get_error_events(limit=20)
            data.error_events = errors
            active = [e for e in errors if not e.get("cleared")]
            data.active_error_count = len(active)
            if errors:
                first = active[0] if active else errors[0]
                trans = first.get("translation") if isinstance(first.get("translation"), dict) else {}
                data.last_error_text = (
                    trans.get("text")
                    or trans.get("title")
                    or first.get("name")
                    or nested_get(first, "payload.code")
                )
            else:
                data.last_error_text = None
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
            data.notifications = await self.sync_api.async_get_notifications(unread_only=True, limit=15)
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
                data.recipe_slots = await self.sync_api.async_get_device_recipe_slots(data.device_id)
            except MahlkoenigApiError as err:
                _LOGGER.debug("Sync recipe-slots poll skipped: %s", err)

        try:
            data.recipe_threshold = await self.sync_api.async_get_recipe_threshold()
        except MahlkoenigApiError as err:
            _LOGGER.debug("Sync recipe-threshold poll skipped: %s", err)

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

    async def _async_poll_local_wss(self, data: E64WsCoordinatorData) -> None:
        assert self.local_wss is not None
        try:
            snap = await self.local_wss.async_fetch_snapshot(include_config=False)
            self._local_wss_consecutive_failures = 0
            self._local_wss_auth_reauth_started = False
            if (
                not self._local_wss_tls_verified_once
                or self._local_wss_cert_reauth_started
                or self._local_wss_auth_reauth_started
            ):
                self._local_wss_tls_verified_once = True
                self._local_wss_cert_reauth_started = False
                self._local_wss_auth_reauth_started = False
                ir.async_delete_issue(self.hass, DOMAIN, self._cert_mismatch_issue_id())
                self._abort_open_local_wss_reauth_flows()

            data.local_wss = snap
            # Enrich identity from RequestNachineInfo if Cloud is disabled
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
        except LocalWssCertificateError as err:
            data.local_wss = LocalWssSnapshot(connected=False, last_error=str(err))
            self._handle_local_wss_certificate_error()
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

    def _handle_local_wss_certificate_error(self) -> None:
        """Distinguish legacy unpinned, expired pin, and rotated cert without leaking credentials."""
        assert self.local_wss is not None
        pinned_cert = str(self.config_entry.data.get(CONF_LOCAL_CERTIFICATE) or "").strip()
        if not pinned_cert:
            # Legacy v1.0.x unpinned entry: keep local_wss_tls_unpinned Repair active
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
        target_id = self.config_entry.data.get(CONF_DEVICE_ID)
        if target_id:
            for dev in devices:
                if str(dev.get("deviceId")) == str(target_id):
                    return dev
        # Prefer an E64 grinder over a scale if multiple devices exist in the store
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
