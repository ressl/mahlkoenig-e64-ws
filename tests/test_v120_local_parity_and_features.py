"""Comprehensive tests for Mahlkönig E64 WS v1.2.0 100% local parity & new features."""

from __future__ import annotations

import asyncio
import base64
from datetime import UTC, datetime, timedelta
import io
import json
import sqlite3
from typing import Any
from unittest.mock import AsyncMock, patch
import zipfile

import aiohttp
from aiohttp import web
from aiohttp.test_utils import TestServer
from aioresponses import aioresponses
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from homeassistant.config_entries import SOURCE_ZEROCONF
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.mahlkoenig_e64_ws.analytics import (
    extract_cloud_error_summary,
    extract_hardware_faults,
)
from custom_components.mahlkoenig_e64_ws.const import (
    CONF_DEVICE_NAME,
    CONF_ENABLE_CLOUD,
    CONF_ENABLE_GBS,
    CONF_ENABLE_LOCAL_DEV_CONTROL,
    CONF_ENABLE_LOCAL_WSS,
    CONF_GBS_BIND_HOST,
    CONF_GBS_PORT,
    CONF_LOCAL_CERTIFICATE,
    CONF_LOCAL_HOST,
    CONF_LOCAL_PASSWORD,
    CONF_LOCAL_VERIFY_SSL,
    CONF_LOCAL_WSS_LIVE_POLL,
    CONF_LOCAL_WSS_PORT,
    DOMAIN,
    LOCAL_DOWNLOAD_DATABASE_PATH,
    LOCAL_DOWNLOAD_LOGS_PATH,
    LOCAL_LOGIN_PATH,
    LOCAL_REBOOT_PATH,
    LOCAL_SCAN_WIFI_PATH,
    LOCAL_UPLOAD_SPLASH_PATH,
    LOCAL_VERSION_INFO_PATH,
    LOCAL_WIFI_INFO_PATH,
)
from custom_components.mahlkoenig_e64_ws.diagnostics import async_get_config_entry_diagnostics
from custom_components.mahlkoenig_e64_ws.gbs_server import GbsStateMachine
from custom_components.mahlkoenig_e64_ws.local_db import (
    LocalDatabaseError,
    parse_local_database_bytes,
    parse_machine_logs_zip,
)
from custom_components.mahlkoenig_e64_ws.local_wss import (
    E64WsLocalWssClient,
    LocalWssError,
    LocalWssSnapshot,
    parse_version_info_html,
    redact_secret,
)
from custom_components.mahlkoenig_e64_ws.services import (
    SERVICE_GET_LOCAL_DATABASE_SUMMARY,
    SERVICE_GET_LOCAL_MACHINE_LOGS,
    SERVICE_REBOOT,
    SERVICE_RESET_ESP,
    SERVICE_SEND_DEV_WSS_ACTION,
    SERVICE_SET_GBS_MACHINE_STATE,
    SERVICE_UPLOAD_SPLASH_SCREEN,
)

SAMPLE_VERSION_HTML = """
<table>
  <tr><td>FW VERSION</td><td>S/N</td><td></td></tr>
  <tr><td>V01.16 build #24 from 06.08.2026 (custom)</td><td>3BFC59</td><td></td></tr>
  <tr><td>BOARD REVISION</td><td></td><td></td></tr>
  <tr><td>HEM-HSG-HMI-P01\x00.300\x00 </td><td></td><td></td></tr>
  <tr><td colspan="3">RootFS Version</td></tr>
  <tr><td colspan="3">HEM-HSG.140-git-g273ab65 <br>Tue, 23 Jun 2026 11:02:11 +0000 custom</td></tr>
</table>
"""


def _gen_valid_cert(cn: str = "e64ws-local") -> str:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    now = dt_util.utcnow()
    subj = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])
    cert = (
        x509.CertificateBuilder()
        .subject_name(subj)
        .issuer_name(subj)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=365))
        .sign(key, hashes.SHA256())
    )
    return cert.public_bytes(serialization.Encoding.PEM).decode("ascii")


def _build_sample_sqlite_bytes(*, wal_header: bool = True, active_alert: bool = False) -> bytes:
    """Build a realistic in-memory E64 WS HsgSqlite.db payload matching stock firmware schema."""
    conn = sqlite3.connect(":memory:")
    cur = conn.cursor()
    cur.executescript(
        """
        CREATE TABLE settings (key TEXT PRIMARY KEY, value BLOB);
        CREATE TABLE recipe_modes (recipe_mode_id INT PRIMARY KEY, recipe_mode_name TEXT, description TEXT);
        CREATE TABLE recipe_icons (recipe_icon_id INT PRIMARY KEY, recipe_icon_name TEXT);
        CREATE TABLE recipe_types (recipe_type_id INT PRIMARY KEY, recipe_type_name TEXT);
        CREATE TABLE grind_trigger_modes (grind_trigger_id INT PRIMARY KEY, grind_trigger_name TEXT);
        CREATE TABLE recipe_data (
            recipe_data_id INTEGER PRIMARY KEY AUTOINCREMENT,
            recipe_uuid TEXT, recipe_mode_id INT, recipe_amount INT,
            recipe_type_id INT, recipe_icon_id INT, recipe_coarseness INT,
            recipe_brew_time INT, recipe_brew_weight INT
        );
        CREATE TABLE recipe_entries (
            recipe_index INT PRIMARY KEY, recipe_data_id INT,
            recipe_active INT, recipe_cpr_id INT, recipe_gbs_data BLOB
        );
        CREATE TABLE portafilters (
            portafilter_id INTEGER PRIMARY KEY AUTOINCREMENT,
            weight INT, weight_tolerance INT, recipe_index INT
        );
        CREATE TABLE grind_log (
            grind_id INTEGER PRIMARY KEY AUTOINCREMENT,
            grind_uuid TEXT, grind_date_time TEXT, recipe_index INT,
            recipe_data_id INT, recipe_cpr_id INT, grind_ddd INT,
            grind_duration INT, grind_duration_noload INT, grind_weight INT,
            grind_successfull INT, grind_trigger_id INT, recipe_gbs_enabled INT,
            grind_debug_data BLOB
        );
        CREATE TABLE alert_types (alert_type_id INT PRIMARY KEY, alert_type_name TEXT);
        CREATE TABLE alert_log (
            alert_id INTEGER PRIMARY KEY AUTOINCREMENT,
            alert_type_id INT, alert_uuid TEXT, alert_date_time TEXT,
            alert_details TEXT, alert_active INT, alert_related_id INT
        );
        CREATE TABLE event_types (event_type_id INT PRIMARY KEY, event_type_name TEXT);
        CREATE TABLE event_log (
            event_id INTEGER PRIMARY KEY AUTOINCREMENT,
            event_type_id INT, event_date_time TEXT, event_details TEXT
        );
        CREATE TABLE brew_events (
            brew_id INTEGER PRIMARY KEY AUTOINCREMENT,
            brew_uuid TEXT, brew_device_id TEXT, brew_group TEXT,
            brew_dose_index INT, brew_dose_type_id INT, brew_stop_target INT,
            brew_validity INT, brew_duration INT, brew_volume INT, brew_mass INT, grind_id INT
        );
        """
    )
    now_iso = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    cur.executemany(
        "INSERT INTO settings VALUES (?, ?)",
        [
            ("Grinding.SelectedRecipeIndex", "2"),
            ("Grinding.Portafilter.DetectionEnabled", "true"),
            ("Grinding.OvershootWeight", "425125"),
            ("Agsa.AgsaUponRecipeChange", "true"),
            ("Gbw.LastGbwCalibrationDate", "2026-08-18"),
            (
                "Gbs.State.EffectiveGrindSizePrediction",
                b'{"grindSizeUm":104.47,"version":1}',
            ),
            (
                "M2m.CoffeeMachinesConfig",
                '{"activeCm":"CoffeeMachines::CmXenia","manufacturer":"Xenia"}',
            ),
            ("Wifi.StaSsid", "SecretCoffeeLan"),
            ("Wifi.StaPassword", "SuperSecretWifiPass"),
            ("Role.Owner.LoginData", b"1$5000$hash$secret"),
            ("System.WelcomeName", "PrivateUser"),
            ("Cloud.ConnectionEnabled", "true"),
        ],
    )
    cur.executemany(
        "INSERT INTO recipe_modes VALUES (?, ?, ?)",
        [(1, "Manually", "Manual"), (2, "ByWeight", "GbW"), (3, "ByTime", "GbT")],
    )
    cur.executemany("INSERT INTO recipe_types VALUES (?, ?)", [(1, "SingleShot"), (2, "DoubleShot")])
    cur.executemany("INSERT INTO recipe_icons VALUES (?, ?)", [(5, "SingleCup"), (4, "DoublePortafilter")])
    cur.executemany(
        "INSERT INTO grind_trigger_modes VALUES (?, ?)",
        [(1, "StartButton"), (3, "PortafilterDetection")],
    )
    cur.executemany(
        "INSERT INTO recipe_data VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            (1, "ruuid-1", 2, 18000, 2, 4, 100, 24000, 38000),
            (2, "ruuid-2", 3, 7500, 1, 5, 110, 25000, 25000),
        ],
    )
    cur.executemany(
        "INSERT INTO recipe_entries VALUES (?, ?, ?, ?, ?)",
        [
            (1, 1, 1, 0, b'{"coursenessDeciMym":1020,"gbsMode":"StandardGbs","initializationValueMym":102}'),
            (2, 2, 1, 0, None),
            (3, 2, 0, 0, None),
        ],
    )
    cur.execute("INSERT INTO portafilters VALUES (1, 405000, 2000, 1)")
    cur.executemany(
        "INSERT INTO grind_log VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            (1, "uuid-old", "2026-11-20T08:00:00Z", 1, 1, 0, 980, 7200, 0, 18100, 1, 3, 1, None),
            (2, "uuid-today", now_iso, 1, 1, 0, 1050, 7561, 100, 17711, 1, 3, 1, None),
            (3, b"uuid-empty-ts", "", 1, 1, 0, 1045, 7400, 0, 18020, 1, 3, 1, None),
        ],
    )
    cur.executemany(
        "INSERT INTO alert_types VALUES (?, ?)",
        [(6, "AgsaTimeout"), (13, "WifiConnectionFailed")],
    )
    cur.executemany(
        "INSERT INTO alert_log VALUES (?, ?, ?, ?, ?, ?, ?)",
        [
            (1, 13, "au-1", now_iso, None, 1, None),
            (2, 13, "au-2", now_iso, None, 0, 1),
        ],
    )
    if active_alert:
        cur.execute("INSERT INTO alert_log VALUES (3, 6, 'au-3', ?, NULL, 1, NULL)", (now_iso,))
    cur.executemany("INSERT INTO event_types VALUES (?, ?)", [(8, "DiscUsageReset"), (12, "LoadcellCalibration")])
    cur.execute("INSERT INTO event_log VALUES (1, 12, '2026-08-18T10:00:00Z', NULL)")
    conn.commit()
    raw = bytearray(conn.serialize())
    conn.close()
    if wal_header and len(raw) >= 20:
        # Simulate real E64 WS WAL header bytes (2, 2)
        raw[18] = 2
        raw[19] = 2
    return bytes(raw)


def _build_sample_logs_zip() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "HemroHsgGrindLogs_SN3BFC59_20261208.csv",
            "grind_id,grind_uuid,grind_weight,grind_ddd\n45,uuid-45,17711,1050\n",
        )
        zf.writestr(
            "HemroHsgServiceLogs_SN3BFC59_20261208.csv",
            "event_id,event_type,event_date_time\n1,LoadcellCalibration,2026-08-18T10:00:00Z\n",
        )
    return buf.getvalue()


# ---------------------------------------------------------------------------
# 1. Pure Parsers: SQLite In-Memory WAL, Logs ZIP, Version HTML, Error & Faults
# ---------------------------------------------------------------------------


def test_parse_local_database_in_memory_wal_units_and_privacy() -> None:
    """Verify in-memory WAL deserialize, unit conversions, burr estimate, alerts & zero secret leaks."""
    raw = _build_sample_sqlite_bytes(wal_header=True, active_alert=False)
    snap = parse_local_database_bytes(raw)

    assert snap.total_grinds == 3
    assert snap.successful_grinds == 3
    assert snap.total_coffee_ground_g == 53.8
    assert snap.latest_grind_id == 3
    assert snap.selected_recipe_index == 2
    assert snap.gbs_predicted_um == 104.5
    assert snap.last_gbw_calibration_date == "2026-08-18"
    assert snap.overshoot_weight_g == 0.425
    assert snap.portafilter_detection_enabled is True
    assert snap.agsa_upon_recipe_change is True
    assert snap.m2m_active_machine == "Xenia"

    # Burr wear estimate (250 h = 900_000 s)
    assert snap.disc_usage_s > 22.0
    assert snap.disc_health_pct is not None and 99.9 <= snap.disc_health_pct <= 100.0

    # Recipes including vendor typo `coursenessDeciMym`
    assert len(snap.recipes) == 3
    assert snap.recipes[0]["gbs_target_um"] == 102.0
    assert snap.recipes[0]["gbs_init_um"] == 102.0
    assert snap.recipes[0]["gbs_mode"] == "StandardGbs"
    assert snap.recipes[0]["dose_target_g"] == 18.0
    assert snap.recipes[0]["brew_weight_target_g"] == 38.0
    assert snap.recipes[1]["grind_time_target_s"] == 7.5

    # Latest grind ordered by grind_id DESC (even with empty grind_date_time)
    assert snap.recent_grinds[0]["grind_id"] == 3
    assert snap.recent_grinds[0]["grind_setting_um"] == 104.5
    assert snap.recent_grinds[0]["dose_g"] == 18.0
    assert snap.grinds_today == 1  # uuid-today has today's timestamp

    # Alert log: alert 1 was cleared by alert 2 -> 0 active!
    assert snap.active_alerts == []

    # Active alert check
    snap_active = parse_local_database_bytes(_build_sample_sqlite_bytes(active_alert=True))
    assert len(snap_active.active_alerts) == 1
    assert snap_active.active_alerts[0]["alert_type"] == "AgsaTimeout"

    # Privacy: sensitive settings NEVER enter safe_settings, while SSID stays internal-only
    assert snap.connected_wifi_ssid == "SecretCoffeeLan"
    safe_str = json.dumps(snap.safe_settings)
    for forbidden in ("SuperSecretWifiPass", "SecretCoffeeLan", "hash$secret", "PrivateUser"):
        assert forbidden not in safe_str

    with pytest.raises(LocalDatabaseError):
        parse_local_database_bytes(b"not sqlite")


def test_parse_machine_logs_zip_version_html_cloud_errors_and_hardware_faults() -> None:
    """Verify CSV ZIP parser, /includeVersionInfo.php parser, Cloud ERROR_RAISE fix & NTC2 filter."""
    logs = parse_machine_logs_zip(_build_sample_logs_zip())
    assert len(logs["grind_logs"]) == 1
    assert logs["grind_logs"][0]["grind_weight"] == "17711"
    assert len(logs["service_logs"]) == 1
    assert logs["service_logs"][0]["event_type"] == "LoadcellCalibration"

    with pytest.raises(LocalDatabaseError):
        parse_machine_logs_zip(b"not a zip")

    vinfo = parse_version_info_html(SAMPLE_VERSION_HTML)
    assert vinfo["board_serial"] == "3BFC59"
    assert vinfo["hmi_sw_version"] == "V01.16-24"
    assert vinfo["bundle_version"] == "1.16.24"
    assert vinfo["version_int"] == "10160024"
    assert vinfo["board_revision"] == "HEM-HSG-HMI-P01.300"
    assert vinfo["rootfs_type"] == "custom"

    # Cloud ERROR_RAISE bugfix: uses translation.header / payload.errorType and pairs ERROR_CLEAR
    cnt, text = extract_cloud_error_summary(
        [
            {
                "eventUuid": "e2",
                "name": "ERROR_CLEAR",
                "payload": {"relatedEventUuid": "e1"},
            },
            {
                "eventUuid": "e1",
                "name": "ERROR_RAISE",
                "payload": {"errorType": "WifiConnectionFailed"},
                "translation": {"header": "WiFi connection failed"},
            },
        ]
    )
    assert cnt == 0
    assert text == "WiFi connection failed"

    # Hardware faults MUST ignore E64 WS normal ntc2Failed=True & cpuTempDegC=-90.44
    normal_state = {
        "data": {
            "ntc2Failed": True,
            "ntc2TempDegC": -999,
            "overheatNtc2": False,
            "cpuTempDegC": -90.44,
            "ddSensorFailed": False,
            "ntc1Failed": False,
            "espAlive": True,
            "agsaStatus": "Normal",
            "grindFailure": "None",
        }
    }
    assert extract_hardware_faults(normal_state) == []
    fault_state = {"data": {**normal_state["data"], "fan1Failed": True, "agsaStatus": "Blocked"}}
    assert extract_hardware_faults(fault_state) == ["fan1_failed", "agsa_blocked"]


# ---------------------------------------------------------------------------
# 2. Local HTTPS REST Client, Explicit PHPSESSID Cookie, Stock & Dev WSS Safety
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_local_rest_endpoints_cookie_handling_and_dev_safety_guards() -> None:
    """Verify PHPSESSID extraction, POST REST endpoints, cookie redaction & dev safety bounds."""
    assert "PHPSESSID=<redacted>" in redact_secret("Cookie: PHPSESSID=abc123xyz")

    db_bytes = _build_sample_sqlite_bytes()
    logs_zip = _build_sample_logs_zip()
    png_bytes = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32

    with aioresponses() as mocked:
        mocked.post(
            f"https://192.168.1.50{LOCAL_LOGIN_PATH}",
            status=200,
            headers={
                "Authorization": "Bearer jwt-tok-1",
                "Set-Cookie": "PHPSESSID=php-sid-999; path=/; HttpOnly",
            },
            payload={"success": True, "errorCode": 0},
        )
        mocked.get(
            f"https://192.168.1.50{LOCAL_VERSION_INFO_PATH}",
            status=200,
            body=SAMPLE_VERSION_HTML,
        )
        mocked.post(
            f"https://192.168.1.50{LOCAL_DOWNLOAD_DATABASE_PATH}",
            status=200,
            body=db_bytes,
        )
        mocked.post(
            f"https://192.168.1.50{LOCAL_DOWNLOAD_LOGS_PATH}",
            status=200,
            body=logs_zip,
        )
        mocked.post(
            f"https://192.168.1.50{LOCAL_WIFI_INFO_PATH}",
            status=200,
            payload={
                "success": True,
                "data": {
                    "hostname": "hemro_hsg_3BFC59",
                    "mode": "Station",
                    "staIp": "192.168.1.50",
                    "staMacAddress": "04:b2:47:8a:70:9c",
                },
            },
        )
        mocked.post(
            f"https://192.168.1.50{LOCAL_SCAN_WIFI_PATH}",
            status=200,
            payload={
                "success": True,
                "data": [{"ssid": "SecretCoffeeLan", "channel": 6, "rssi": -54}],
            },
        )
        mocked.post(
            f"https://192.168.1.50{LOCAL_REBOOT_PATH}",
            status=200,
            payload={"success": True, "errorCode": 0},
        )
        mocked.post(
            f"https://192.168.1.50{LOCAL_UPLOAD_SPLASH_PATH}",
            status=200,
            payload={"error": False, "upload_done": True},
        )

        async with aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar()) as session:
            client = E64WsLocalWssClient(
                session, "192.168.1.50", "OwnerPass1", verify_ssl=True, dev_control_enabled=False
            )
            vinfo = await client.async_get_version_info()
            assert vinfo["board_serial"] == "3BFC59"

            got_db = await client.async_download_database()
            assert got_db == db_bytes
            assert client._session_cookie == "php-sid-999"

            got_logs = await client.async_download_machine_logs()
            assert got_logs == logs_zip

            wifi = await client.async_get_wifi_info()
            assert wifi["staMacAddress"] == "04:b2:47:8a:70:9c"

            nets = await client.async_scan_wifi()
            assert nets[0]["rssi"] == -54

            reb = await client.async_reboot()
            assert reb["success"] is True

            up = await client.async_upload_splash_screen(png_bytes)
            assert up["upload_done"] is True

            # Reject invalid splash image magic
            with pytest.raises(ValueError):
                await client.async_upload_splash_screen(b"NOT_AN_IMAGE")

            # Developer actions strictly refused when dev_control_enabled=False
            with pytest.raises(LocalWssError):
                await client.async_send_dev_grinder_action("StopAgsa")

            # Even when dev_control_enabled=True, unsafe burr target (<50 µm) is hard-blocked!
            client.dev_control_enabled = True
            with pytest.raises(ValueError):
                await client.async_set_target_burr_um(25.0)
            with pytest.raises(ValueError):
                await client.async_send_dev_grinder_action(
                    "SetAgsaTargetDdValue", {"targetDdValue": 100}
                )


@pytest.mark.asyncio
async def test_persistent_wss_stream_and_esp_reset_over_websocket(
    monkeypatch: pytest.MonkeyPatch, socket_enabled: None
) -> None:
    """Verify persistent WSS stream handles ping/pong, config, live state & stock EspReset."""
    received_actions: list[dict[str, Any]] = []

    async def ws_handler(request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        await ws.send_json({"ping": True})
        async for msg in ws:
            if msg.type != aiohttp.WSMsgType.TEXT:
                continue
            data = msg.json()
            if data.get("pong") is True:
                continue
            cmd = data.get("type")
            mid = data.get("msgId")
            if cmd == "RequestNachineInfo":
                await ws.send_json({"type": "RequestNachineInfoResult", "msgId": mid, "data": {"grinderType": "E64 WS"}})
            elif cmd == "RequestDriverConfig":
                await ws.send_json({"type": "RequestDriverConfigResult", "msgId": mid, "data": {"grinderSn": "28L0011143", "gbsAlgorithm": "GbS3"}})
            elif cmd == "RequestDriverState":
                await ws.send_json(
                    {
                        "type": "RequestDriverStateResult",
                        "msgId": mid,
                        "data": {"ddValueDum": 1098, "grindState": "Idle", "grindCurrentWeightGr": 0.4},
                    }
                )
            elif cmd == "GrinderAction":
                received_actions.append(data["data"])
                await ws.send_json({"type": "GrinderActionResult", "msgId": mid, "data": {"ok": True}})
        return ws

    app = web.Application()
    app.router.add_get("/", ws_handler)

    async with TestServer(app) as server, aiohttp.ClientSession() as session:
        client = E64WsLocalWssClient(
            session, server.host, "owner-pass", wss_port=server.port, dev_control_enabled=True
        )
        client._token = "tok-123"
        client._token_ts = 1e12

        orig_ws = session.ws_connect
        monkeypatch.setattr(
            session,
            "ws_connect",
            lambda url, **kw: orig_ws(url.replace("wss://", "ws://"), **kw),
        )

        # Stock EspReset works
        esp_res = await client.async_reset_esp()
        assert esp_res["data"]["ok"] is True
        assert received_actions[-1] == {"actionType": "EspReset"}

        # Safe dev burr move converts 102.0 µm -> 1020 deci-µm
        await client.async_set_target_burr_um(102.0)
        assert received_actions[-1] == {"actionType": "SetAgsaTargetDdValue", "targetDdValue": 1020}

        # Persistent stream yields snapshots and stops cleanly on stop_event
        stop = asyncio.Event()
        updates: list[LocalWssSnapshot] = []

        def on_upd(snap: LocalWssSnapshot) -> None:
            updates.append(snap)
            if len(updates) >= 2:
                stop.set()

        await client.async_stream_driver_state(
            on_upd, idle_interval_s=0.05, active_interval_s=0.05, stop_event=stop
        )
        assert len(updates) >= 2
        assert updates[0].stream_active is True
        assert updates[0].live_dd_um == 109.8
        assert updates[0].driver_config["data"]["grinderSn"] == "28L0011143"


# ---------------------------------------------------------------------------
# 3. 100% Local-Only End-to-End HA Integration + Services + WS API + Privacy
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_local_only_full_parity_entities_services_ws_and_privacy(
    hass: HomeAssistant,
    hass_ws_client: Any,
) -> None:
    """Verify 100% Local-Only setup (zero Cloud!) exposes full telemetry, recipes, history & services."""
    cert = _gen_valid_cert()
    db_bytes = _build_sample_sqlite_bytes()
    logs_zip = _build_sample_logs_zip()
    png_b64 = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"\x00" * 16).decode("ascii")

    wss_snap = LocalWssSnapshot(
        connected=True,
        live_dd_um=109.8,
        driver_state={
            "type": "RequestDriverStateResult",
            "data": {
                "ddValueDum": 1098,
                "ntc1TempDegC": 34.23,
                "ntc2Failed": True,
                "ntc2TempDegC": -999,
                "overheatNtc1": False,
                "grindCurrentWeightGr": 0.4,
                "grindStartWeightGr": 407.2,
                "grindFinalWeightGr": 424.9,
                "grindResultWeightGr": 17.711,
                "grindTargetWeightGr": 18,
                "motorRunTimeMs": 7561,
                "grindState": "Idle",
                "gbsState": "Idle",
                "grindFailure": "None",
                "agsaStatus": "Normal",
                "agsaHallSensorCounts": 216,
                "overshootWeightGr": 0.425,
                "espAlive": True,
                "espUpdateRequired": False,
                "espVersionNo": "01.11",
                "fan1TachoRpm": 0,
                "fan2TachoRpm": 0,
            },
        },
        driver_config={"data": {"grinderSn": "28L0011143", "gbsAlgorithm": "GbS3"}},
        machine_info={"data": {"grinderType": "E64 WS"}},
    )

    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="3BFC59",
        title="Local E64 WS",
        data={
            CONF_DEVICE_NAME: "Local E64 WS",
            CONF_ENABLE_CLOUD: False,
            CONF_ENABLE_GBS: True,
            CONF_GBS_BIND_HOST: "127.0.0.1",
            CONF_GBS_PORT: 0,
            CONF_ENABLE_LOCAL_WSS: True,
            CONF_LOCAL_HOST: "192.168.1.50",
            CONF_LOCAL_WSS_PORT: 9997,
            CONF_LOCAL_PASSWORD: "OwnerPassword1",
            CONF_LOCAL_CERTIFICATE: cert,
            CONF_LOCAL_VERIFY_SSL: True,
        },
        options={
            CONF_LOCAL_WSS_LIVE_POLL: 0,  # disable background stream in offline unit test
            CONF_ENABLE_LOCAL_DEV_CONTROL: False,
        },
    )
    entry.add_to_hass(hass)

    with (
        patch(
            "custom_components.mahlkoenig_e64_ws.local_wss.E64WsLocalWssClient.async_fetch_snapshot",
            new=AsyncMock(return_value=wss_snap),
        ),
        patch(
            "custom_components.mahlkoenig_e64_ws.local_wss.E64WsLocalWssClient.async_download_database",
            new=AsyncMock(return_value=db_bytes),
        ),
        patch(
            "custom_components.mahlkoenig_e64_ws.local_wss.E64WsLocalWssClient.async_download_machine_logs",
            new=AsyncMock(return_value=logs_zip),
        ),
        patch(
            "custom_components.mahlkoenig_e64_ws.local_wss.E64WsLocalWssClient.async_get_version_info",
            new=AsyncMock(return_value=parse_version_info_html(SAMPLE_VERSION_HTML)),
        ),
        patch(
            "custom_components.mahlkoenig_e64_ws.local_wss.E64WsLocalWssClient.async_get_fw_update_state",
            new=AsyncMock(return_value={"state": "IDLE", "progress": "0%"}),
        ),
        patch(
            "custom_components.mahlkoenig_e64_ws.local_wss.E64WsLocalWssClient.async_get_wifi_info",
            new=AsyncMock(
                return_value={
                    "hostname": "hemro_hsg_3BFC59",
                    "mode": "Station",
                    "staIp": "192.168.1.50",
                    "staMacAddress": "04:b2:47:8a:70:9c",
                }
            ),
        ),
        patch(
            "custom_components.mahlkoenig_e64_ws.local_wss.E64WsLocalWssClient.async_scan_wifi",
            new=AsyncMock(return_value=[{"ssid": "SecretCoffeeLan", "channel": 6, "rssi": -53}]),
        ),
        patch(
            "custom_components.mahlkoenig_e64_ws.local_wss.E64WsLocalWssClient.async_reboot",
            new=AsyncMock(return_value={"success": True}),
        ),
        patch(
            "custom_components.mahlkoenig_e64_ws.local_wss.E64WsLocalWssClient.async_reset_esp",
            new=AsyncMock(return_value={"type": "GrinderActionResult", "data": {"ok": True}}),
        ),
        patch(
            "custom_components.mahlkoenig_e64_ws.local_wss.E64WsLocalWssClient.async_upload_splash_screen",
            new=AsyncMock(return_value={"error": False, "upload_done": True}),
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        # Full local parity sensors (ZERO Cloud enabled!)
        assert hass.states.get("sensor.local_e64_ws_grind_setting").state == "109.8"
        assert hass.states.get("sensor.local_e64_ws_dose_weight").state == "18.0"
        assert hass.states.get("sensor.local_e64_ws_total_grinds").state == "3"
        assert hass.states.get("sensor.local_e64_ws_total_coffee_ground").state == "0.054"
        assert hass.states.get("sensor.local_e64_ws_grinds_today").state == "1"
        assert hass.states.get("sensor.local_e64_ws_gbs_predicted_grind_setting").state == "104.5"
        assert hass.states.get("sensor.local_e64_ws_agsa_motor_status").state == "Normal"
        assert hass.states.get("sensor.local_e64_ws_local_gbs_state") is None  # disabled by default
        assert hass.states.get("sensor.local_e64_ws_last_grind_failure").state == "None"
        assert hass.states.get("sensor.local_e64_ws_wi_fi_signal_strength").state == "-53"
        assert hass.states.get("sensor.local_e64_ws_last_load_cell_calibration").state == "2026-08-18"
        assert hass.states.get("sensor.local_e64_ws_active_errors").state == "0"
        assert hass.states.get("binary_sensor.local_e64_ws_active_error").state == "off"
        assert hass.states.get("binary_sensor.local_e64_ws_hardware_fault").state == "off"
        assert hass.states.get("binary_sensor.local_e64_ws_overheat_warning").state == "off"
        assert hass.states.get("binary_sensor.local_e64_ws_portafilter_detection_enabled").state == "on"
        assert hass.states.get("sensor.local_e64_ws_local_active_recipes").state == "2"

        # Local burr health estimate works without Cloud
        burr = hass.states.get("sensor.local_e64_ws_burr_health")
        assert burr is not None
        assert float(burr.state) >= 99.9
        assert burr.attributes["source"] == "local_db_estimate"

        # Device Registry enriched locally from /includeVersionInfo.php, RequestDriverConfig & Wi-Fi MAC
        dev_reg = dr.async_get(hass)
        dev = dev_reg.async_get_device(identifiers={(DOMAIN, entry.entry_id)})
        assert dev is not None
        assert dev.serial_number == "28L0011143"
        assert dev.hw_version == "HEM-HSG-HMI-P01.300"
        assert dev.sw_version == "1.16.24"
        assert ("mac", "04:b2:47:8a:70:9c") in dev.connections

        # Local recipe select & GbS status select + target temp number
        assert hass.states.get("select.local_e64_ws_local_grinder_recipe") is not None
        assert hass.states.get("select.local_e64_ws_gbs_emulated_machine_status").state == "on"
        await hass.services.async_call(
            "select",
            "select_option",
            {"entity_id": "select.local_e64_ws_gbs_emulated_machine_status", "option": "eco"},
            blocking=True,
        )
        assert hass.states.get("select.local_e64_ws_gbs_emulated_machine_status").state == "eco"

        # GbS flowrate_ml_s via service
        await hass.services.async_call(
            DOMAIN,
            SERVICE_SET_GBS_MACHINE_STATE,
            {"flowrate_ml_s": 16.5},
            blocking=True,
        )
        assert entry.runtime_data.gbs_machine.mako_payload()["PU_SENS_FLOW_METER_FLOWRATE"] == 16.5

        # New local services work cleanly
        db_sum = await hass.services.async_call(
            DOMAIN,
            SERVICE_GET_LOCAL_DATABASE_SUMMARY,
            {"refresh": True},
            blocking=True,
            return_response=True,
        )
        assert db_sum["totals"]["total_grinds"] == 3
        assert len(db_sum["recipes"]) == 3
        assert len(db_sum["portafilters"]) == 1

        logs_resp = await hass.services.async_call(
            DOMAIN,
            SERVICE_GET_LOCAL_MACHINE_LOGS,
            {"limit": 10},
            blocking=True,
            return_response=True,
        )
        assert len(logs_resp["grind_logs"]) == 1

        reb_resp = await hass.services.async_call(
            DOMAIN, SERVICE_REBOOT, {}, blocking=True, return_response=True
        )
        assert reb_resp["result"]["success"] is True

        esp_resp = await hass.services.async_call(
            DOMAIN, SERVICE_RESET_ESP, {}, blocking=True, return_response=True
        )
        assert esp_resp["response"]["data"]["ok"] is True

        splash_resp = await hass.services.async_call(
            DOMAIN,
            SERVICE_UPLOAD_SPLASH_SCREEN,
            {"image_base64": png_b64, "filename": "bar.png"},
            blocking=True,
            return_response=True,
        )
        assert splash_resp["result"]["upload_done"] is True

        # Opt-in dev action refused when enable_local_dev_control=False
        with pytest.raises(HomeAssistantError):
            await hass.services.async_call(
                DOMAIN,
                SERVICE_SEND_DEV_WSS_ACTION,
                {"action_type": "SetAgsaTargetDdValue", "target_um": 102.0},
                blocking=True,
            )

        # WebSocket API delivers 100% local motor_temperature, history & local recipes!
        ws_client = await hass_ws_client(hass)
        await ws_client.send_json({"id": 1, "type": f"{DOMAIN}/get_overview"})
        ov = (await ws_client.receive_json())["result"]
        assert ov["health"]["motor_temperature"] == 34.2
        assert ov["health"]["disc_health_source"] == "local_db_estimate"
        assert ov["local_wss"]["wifi_rssi_dbm"] == -53
        assert ov["stats"]["total_grinds"] == 3

        await ws_client.send_json({"id": 2, "type": f"{DOMAIN}/get_grind_history", "limit": 10})
        hist = (await ws_client.receive_json())["result"]
        assert hist["source"] == "local_db"
        assert len(hist["items"]) == 3

        await ws_client.send_json({"id": 3, "type": f"{DOMAIN}/get_recipes"})
        recs = (await ws_client.receive_json())["result"]
        assert len(recs["local_recipes"]) == 3
        assert len(recs["portafilters"]) == 1

        # Strict diagnostics allowlist: zero SSID, password, MAC, IP, S/N, or PII leaks!
        diag = await async_get_config_entry_diagnostics(hass, entry)
        diag_str = json.dumps(diag)
        for forbidden in (
            "OwnerPassword1",
            "SecretCoffeeLan",
            "SuperSecretWifiPass",
            "28L0011143",
            "3BFC59",
            "192.168.1.50",
            "04:b2:47:8a:70:9c",
            "PrivateUser",
        ):
            assert forbidden not in diag_str, f"Diagnostics leaked {forbidden}"
        assert diag["firmware"]["board_revision"] == "HEM-HSG-HMI-P01.300"
        assert diag["firmware"]["rootfs_type"] == "custom"
        assert diag["telemetry_summary"]["local_wifi_rssi_dbm"] == -53

        assert await hass.config_entries.async_unload(entry.entry_id)


# ---------------------------------------------------------------------------
# 4. Zeroconf / mDNS Auto-Discovery & GbS Flowrate
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_zeroconf_discovery_and_gbs_flowrate(hass: HomeAssistant) -> None:
    """Verify Zeroconf discovers HemroHsg-* E64 WS and routes into TLS TOFU flow."""
    info = ZeroconfServiceInfo(
        ip_address="192.168.1.77",
        ip_addresses=["192.168.1.77"],
        hostname="hemro_hsg_3BFC59.local.",
        name="Mahlkoenig grinder E64 WS (HSG) family (hemro_hsg_3BFC59)._https._tcp.local.",
        port=443,
        type="_https._tcp.local.",
        properties={"grindername": "HemroHsg-3BFC59", "serialno": "3BFC59"},
    )
    res = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_ZEROCONF}, data=info
    )
    assert res["type"] is FlowResultType.FORM
    assert res["step_id"] == "zeroconf_confirm"
    assert res["description_placeholders"]["host"] == "192.168.1.77"
    assert res["description_placeholders"]["serial"] == "3BFC59"

    # Confirming with Cloud=False, GbS=False routes directly to local_wss prefilled with host!
    res2 = await hass.config_entries.flow.async_configure(
        res["flow_id"],
        {CONF_DEVICE_NAME: "Coffee Bar E64 WS", CONF_ENABLE_GBS: False, CONF_ENABLE_CLOUD: False},
    )
    assert res2["type"] is FlowResultType.FORM
    assert res2["step_id"] == "local_wss"

    # GbS mako_payload includes PU_SENS_FLOW_METER_FLOWRATE
    sm = GbsStateMachine()
    assert sm.mako_payload()["PU_SENS_FLOW_METER_FLOWRATE"] == 0.0
    sm.set_flowrate(18.2)
    assert sm.mako_payload()["PU_SENS_FLOW_METER_FLOWRATE"] == 18.2
