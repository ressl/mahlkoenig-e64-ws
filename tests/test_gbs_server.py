"""Tests for the Local Grind-by-Sync ('Xenia' M2M) state machine and HTTP server."""

from __future__ import annotations

import asyncio
import socket
from unittest.mock import AsyncMock, Mock, patch

from aiohttp.test_utils import TestClient, TestServer
import pytest

from custom_components.mahlkoenig_e64_ws.const import (
    GBS_EXTRACTION_STATUS_BREWING,
    GBS_EXTRACTION_STATUS_FINISHED,
    GBS_EXTRACTION_STATUS_IDLE,
    GBS_EXTRACTION_STATUS_USER_ABORT,
    GBS_PATH_BREWRATIO,
    GBS_PATH_MACHINE,
    GBS_PATH_MAKO,
    GBS_PATH_SCRIPTS_EXECUTE,
)
from custom_components.mahlkoenig_e64_ws.gbs_server import (
    GbsStateMachine,
    LocalGbsHttpServer,
    MachineStatus,
)


def test_gbs_state_machine_full_lifecycle() -> None:
    """Verify idle -> knob press (running) -> report_shot (finishing) -> idle after hold."""
    sm = GbsStateMachine(finishing_hold_s=6.0, shot_window_s=120)
    t0 = 1000.0

    # Initially idle and ready to grind
    mako0 = sm.mako_payload(t0)
    assert mako0["MA_STATUS"] == int(MachineStatus.ON)
    assert mako0["MA_EXTRACTION_STATUS"] == GBS_EXTRACTION_STATUS_IDLE
    assert sm.is_ready_for_grind(t0) is True

    # Grinder reports brew ratio after grind
    res = sm.on_grind_result({"SYNC_BEVERAGE_WEIGHT": 38.5, "SYNC_FILTER": "2"})
    assert res.target_weight_g == 38.5
    assert res.filter_id == "2"

    # Grinder knob press starts extraction
    sm.on_start_request(script_id=9, now=t0 + 2.0)
    mako_run = sm.mako_payload(t0 + 10.0)
    assert mako_run["MA_STATUS"] == int(MachineStatus.ACTIVE_SERVING)
    assert mako_run["MA_EXTRACTION_STATUS"] == GBS_EXTRACTION_STATUS_BREWING
    assert mako_run["REAL_EXTRACTION_TIME_MS"] == 8000
    assert sm.is_ready_for_grind(t0 + 10.0) is False

    # Shot finishes & is reported (MARO Model 1 or manual)
    rec = sm.report_shot(duration_s=28.5, weight_g=38.2, source="maro_model_1", now=t0 + 30.5)
    assert rec.in_grinder_range is True
    assert rec.duration_ms == 28500
    assert rec.weight_g == 38.2

    # During finishing_hold, mako shows ACTIVE FINISHING with final time & volume
    mako_fin = sm.mako_payload(t0 + 33.0)
    assert mako_fin["MA_STATUS"] == int(MachineStatus.ACTIVE_FINISHING)
    assert mako_fin["MA_EXTRACTION_STATUS"] == GBS_EXTRACTION_STATUS_FINISHED
    assert mako_fin["REAL_EXTRACTION_TIME_MS"] == 28500
    assert mako_fin["PU_SENS_FLOW_METER_VOLUME"] == 38.2

    # After finishing_hold (6 s), machine returns cleanly to ON / idle
    mako_done = sm.mako_payload(t0 + 37.0)
    assert mako_done["MA_STATUS"] == int(MachineStatus.ON)
    assert sm.phase(t0 + 37.0) == "idle"


def test_gbs_start_source_tracks_only_the_current_running_shot() -> None:
    """A local arm opens the same timer but is no evidence of a request from the grinder."""
    sm = GbsStateMachine(finishing_hold_s=5.0, shot_window_s=60)
    assert sm.snapshot(0)["start_source"] is None
    sm.on_start_request(script_id=None, source="home_assistant", now=1)
    assert sm.snapshot(2)["start_source"] == "home_assistant"
    assert sm.mako_payload(2)["MA_STATUS"] == int(MachineStatus.ACTIVE_SERVING)
    sm.on_start_request(script_id=9, now=3)
    assert sm.snapshot(4)["start_source"] == "grinder"
    assert sm.snapshot(4)["elapsed_s"] == 1
    sm.report_shot(duration_s=22, weight_g=24, now=25)
    assert sm.snapshot(26)["start_source"] is None
    assert sm.snapshot(31)["start_source"] is None
    sm.on_start_request(script_id=None, source="home_assistant", now=32)
    assert sm.snapshot(92)["start_source"] is None


def test_gbs_abort_timeout_and_range_checks() -> None:
    """Verify user abort, shot_window timeout, out-of-range detection, and grind gates."""
    sm = GbsStateMachine(finishing_hold_s=5.0, shot_window_s=60)
    t0 = 2000.0

    # User abort sends MA_EXTRACTION_STATUS = 2
    sm.on_start_request(now=t0)
    rec_abort = sm.abort_shot(now=t0 + 12.0)
    assert rec_abort.aborted is True
    assert rec_abort.in_grinder_range is False
    assert sm.mako_payload(t0 + 13.0)["MA_EXTRACTION_STATUS"] == GBS_EXTRACTION_STATUS_USER_ABORT

    # Timeout aborts running shot automatically after shot_window_s
    sm.on_start_request(now=t0 + 20.0)
    mako_to = sm.mako_payload(t0 + 81.0)
    assert mako_to["MA_STATUS"] == int(MachineStatus.ACTIVE_FINISHING)
    assert mako_to["MA_EXTRACTION_STATUS"] == GBS_EXTRACTION_STATUS_USER_ABORT

    # Short (<=10s) and very long (>80s) shots are flagged out of grinder range
    assert sm.report_shot(duration_s=9.5, weight_g=20.0, now=t0 + 100.0).in_grinder_range is False
    assert sm.report_shot(duration_s=85.0, weight_g=40.0, now=t0 + 110.0).in_grinder_range is False

    # Cold brew group or empty tank blocks grinding
    sm.set_machine_temp(85.0, 93.0)
    assert sm.is_ready_for_grind(t0 + 120.0) is False
    sm.set_machine_temp(93.0, 93.0)
    sm.set_tank_full(False)
    assert sm.is_ready_for_grind(t0 + 120.0) is False
    sm.set_tank_full(True)
    assert sm.is_ready_for_grind(t0 + 120.0) is True


@pytest.mark.asyncio
async def test_gbs_http_server_routes_and_security_guards(socket_enabled: None) -> None:
    """Verify all four /api/v2/* routes, browser-header refusal, and body cap."""
    events: list[str] = []
    sm = GbsStateMachine()
    server = LocalGbsHttpServer(
        sm,
        grinder_host="127.0.0.1",
        on_poll=lambda: events.append("poll"),
        on_grind_result=lambda r: events.append(f"grind:{r.target_weight_g}"),
        on_brew_start=lambda sid: events.append(f"start:{sid}"),
    )
    app = server.build_app()

    async with TestClient(TestServer(app)) as client:
        # Browser headers refused by default
        resp_browser = await client.get(GBS_PATH_MAKO, headers={"Origin": "https://evil.example"})
        assert resp_browser.status == 403

        # GET /api/v2/machine
        resp_id = await client.get(GBS_PATH_MACHINE)
        assert resp_id.status == 200
        id_json = await resp_id.json()
        assert id_json["MA_TYPE"] == 1
        assert id_json["MA_SN"] == "0000000000"

        # POST /api/v2/brewratio
        resp_br = await client.post(
            GBS_PATH_BREWRATIO,
            json={"SYNC_BEVERAGE_WEIGHT": 36.0, "SYNC_FILTER": "double"},
        )
        assert resp_br.status == 200
        assert sm.last_grind_result is not None
        assert sm.last_grind_result.target_weight_g == 36.0

        # POST /api/v2/scripts/execute
        resp_exec = await client.post(GBS_PATH_SCRIPTS_EXECUTE, json={"ID": 9})
        assert resp_exec.status == 200
        assert sm.phase() == "running"
        assert sm.snapshot()["start_source"] == "grinder"

        # GET /api/v2/mako reports ACTIVE_SERVING
        resp_mako = await client.get(GBS_PATH_MAKO)
        assert resp_mako.status == 200
        mako_json = await resp_mako.json()
        assert mako_json["MA_STATUS"] == int(MachineStatus.ACTIVE_SERVING)

        # Oversized body (> 4 KiB) rejected with 413
        resp_big = await client.post(GBS_PATH_BREWRATIO, data=b"x" * 5000)
        assert resp_big.status == 413

    assert "grind:36.0" in events
    assert "start:9" in events
    assert sm.is_connected() is True


async def test_invalid_grinder_data_does_not_start_a_shot(socket_enabled: None) -> None:
    """Truncated messages and invalid script IDs must not trigger a brew."""
    sm = GbsStateMachine()
    start = Mock()
    server = LocalGbsHttpServer(sm, grinder_host="127.0.0.1", on_brew_start=start)
    async with TestClient(TestServer(server.build_app())) as client:
        for body in (b"{", b"[]", b'{"ID":true}', b'{"ID":2.4}', b'{"ID":NaN}', b'{"ID":"bad"}'):
            assert (await client.post(GBS_PATH_SCRIPTS_EXECUTE, data=body)).status == 400
        assert (await client.post(GBS_PATH_BREWRATIO, data=b"not JSON")).status == 400
        assert sm.poll_count == 0
        assert sm.phase() == "idle"
        start.assert_not_called()
        assert (await client.post(GBS_PATH_SCRIPTS_EXECUTE, json={"ID": "9"})).status == 200
        start.assert_called_once_with(9)
    for invalid in ("NaN", "-1", float("inf"), True, 10**400):
        assert sm.on_grind_result({"SYNC_BEVERAGE_WEIGHT": invalid}).target_weight_g is None


@pytest.mark.parametrize("accept_browser_headers", [False, True])
async def test_gbs_rejects_other_peers_before_accessing_state(
    socket_enabled: None, accept_browser_headers: bool
) -> None:
    """All routes check the actual remote address before reading or changing anything."""
    state = GbsStateMachine()
    state.note_poll("192.0.2.20")
    state.report_shot(duration_s=27, weight_g=36)
    before = vars(state).copy()
    callback = Mock()
    server = LocalGbsHttpServer(
        state,
        grinder_host="192.0.2.20",
        accept_browser_headers=accept_browser_headers,
        on_poll=callback,
        on_grind_result=callback,
        on_brew_start=callback,
    )
    async with TestClient(TestServer(server.build_app())) as client:
        for method, path in (
            ("GET", GBS_PATH_MACHINE),
            ("GET", GBS_PATH_MAKO),
            ("POST", GBS_PATH_BREWRATIO),
            ("POST", GBS_PATH_SCRIPTS_EXECUTE),
            ("GET", "/api/v2/other"),
        ):
            response = await client.request(
                method, path, headers={"X-Forwarded-For": "192.0.2.20"}
            )
            assert response.status == 403
            assert await response.text() == "Forbidden"
        response = await client.post(GBS_PATH_BREWRATIO, data=b"x" * 5000)
        assert response.status == 403
    assert vars(state) == before
    callback.assert_not_called()


@pytest.mark.parametrize("remote", [None, "", "grinder.example", "192.0.2.21"])
async def test_gbs_rejects_missing_or_unmatched_peer_without_reading(remote: str | None) -> None:
    """A missing or unrecognized socket address always fails closed."""
    server = LocalGbsHttpServer(GbsStateMachine(), grinder_host="192.0.2.20")
    request = Mock(remote=remote, read=AsyncMock())
    assert (await server._handle_request(request)).status == 403
    request.read.assert_not_awaited()


async def test_gbs_address_normalization_and_missing_configuration() -> None:
    """IPs are compared as addresses and a missing host never opens a socket."""
    server = LocalGbsHttpServer(GbsStateMachine(), grinder_host="192.0.2.20")
    assert await server._is_grinder("::ffff:192.0.2.20")
    server = LocalGbsHttpServer(GbsStateMachine(), grinder_host="[2001:db8::2]")
    assert await server._is_grinder("2001:0db8:0000:0000:0000:0000:0000:0002")
    assert not await server._is_grinder("2001:db8::3")
    server = LocalGbsHttpServer(GbsStateMachine(), grinder_host="")
    assert not await server.async_start()
    assert not server.running
    assert not await server._is_grinder("127.0.0.1")


async def test_gbs_hostname_refresh_and_resolution_failure() -> None:
    """Only current DNS answers count. Failed lookups stop access until DNS recovers."""
    server = LocalGbsHttpServer(GbsStateMachine(), grinder_host="grinder.example")
    loop = asyncio.get_running_loop()
    answers = [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.0.2.20", 0)),
        (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("2001:db8::2", 0, 0, 0)),
    ]
    with patch.object(loop, "getaddrinfo", new=AsyncMock(return_value=answers)) as lookup:
        assert await asyncio.gather(
            server._is_grinder("192.0.2.20"),
            server._is_grinder("2001:db8::2"),
            server._is_grinder("192.0.2.21"),
        ) == [True, True, False]
        lookup.assert_awaited_once_with("grinder.example", None, type=socket.SOCK_STREAM)
        server._resolve_after = 0
        lookup.side_effect = socket.gaierror("offline")
        assert not await server._is_grinder("192.0.2.20")
        assert not await server._is_grinder("2001:db8::2")
        assert lookup.await_count == 2
        server._resolve_after = 0
        lookup.side_effect = None
        lookup.return_value = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.0.2.21", 0))]
        assert await server._is_grinder("192.0.2.21")
        assert not await server._is_grinder("192.0.2.20")
