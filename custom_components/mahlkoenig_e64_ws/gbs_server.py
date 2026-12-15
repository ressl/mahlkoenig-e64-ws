"""Local Grind-by-Sync ('Xenia' M2M) HTTP Server & State Machine for Mahlkönig E64 WS.

Implements the local HTTP protocol that a stock Mahlkönig E64 WS polls every 2 s
when 'Connectivity -> Machine To Machine -> Enable Xenia' is pointed at Home Assistant:
  - GET  /api/v2/machine
  - GET  /api/v2/mako
  - POST /api/v2/brewratio
  - POST /api/v2/scripts/execute

When a shot is reported (manually, via service, or automatically from MARO Model 1's
`maro_model_1_new_shot` event), the emulated machine transitions to `ACTIVE FINISHING`
(MA_STATUS=4) with the measured extraction time and weight. The grinder decides
whether to use the result. Arming the local timer does not press the grinder dial.
"""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from enum import IntEnum
from ipaddress import IPv4Address, IPv6Address
import json
import logging
import math
import socket
import time
from typing import Any, Literal

from aiohttp import web
from homeassistant.util import dt as dt_util

from .const import (
    DEFAULT_GBS_BIND_HOST,
    DEFAULT_GBS_FINISHING_HOLD,
    DEFAULT_GBS_MACHINE_SERIAL,
    DEFAULT_GBS_PORT,
    DEFAULT_GBS_SHOT_WINDOW,
    GBS_CONNECTED_TIMEOUT_S,
    GBS_EXTRACTION_STATUS_BREWING,
    GBS_EXTRACTION_STATUS_FINISHED,
    GBS_EXTRACTION_STATUS_IDLE,
    GBS_EXTRACTION_STATUS_USER_ABORT,
    GBS_HEATED_TOLERANCE_C,
    GBS_MAX_BODY_BYTES,
    GBS_MAX_EXTRACTION_TIME_MS,
    GBS_MIN_EXTRACTION_TIME_MS,
    GBS_PATH_BREWRATIO,
    GBS_PATH_MACHINE,
    GBS_PATH_MAKO,
    GBS_PATH_SCRIPTS_EXECUTE,
    GBS_TANK_LEVEL_EMPTY,
    GBS_TANK_LEVEL_FULL,
)
from .local_host import parse_ip, sanitize_local_host

_LOGGER = logging.getLogger(__name__)
_DNS_CACHE_SECONDS = 60
_DNS_RETRY_SECONDS = 10
_DNS_TIMEOUT_SECONDS = 3


class MachineStatus(IntEnum):
    """Exact MA_STATUS integer codes expected by the E64 WS."""

    OFF = 0
    ON = 1
    ECO = 2
    ACTIVE_SERVING = 3
    ACTIVE_FINISHING = 4
    TESTING = 5
    FAULT = 6


@dataclass(slots=True)
class GbsGrindResult:
    """Payload received from E64 WS on POST /api/v2/brewratio after a GbS grind."""

    target_weight_g: float | None = None
    filter_id: str | None = None
    received_at: datetime = field(default_factory=dt_util.utcnow)
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class GbsShotRecord:
    """Record of a shot reported back to the E64 WS."""

    reported_at: datetime
    duration_ms: int
    weight_g: float
    aborted: bool
    in_grinder_range: bool
    source: str = "manual"
    target_weight_g: float | None = None


class GbsStateMachine:
    """Deterministic time-driven state machine for the emulated Xenia espresso machine."""

    def __init__(
        self,
        *,
        serial: str = DEFAULT_GBS_MACHINE_SERIAL,
        finishing_hold_s: float = DEFAULT_GBS_FINISHING_HOLD,
        shot_window_s: int = DEFAULT_GBS_SHOT_WINDOW,
    ) -> None:
        self.serial = serial
        self.finishing_hold_s = max(3.0, min(60.0, float(finishing_hold_s)))
        self.shot_window_s = max(0, min(3600, int(shot_window_s)))

        # Idle machine conditions mirrored to the grinder
        self.base_status: MachineStatus = MachineStatus.ON
        self.bg_set_temp: float = 93.0
        self.bg_sens_temp: float = 93.0
        self.tank_level: int = GBS_TANK_LEVEL_FULL
        self.flowrate_ml_s: float = 0.0

        # Dynamic shot lifecycle state
        self._phase: str = "idle"  # idle | running | finishing
        self._phase_started_mono: float = 0.0
        self._start_source: Literal["grinder", "home_assistant"] | None = None
        self._final_time_ms: int = 0
        self._final_weight_g: float = 0.0
        self._final_aborted: bool = False
        self._last_script_id: int | None = None

        # Grinder connection tracking
        self.last_poll_mono: float | None = None
        self.last_poll_utc: datetime | None = None
        self.grinder_ip: str | None = None
        self.poll_count: int = 0

        # Last grind & shot history
        self.last_grind_result: GbsGrindResult | None = None
        self.last_shot_record: GbsShotRecord | None = None
        self.shot_history: deque[GbsShotRecord] = deque(maxlen=30)

    def _advance(self, now: float) -> None:
        """Advance time-based transitions (shot timeout / finishing hold expiry)."""
        if self._phase == "running":
            if self.shot_window_s > 0 and (now - self._phase_started_mono) >= self.shot_window_s:
                _LOGGER.debug("GbS shot timed out after %ss; transitioning to aborted finishing", self.shot_window_s)
                elapsed_ms = int((now - self._phase_started_mono) * 1000)
                self._enter_finishing(
                    now=now,
                    duration_ms=elapsed_ms,
                    weight_g=0.0,
                    aborted=True,
                    source="timeout",
                )
        elif self._phase == "finishing" and (now - self._phase_started_mono) >= self.finishing_hold_s:
            self._phase = "idle"

    def _enter_finishing(
        self,
        *,
        now: float,
        duration_ms: int,
        weight_g: float,
        aborted: bool,
        source: str,
    ) -> GbsShotRecord:
        self._phase = "finishing"
        self._start_source = None
        self._phase_started_mono = now
        self._final_time_ms = max(0, int(duration_ms))
        self._final_weight_g = max(0.0, round(float(weight_g), 1))
        self._final_aborted = aborted
        in_range = (
            not aborted
            and GBS_MIN_EXTRACTION_TIME_MS < self._final_time_ms <= GBS_MAX_EXTRACTION_TIME_MS
        )
        record = GbsShotRecord(
            reported_at=dt_util.utcnow(),
            duration_ms=self._final_time_ms,
            weight_g=self._final_weight_g,
            aborted=aborted,
            in_grinder_range=in_range,
            source=source,
            target_weight_g=(
                self.last_grind_result.target_weight_g if self.last_grind_result else None
            ),
        )
        self.last_shot_record = record
        self.shot_history.appendleft(record)
        return record

    def phase(self, now: float | None = None) -> str:
        """Return current shot phase ('idle', 'running', 'finishing')."""
        t = time.monotonic() if now is None else now
        self._advance(t)
        return self._phase

    def is_connected(self, now: float | None = None) -> bool:
        """Return True if the E64 WS polled within GBS_CONNECTED_TIMEOUT_S."""
        if self.last_poll_mono is None:
            return False
        t = time.monotonic() if now is None else now
        return (t - self.last_poll_mono) <= GBS_CONNECTED_TIMEOUT_S

    def is_ready_for_grind(self, now: float | None = None) -> bool:
        """Return True if the current Mako state allows the E64 WS to grind."""
        t = time.monotonic() if now is None else now
        self._advance(t)
        if self._phase == "running":
            return False
        if self.base_status not in (MachineStatus.ON, MachineStatus.ACTIVE_FINISHING):
            return False
        if self.bg_sens_temp <= self.bg_set_temp - GBS_HEATED_TOLERANCE_C:
            return False
        return self.tank_level == GBS_TANK_LEVEL_FULL

    def note_poll(self, peer_ip: str | None, *, now: float | None = None) -> None:
        """Record an incoming request from the grinder."""
        t = time.monotonic() if now is None else now
        self.last_poll_mono = t
        self.last_poll_utc = dt_util.utcnow()
        self.poll_count += 1
        if peer_ip:
            self.grinder_ip = peer_ip

    def identity_payload(self) -> dict[str, Any]:
        """Build the GET /api/v2/machine JSON response."""
        return {
            "MA_TYPE": 1,
            "MA_SUBTYPE": 0,
            "MA_SN": self.serial,
            "FW_VERSION_MAJOR": 4,
            "FW_VERSION_MINOR": 226,
            "ESP_FW_MAJOR": 3,
            "ESP_FW_MINOR": 87,
            "MA_MAX_AMPERE": 13,
            "MA_FIX_WATER_SUPPLY": 0,
            "BLE": 0,
            "MA_DELAY": -1,
        }

    def mako_payload(self, now: float | None = None) -> dict[str, Any]:
        """Build the GET /api/v2/mako JSON response with exact E64 WS wire keys."""
        t = time.monotonic() if now is None else now
        self._advance(t)

        if self._phase == "running":
            elapsed_ms = max(0, int((t - self._phase_started_mono) * 1000))
            status = MachineStatus.ACTIVE_SERVING
            extr_status = GBS_EXTRACTION_STATUS_BREWING
            real_time_ms = elapsed_ms
            volume_ml = 0.0
        elif self._phase == "finishing":
            status = MachineStatus.ACTIVE_FINISHING
            extr_status = (
                GBS_EXTRACTION_STATUS_USER_ABORT
                if self._final_aborted
                else GBS_EXTRACTION_STATUS_FINISHED
            )
            real_time_ms = self._final_time_ms
            volume_ml = self._final_weight_g
        else:
            status = self.base_status
            extr_status = GBS_EXTRACTION_STATUS_IDLE
            real_time_ms = 0
            volume_ml = 0.0

        return {
            "REAL_EXTRACTION_TIME_MS": real_time_ms,
            "PU_SENS_FLOW_METER_VOLUME": volume_ml,
            "PU_SENS_FLOW_METER_FLOWRATE": round(self.flowrate_ml_s, 2),
            "BG_SET_TEMP": round(self.bg_set_temp, 1),
            "BG_SENS_TEMP": round(self.bg_sens_temp, 1),
            "TANK_LEVEL": int(self.tank_level),
            "script": "",
            "TIMESTAMP": dt_util.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ"),
            "MA_EXTRACTION_STATUS": extr_status,
            "MA_STATUS": int(status),
        }

    def on_grind_result(self, payload: dict[str, Any]) -> GbsGrindResult:
        """Handle POST /api/v2/brewratio sent by the E64 WS after a GbS grind."""
        target_weight: float | None = None
        raw_w = payload.get("SYNC_BEVERAGE_WEIGHT")
        if isinstance(raw_w, (int, float, str)) and not isinstance(raw_w, bool):
            try:
                value = float(raw_w)
            except (ValueError, OverflowError):
                pass
            else:
                if math.isfinite(value) and value >= 0:
                    target_weight = round(value, 1)

        raw_filter = payload.get("SYNC_FILTER")
        filter_id: str | None = None
        if raw_filter is not None:
            clean = "".join(ch for ch in str(raw_filter) if ch.isprintable())[:64]
            filter_id = clean or None

        result = GbsGrindResult(
            target_weight_g=target_weight,
            filter_id=filter_id,
            received_at=dt_util.utcnow(),
            raw=dict(payload),
        )
        self.last_grind_result = result
        return result

    def on_start_request(
        self,
        script_id: int | None = 9,
        *,
        source: Literal["grinder", "home_assistant"] = "grinder",
        now: float | None = None,
    ) -> None:
        """Start serving and distinguish a grinder request from a local timer."""
        t = time.monotonic() if now is None else now
        self._phase = "running"
        self._phase_started_mono = t
        self._start_source = source
        self._last_script_id = script_id

    def report_shot(
        self,
        *,
        duration_s: float,
        weight_g: float,
        aborted: bool = False,
        source: str = "manual",
        now: float | None = None,
    ) -> GbsShotRecord:
        """Make the result available for the grinder's next poll."""
        t = time.monotonic() if now is None else now
        self._advance(t)
        duration_ms = max(0, min(600_000, int(round(float(duration_s) * 1000))))
        return self._enter_finishing(
            now=t,
            duration_ms=duration_ms,
            weight_g=max(0.0, float(weight_g)),
            aborted=aborted,
            source=source,
        )

    def abort_shot(self, *, source: str = "user_abort", now: float | None = None) -> GbsShotRecord:
        """Abort the active shot with MA_EXTRACTION_STATUS=2 so the grinder skips adjustment."""
        t = time.monotonic() if now is None else now
        elapsed_ms = (
            max(0, int((t - self._phase_started_mono) * 1000))
            if self._phase == "running"
            else 0
        )
        return self._enter_finishing(
            now=t,
            duration_ms=elapsed_ms,
            weight_g=0.0,
            aborted=True,
            source=source,
        )

    def set_machine_ready(self, ready: bool) -> None:
        """Toggle base machine state between ON and OFF (Standby)."""
        self.base_status = MachineStatus.ON if ready else MachineStatus.OFF

    def set_tank_full(self, full: bool) -> None:
        """Toggle reported water tank state (1=full, 0=empty)."""
        self.tank_level = GBS_TANK_LEVEL_FULL if full else GBS_TANK_LEVEL_EMPTY

    def set_machine_temp(self, sens_temp_c: float, set_temp_c: float | None = None) -> None:
        """Update reported brew group temperature."""
        self.bg_sens_temp = round(float(sens_temp_c), 1)
        if set_temp_c is not None:
            self.bg_set_temp = round(float(set_temp_c), 1)

    def set_flowrate(self, flowrate_ml_s: float) -> None:
        """Update reported pump flowrate (ml/s; >15 ml/s for >3s signals a flush)."""
        self.flowrate_ml_s = max(0.0, min(50.0, round(float(flowrate_ml_s), 2)))

    def snapshot(self, now: float | None = None) -> dict[str, Any]:
        """Serialize current GbS state for sensors and Lovelace cards."""
        t = time.monotonic() if now is None else now
        phase = self.phase(t)
        elapsed_s = (
            round(max(0.0, t - self._phase_started_mono), 1) if phase == "running" else 0.0
        )
        return {
            "connected": self.is_connected(t),
            "phase": phase,
            "start_source": self._start_source,
            "shot_running": phase == "running",
            "elapsed_s": elapsed_s,
            "machine_ready": self.is_ready_for_grind(t),
            "base_status": self.base_status.name.lower(),
            "tank_full": self.tank_level == GBS_TANK_LEVEL_FULL,
            "bg_sens_temp": self.bg_sens_temp,
            "bg_set_temp": self.bg_set_temp,
            "grinder_ip": self.grinder_ip,
            "last_poll": self.last_poll_utc.isoformat() if self.last_poll_utc else None,
            "poll_count": self.poll_count,
            "finishing_hold_s": self.finishing_hold_s,
            "shot_window_s": self.shot_window_s,
            "target_weight_g": (
                self.last_grind_result.target_weight_g if self.last_grind_result else None
            ),
            "filter_id": (
                self.last_grind_result.filter_id if self.last_grind_result else None
            ),
            "last_reported_time_s": (
                round(self.last_shot_record.duration_ms / 1000.0, 1)
                if self.last_shot_record
                else None
            ),
            "last_reported_weight_g": (
                self.last_shot_record.weight_g if self.last_shot_record else None
            ),
            "last_reported_in_range": (
                self.last_shot_record.in_grinder_range if self.last_shot_record else None
            ),
            "last_reported_source": (
                self.last_shot_record.source if self.last_shot_record else None
            ),
            "recent_shots": [
                {
                    "reported_at": r.reported_at.isoformat(),
                    "duration_s": round(r.duration_ms / 1000.0, 1),
                    "weight_g": r.weight_g,
                    "aborted": r.aborted,
                    "in_grinder_range": r.in_grinder_range,
                    "source": r.source,
                    "target_weight_g": r.target_weight_g,
                }
                for r in self.shot_history
            ],
        }


class LocalGbsHttpServer:
    """Embedded aiohttp HTTP server presenting the Xenia /api/v2/* routes to E64 WS."""

    def __init__(
        self,
        state_machine: GbsStateMachine,
        *,
        grinder_host: str,
        bind_host: str = DEFAULT_GBS_BIND_HOST,
        port: int = DEFAULT_GBS_PORT,
        accept_browser_headers: bool = False,
        on_poll: Callable[[], None] | None = None,
        on_grind_result: Callable[[GbsGrindResult], None] | None = None,
        on_brew_start: Callable[[int | None], None] | None = None,
    ) -> None:
        self.state_machine = state_machine
        self.grinder_host = sanitize_local_host(grinder_host)
        self._grinder_ip = parse_ip(self.grinder_host)
        self._resolved_ips: set[IPv4Address | IPv6Address] = set()
        self._resolve_after = 0.0
        self._resolve_lock = asyncio.Lock()
        self.bind_host = bind_host
        self.port = int(port)
        self.accept_browser_headers = accept_browser_headers
        self._on_poll = on_poll
        self._on_grind_result = on_grind_result
        self._on_brew_start = on_brew_start

        self._runner: web.AppRunner | None = None
        self._site: web.TCPSite | None = None
        self.running: bool = False
        self.last_error: str | None = None

    def build_app(self) -> web.Application:
        """Create the aiohttp web application (also usable directly in unit tests)."""
        app = web.Application(client_max_size=GBS_MAX_BODY_BYTES)
        app.router.add_route("*", "/{tail:.*}", self._handle_request)
        return app

    async def async_start(self) -> bool:
        """Start listening for the E64 WS. Returns False cleanly if port is unavailable."""
        if self.running:
            return True
        if not self.grinder_host:
            self.last_error = "Configure the grinder address before starting Grind-by-Sync"
            return False
        app = self.build_app()
        runner = web.AppRunner(app, access_log=None)
        await runner.setup()
        try:
            site = web.TCPSite(runner, self.bind_host, self.port)
            await site.start()
        except OSError as err:
            await runner.cleanup()
            self.running = False
            self.last_error = f"Could not bind GbS server on {self.bind_host}:{self.port}: {err}"
            _LOGGER.warning(
                "%s. Free the port or choose another one in the Mahlkönig E64 WS options.",
                self.last_error,
            )
            return False

        self._runner = runner
        self._site = site
        self.running = True
        self.last_error = None
        _LOGGER.info(
            "Mahlkönig E64 WS local Grind-by-Sync (Xenia M2M) server listening on %s:%s",
            self.bind_host,
            self.port,
        )
        return True

    async def async_stop(self) -> None:
        """Stop the local GbS HTTP server."""
        if self._runner is not None:
            await self._runner.cleanup()
        self._runner = None
        self._site = None
        self.running = False
        self._resolved_ips.clear()
        self._resolve_after = 0.0

    async def _is_grinder(self, remote: str | None) -> bool:
        """Match the socket peer against the configured grinder, never request headers."""
        peer = parse_ip(remote)
        if peer is None or not self.grinder_host:
            return False
        if self._grinder_ip is not None:
            return peer == self._grinder_ip

        # A grinder polls every two seconds. Share one lookup across concurrent
        # requests and discard expired addresses even when resolution fails.
        async with self._resolve_lock:
            if time.monotonic() >= self._resolve_after:
                try:
                    async with asyncio.timeout(_DNS_TIMEOUT_SECONDS):
                        results = await asyncio.get_running_loop().getaddrinfo(
                            self.grinder_host, None, type=socket.SOCK_STREAM
                        )
                except (OSError, UnicodeError) as err:
                    _LOGGER.debug("Could not resolve the configured GbS grinder: %s", err)
                    results = []
                self._resolved_ips = {
                    ip for *_, addr in results if (ip := parse_ip(addr[0])) is not None
                }
                ttl = _DNS_CACHE_SECONDS if self._resolved_ips else _DNS_RETRY_SECONDS
                self._resolve_after = time.monotonic() + ttl
            return peer in self._resolved_ips

    async def _handle_request(self, request: web.Request) -> web.Response:
        """Handle all incoming HTTP requests on the grinder listener."""
        peer = request.remote
        if not await self._is_grinder(peer):
            return web.Response(status=403, text="Forbidden")
        if not self.accept_browser_headers and (
            "Origin" in request.headers or "Sec-Fetch-Site" in request.headers
        ):
            return web.Response(status=403, text="Browser requests are refused on the GbS port")

        try:
            raw_body = await request.read()
        except web.HTTPRequestEntityTooLarge:
            return web.Response(status=413, text="Payload too large")

        if len(raw_body) > GBS_MAX_BODY_BYTES:
            return web.Response(status=413, text="Payload too large")

        path = request.path.rstrip("/") or "/"
        method = request.method.upper()

        if method == "GET" and path == GBS_PATH_MACHINE:
            self.state_machine.note_poll(peer)
            if self._on_poll:
                self._on_poll()
            return web.json_response(self.state_machine.identity_payload())

        if method == "GET" and path == GBS_PATH_MAKO:
            self.state_machine.note_poll(peer)
            payload = self.state_machine.mako_payload()
            if self._on_poll:
                self._on_poll()
            return web.json_response(payload)

        if method == "POST" and path == GBS_PATH_BREWRATIO:
            parsed = self._parse_json_dict(raw_body)
            if parsed is None:
                return web.Response(status=400, text="Expected a JSON object")
            self.state_machine.note_poll(peer)
            result = self.state_machine.on_grind_result(parsed)
            if self._on_grind_result:
                self._on_grind_result(result)
            return web.json_response({})

        if method == "POST" and path == GBS_PATH_SCRIPTS_EXECUTE:
            parsed = self._parse_json_dict(raw_body) if raw_body else {}
            if parsed is None:
                return web.Response(status=400, text="Expected a JSON object")
            script_id: int | None = None
            if (raw_id := parsed.get("ID")) is not None:
                if isinstance(raw_id, float) and not raw_id.is_integer():
                    return web.Response(status=400, text="Invalid script ID")
                if isinstance(raw_id, bool) or not isinstance(raw_id, (int, float, str)):
                    return web.Response(status=400, text="Invalid script ID")
                try:
                    script_id = int(raw_id)
                except ValueError:
                    return web.Response(status=400, text="Invalid script ID")
            self.state_machine.note_poll(peer)
            self.state_machine.on_start_request(script_id)
            if self._on_brew_start:
                self._on_brew_start(script_id)
            return web.json_response({})

        # Unknown grinder requests receive empty JSON like gbs-anywhere.
        if path == "/api/v2" or path.startswith("/api/v2/"):
            _LOGGER.debug("Unknown E64 WS GbS request %s %s", method, path)
        return web.json_response({})

    @staticmethod
    def _parse_json_dict(raw_body: bytes) -> dict[str, Any] | None:
        if not raw_body:
            return None
        try:
            obj = json.loads(raw_body.decode("utf-8"))
        except (ValueError, RecursionError):
            return None
        return obj if isinstance(obj, dict) else None
