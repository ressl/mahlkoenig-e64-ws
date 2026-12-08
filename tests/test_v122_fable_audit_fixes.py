"""Regression tests verifying every CRITICAL, HIGH & MEDIUM finding from the Fable 5.2 audit."""

from __future__ import annotations

import asyncio
import base64
from datetime import UTC, datetime, timedelta
import io
import sqlite3
import time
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
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import HomeAssistantError, Unauthorized
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry, MockUser

from custom_components.mahlkoenig_e64_ws.const import (
    CONF_DEVICE_NAME,
    CONF_DEVICE_SERIAL,
    CONF_ENABLE_CLOUD,
    CONF_ENABLE_GBS,
    CONF_ENABLE_LOCAL_DEV_CONTROL,
    CONF_ENABLE_LOCAL_WSS,
    CONF_LOCAL_CERTIFICATE,
    CONF_LOCAL_HOST,
    CONF_LOCAL_PASSWORD,
    CONF_LOCAL_VERIFY_SSL,
    CONF_LOCAL_WSS_LIVE_POLL,
    CONF_LOCAL_WSS_PORT,
    DOMAIN,
    LOCAL_LOGIN_PATH,
    LOCAL_UPLOAD_SPLASH_PATH,
)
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
    sanitize_local_host,
)
from custom_components.mahlkoenig_e64_ws.services import (
    SERVICE_GET_LOCAL_DATABASE_SUMMARY,
    SERVICE_GET_LOCAL_MACHINE_LOGS,
    SERVICE_QUERY_LOCAL_WSS,
    SERVICE_REBOOT,
    SERVICE_REPORT_SHOT,
    SERVICE_RESET_ESP,
    SERVICE_SEND_DEV_WSS_ACTION,
    SERVICE_UPLOAD_SPLASH_SCREEN,
)
from custom_components.mahlkoenig_e64_ws.tls import (
    FetchedCertificate,
    format_certificate_list,
    parse_certificate_info,
)


def _gen_cert(*, cn: str = "e64ws-local", ou: str | None = None) -> str:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    now = dt_util.utcnow()
    attrs = [x509.NameAttribute(NameOID.COMMON_NAME, cn)]
    if ou:
        attrs.append(x509.NameAttribute(NameOID.ORGANIZATIONAL_UNIT_NAME, ou))
    subj = x509.Name(attrs)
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


def _build_edge_case_sqlite(
    *,
    num_extra_alerts: int = 0,
    with_disc_reset_and_untimestamped: bool = False,
    full_wear_250h: bool = False,
    with_invalid_utf8_and_bad_alert_active: bool = False,
) -> bytes:
    conn = sqlite3.connect(":memory:")
    cur = conn.cursor()
    cur.executescript(
        """
        CREATE TABLE settings (key TEXT PRIMARY KEY, value BLOB);
        CREATE TABLE recipe_modes (recipe_mode_id INT PRIMARY KEY, recipe_mode_name TEXT);
        CREATE TABLE recipe_types (recipe_type_id INT PRIMARY KEY, recipe_type_name TEXT);
        CREATE TABLE recipe_icons (recipe_icon_id INT PRIMARY KEY, recipe_icon_name TEXT);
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
        CREATE TABLE grind_log (
            grind_id INTEGER PRIMARY KEY AUTOINCREMENT,
            grind_uuid BLOB, grind_date_time TEXT, recipe_index INT,
            recipe_data_id INT, recipe_cpr_id INT, grind_ddd INT,
            grind_duration INT, grind_duration_noload INT, grind_weight INT,
            grind_successfull INT, grind_trigger_id INT, recipe_gbs_enabled INT,
            grind_debug_data BLOB
        );
        CREATE TABLE alert_types (alert_type_id INT PRIMARY KEY, alert_type_name TEXT);
        CREATE TABLE alert_log (
            alert_id INTEGER PRIMARY KEY AUTOINCREMENT,
            alert_type_id INT, alert_uuid BLOB, alert_date_time TEXT,
            alert_details TEXT, alert_active TEXT, alert_related_id INT
        );
        CREATE TABLE event_types (event_type_id INT PRIMARY KEY, event_type_name TEXT);
        CREATE TABLE event_log (
            event_id INTEGER PRIMARY KEY AUTOINCREMENT,
            event_type_id INT, event_date_time TEXT, event_details TEXT
        );
        """
    )
    cur.executemany(
        "INSERT INTO settings VALUES (?, ?)",
        [
            ("Grinding.SelectedRecipeIndex", "1"),
            ("Cloud.ConnectionEnabled", "true"),
            ("User.Email", "hidden@example.com"),
            ("Cloud.AuthHash", "hash-secret"),
            ("Device.MacAddress", "aa:bb:cc:dd:ee:ff"),
            ("UnknownFutureSecretField", "do-not-expose"),
        ],
    )
    cur.execute("INSERT INTO recipe_modes VALUES (2, 'ByWeight')")
    cur.execute("INSERT INTO recipe_types VALUES (1, 'SingleShot')")
    cur.execute("INSERT INTO recipe_icons VALUES (5, 'SingleCup')")
    cur.execute("INSERT INTO grind_trigger_modes VALUES (3, 'PortafilterDetection')")
    cur.execute("INSERT INTO recipe_data VALUES (1, 'ru1', 2, 18000, 1, 5, 100, 24000, 38000)")
    cur.execute("INSERT INTO recipe_entries VALUES (1, 1, 1, 0, NULL)")

    now_iso = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    if full_wear_250h:
        # 260 hours of grinding (> 250 h lifetime => 0.0% burr health)
        cur.execute(
            "INSERT INTO grind_log VALUES (1, ?, ?, 1, 1, 0, 1000, ?, 0, 18000, 1, 3, 1, NULL)",
            (b"u-wear", now_iso, 260 * 3600 * 1000),
        )
    elif with_disc_reset_and_untimestamped:
        # Custom event_type_id=99 named DiscUsageReset (tests JOIN by name!)
        cur.execute("INSERT INTO event_types VALUES (99, 'DiscUsageReset')")
        cur.execute("INSERT INTO event_log VALUES (1, 99, '2026-12-01T12:00:00Z', NULL)")
        cur.executemany(
            "INSERT INTO grind_log VALUES (?, ?, ?, 1, 1, 0, 1000, ?, 0, 18000, 1, 3, 1, NULL)",
            [
                # Pre-reset (50 s) -> MUST be excluded
                (1, b"u-pre", "2026-11-30T10:00:00Z", 50_000),
                # Post-reset timestamped (10 s) -> included
                (2, b"u-post1", "2026-12-02T10:00:00Z", 10_000),
                # Post-reset UNTIMESTAMPED (20 s) -> MUST be included (total 30.0 s)
                (3, b"u-post2", "", 20_000),
            ],
        )
    else:
        cur.execute(
            "INSERT INTO grind_log VALUES (1, ?, ?, 1, 1, 0, 1000, 7500, 0, 18000, 1, 3, 1, NULL)",
            (b"u-basic", now_iso),
        )

    cur.executemany("INSERT INTO alert_types VALUES (?, ?)", [(6, "AgsaTimeout"), (13, "WifiConnectionFailed")])
    if num_extra_alerts > 0:
        # Row 1: active AgsaTimeout, followed by >50 cleared Wifi alerts (H5)
        cur.execute("INSERT INTO alert_log VALUES (1, 6, ?, ?, 'motor stall', '1', NULL)", (b"a-1", now_iso))
        for idx in range(num_extra_alerts):
            cur.execute(
                "INSERT INTO alert_log VALUES (?, 13, ?, ?, NULL, '0', 1)",
                (2 + idx, f"a-{2 + idx}".encode(), now_iso),
            )
    if with_invalid_utf8_and_bad_alert_active:
        cur.execute(
            "INSERT INTO alert_log VALUES (10, 6, ?, ?, ?, 'not-an-int', NULL)",
            (b"bad-utf8", now_iso, b"\xff\xfeinvalid-utf8"),
        )

    conn.commit()
    raw = bytes(conn.serialize())
    conn.close()
    return raw


@pytest.mark.asyncio
async def test_c1_dev_action_bypass_via_extra_data_blocked() -> None:
    """C1: extra_data cannot override actionType or inject reserved keys to bypass 50-1200 µm bounds."""
    async with aiohttp.ClientSession() as session:
        client = E64WsLocalWssClient(
            session, "192.168.1.50", "owner-pw", dev_control_enabled=True
        )
        # Attempt to smuggle SetAgsaTargetDdValue with targetDdValue=0 inside Stop's data dict
        with pytest.raises(ValueError, match="Reserved or invalid"):
            await client.async_send_dev_grinder_action(
                "Stop", {"actionType": "SetAgsaTargetDdValue", "targetDdValue": 0}
            )
        # Case-insensitive reserved keys also rejected
        with pytest.raises(ValueError, match="Reserved or invalid"):
            await client.async_send_dev_grinder_action("Stop", {"ACTIONTYPE": "FactoryReset"})
        with pytest.raises(ValueError, match="Reserved or invalid"):
            await client.async_send_dev_grinder_action("Stop", {"msgId": 999})
        with pytest.raises(ValueError, match="Reserved or invalid"):
            await client.async_send_dev_grinder_action("Stop", {"type": "Other"})


@pytest.mark.asyncio
async def test_h3_non_idempotent_grinder_action_never_retried_after_send(
    monkeypatch: pytest.MonkeyPatch, socket_enabled: None
) -> None:
    """H3: Close after sending a GrinderAction must NEVER re-send the action a second time."""
    received_actions: list[str] = []

    async def ws_handler(request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        async for msg in ws:
            if msg.type == aiohttp.WSMsgType.TEXT:
                data = msg.json()
                if data.get("type") == "GrinderAction":
                    act = data["data"]["actionType"]
                    received_actions.append(act)
                    # Close immediately after receiving frame (simulates crash / EspReset drop)
                    await ws.close()
                    break
        return ws

    app = web.Application()
    app.router.add_get("/", ws_handler)
    server = TestServer(app)
    await server.start_server()
    try:
        async with aiohttp.ClientSession() as session:
            client = E64WsLocalWssClient(
                session, "127.0.0.1", "owner-pw", wss_port=server.port, dev_control_enabled=True
            )
            client._token = "tok-once"
            client._token_ts = time.monotonic()

            orig_ws_connect = session.ws_connect

            def _plain_ws(url: str, **kwargs: Any) -> Any:
                kwargs.pop("ssl", None)
                return orig_ws_connect(url.replace("wss://", "ws://", 1), **kwargs)

            monkeypatch.setattr(session, "ws_connect", _plain_ws)

            # Non-idempotent dev action: raises LocalWssError after close, sent ONLY ONCE
            with pytest.raises(LocalWssError, match="not retrying"):
                await client.async_send_dev_grinder_action("StartGrindManual")
            assert received_actions == ["StartGrindManual"]

            # EspReset: treats post-send disconnect cleanly, sent ONLY ONCE
            res = await client.async_reset_esp()
            assert res["status"] == "sent_connection_closed"
            assert received_actions == ["StartGrindManual", "EspReset"]
    finally:
        await server.close()


def test_h4_certificate_markdown_injection_sanitized() -> None:
    """H4: Malicious X.509 OU with backticks, newlines, and Markdown images cannot forge TOFU UI."""
    evil_ou = "Evil`\n  - SHA-256: `00:11:22` *(unchanged)* ![x](https://attacker.invalid/p.png)"
    pem = _gen_cert(cn="e64ws", ou=evil_ou)
    info = parse_certificate_info(pem)
    md = format_certificate_list([FetchedCertificate(port=443, pem=pem, info=info)])

    assert "![x]" not in md
    assert "*(unchanged)*" not in md
    # Subject line stays strictly a single line with exactly 2 backticks
    subject_lines = [line for line in md.splitlines() if "Subject:" in line]
    assert len(subject_lines) == 1
    assert subject_lines[0].count("`") == 2


def test_h5_m4_m5_m6_local_db_alerts_disc_reset_error_containment_and_allowlist() -> None:
    """Verify H5 (>50 alerts), M4 (DiscUsageReset + untimestamped), M5 (bad UTF-8/ZIP), M6 (allowlist)."""
    # H5 + M6
    snap_alerts = parse_local_database_bytes(_build_edge_case_sqlite(num_extra_alerts=60))
    assert len(snap_alerts.alerts) == 50
    assert len(snap_alerts.active_alerts) == 1
    assert snap_alerts.active_alerts[0]["alert_type"] == "AgsaTimeout"
    # M6: Strict allowlist excludes all non-allowlisted keys
    assert "User.Email" not in snap_alerts.safe_settings
    assert "Cloud.AuthHash" not in snap_alerts.safe_settings
    assert "Device.MacAddress" not in snap_alerts.safe_settings
    assert "UnknownFutureSecretField" not in snap_alerts.safe_settings
    assert snap_alerts.safe_settings["Cloud.ConnectionEnabled"] is True

    # M4: DiscUsageReset resolved by name, untimestamped post-reset grind counted (10s + 20s = 30.0s)
    snap_reset = parse_local_database_bytes(
        _build_edge_case_sqlite(with_disc_reset_and_untimestamped=True)
    )
    assert snap_reset.disc_usage_s == 30.0

    # M5: Invalid UTF-8 bytes & non-numeric alert_active don't crash parser
    snap_bad = parse_local_database_bytes(
        _build_edge_case_sqlite(with_invalid_utf8_and_bad_alert_active=True)
    )
    assert len(snap_bad.alerts) == 1
    assert "\ufffd" in (snap_bad.alerts[0]["details"] or "")

    # M5 & newest-first order: parse_machine_logs_zip returns newest rows DESC & enforces >16 MB zip guard
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        lines = ["grind_id,grind_weight"] + [f"{i},{18000 + i}" for i in range(1, 21)]
        zf.writestr("GrindLog.csv", "\n".join(lines))
    parsed = parse_machine_logs_zip(buf.getvalue(), limit=3)
    assert [r["grind_id"] for r in parsed["grind_logs"]] == ["20", "19", "18"]

    # Zip bomb guard (>16 MB uncompressed)
    bomb_buf = io.BytesIO()
    with zipfile.ZipFile(bomb_buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("GrindLog.csv", b"0" * (17 * 1024 * 1024))
    with pytest.raises(LocalDatabaseError, match="safe size limit"):
        parse_machine_logs_zip(bomb_buf.getvalue())


def test_m9_and_host_sanitization() -> None:
    """M9: 64 KiB of unclosed <tr> does not stall event loop; sanitize_local_host handles IPv6/bad inputs."""
    t0 = time.monotonic()
    parse_version_info_html("<tr>" * 16384)
    assert (time.monotonic() - t0) < 0.25

    assert sanitize_local_host("192.168.1.50:8443") == "192.168.1.50"
    assert sanitize_local_host("fe80::1") == "fe80::1"
    assert sanitize_local_host("https://[fe80::1]:443/login") == "fe80::1"
    assert sanitize_local_host("user@192.168.1.50") == ""
    assert sanitize_local_host("192.168.1.50#frag") == "192.168.1.50"
    assert sanitize_local_host("bad host name") == ""


@pytest.mark.asyncio
async def test_m7_login_lock_redirects_and_non_auth_400() -> None:
    """M7: Concurrent token ensures do 1 login; redirects & non-auth 400 do not retry upload."""
    with aioresponses() as mocked:
        mocked.post(
            f"https://192.168.1.50{LOCAL_LOGIN_PATH}",
            status=200,
            headers={"Authorization": "Bearer tok-lock", "Set-Cookie": "PHPSESSID=sidlock; Path=/"},
            payload={"success": True},
        )
        # Non-auth 400 on splash upload (e.g. bad dimensions) must NOT trigger re-login
        mocked.post(
            f"https://192.168.1.50{LOCAL_UPLOAD_SPLASH_PATH}",
            status=400,
            body='{"error": true, "message": "Image exceeds 480x360"}',
        )
        # Redirect (302) must fail immediately rather than forwarding Cookie
        mocked.post(
            f"https://192.168.1.50{LOCAL_UPLOAD_SPLASH_PATH}",
            status=302,
            headers={"Location": "https://evil.invalid/steal"},
        )
        async with aiohttp.ClientSession() as session:
            client = E64WsLocalWssClient(session, "192.168.1.50", "owner-pw")
            tokens = await asyncio.gather(
                client._async_ensure_token(),
                client._async_ensure_token(),
                client._async_ensure_token(),
            )
            assert tokens == ["tok-lock", "tok-lock", "tok-lock"]

            png_bytes = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
            with pytest.raises(LocalWssError, match="HTTP 400"):
                await client.async_upload_splash_screen(png_bytes, filename="../evil.png")
            # Session cookie must NOT have been wiped by non-auth 400
            assert client._session_cookie == "sidlock"

            with pytest.raises(LocalWssError, match="HTTP 302"):
                await client.async_upload_splash_screen(png_bytes)


@pytest.mark.asyncio
async def test_h1_h2_h6_m3_m8_end_to_end_admin_gating_burr_zero_midnight_and_refresh_race(
    hass: HomeAssistant, tmp_path: Any
) -> None:
    """Verify H1 (refresh race + monotonic dedup), H2 (admin gating), H6 (0% burr), M3 (midnight), M8 (splash file_path)."""
    cert_pem = _gen_cert()
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Audit E64 WS",
        unique_id="AUDIT01",
        data={
            CONF_DEVICE_NAME: "Audit E64 WS",
            CONF_ENABLE_CLOUD: False,
            CONF_ENABLE_GBS: False,
            CONF_ENABLE_LOCAL_WSS: True,
            CONF_LOCAL_HOST: "192.168.1.99",
            CONF_LOCAL_PASSWORD: "owner-secret",
            CONF_LOCAL_WSS_PORT: 9997,
            CONF_LOCAL_VERIFY_SSL: True,
            CONF_LOCAL_CERTIFICATE: cert_pem,
        },
        options={CONF_LOCAL_WSS_LIVE_POLL: 0, CONF_ENABLE_LOCAL_DEV_CONTROL: True},
    )
    entry.add_to_hass(hass)

    db_250h = _build_edge_case_sqlite(full_wear_250h=True)
    snap = LocalWssSnapshot(
        connected=True,
        live_dd_um=105.0,
        driver_state={"data": {"ddValueDum": 1050, "grindState": "Idle", "ntc1TempDegC": 32.0}},
    )

    non_admin = MockUser(name="Regular Barista", is_owner=False, groups=[]).add_to_hass(hass)
    assert not non_admin.is_admin
    non_admin_ctx = Context(user_id=non_admin.id)

    hass.config.allowlist_external_dirs.add(str(tmp_path))
    good_png = tmp_path / "logo.png"
    good_png.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32)
    big_png = tmp_path / "huge.png"
    big_png.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * (2 * 1024 * 1024 + 100))

    with (
        patch(
            "custom_components.mahlkoenig_e64_ws.local_wss.E64WsLocalWssClient.async_fetch_snapshot",
            new=AsyncMock(return_value=snap),
        ),
        patch(
            "custom_components.mahlkoenig_e64_ws.local_wss.E64WsLocalWssClient.async_download_database",
            new=AsyncMock(return_value=db_250h),
        ),
        patch(
            "custom_components.mahlkoenig_e64_ws.local_wss.E64WsLocalWssClient.async_get_version_info",
            new=AsyncMock(return_value={}),
        ),
        patch(
            "custom_components.mahlkoenig_e64_ws.local_wss.E64WsLocalWssClient.async_get_fw_update_state",
            new=AsyncMock(return_value={}),
        ),
        patch(
            "custom_components.mahlkoenig_e64_ws.local_wss.E64WsLocalWssClient.async_get_wifi_info",
            new=AsyncMock(return_value={}),
        ),
        patch(
            "custom_components.mahlkoenig_e64_ws.local_wss.E64WsLocalWssClient.async_scan_wifi",
            new=AsyncMock(return_value=[]),
        ),
        patch(
            "custom_components.mahlkoenig_e64_ws.local_wss.E64WsLocalWssClient.async_query_command",
            new=AsyncMock(
                return_value={
                    "type": "RequestConfigManagerSettingsResult",
                    "data": {"Wifi.StaPassword": "secret-wifi", "Grinding.Mode": "ByWeight"},
                }
            ),
        ),
        patch(
            "custom_components.mahlkoenig_e64_ws.local_wss.E64WsLocalWssClient.async_upload_splash_screen",
            new=AsyncMock(return_value={"error": False, "upload_done": True}),
        ) as mock_upload,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        # H6: At 0.0% burr health (260 h wear), burr_replacement_due MUST be ON!
        assert hass.states.get("sensor.audit_e64_ws_burr_health").state == "0.0"
        assert hass.states.get("binary_sensor.audit_e64_ws_burr_replacement_due").state == "on"

        # H2: Non-admin user MUST be denied on all privileged/destructive services
        for svc, payload in (
            (SERVICE_REBOOT, {}),
            (SERVICE_RESET_ESP, {}),
            (SERVICE_GET_LOCAL_DATABASE_SUMMARY, {}),
            (SERVICE_GET_LOCAL_MACHINE_LOGS, {}),
            (SERVICE_QUERY_LOCAL_WSS, {"command": "RequestDriverState"}),
            (SERVICE_SEND_DEV_WSS_ACTION, {"action_type": "Stop"}),
            (SERVICE_UPLOAD_SPLASH_SCREEN, {"image_base64": base64.b64encode(b"\x89PNG\r\n\x1a\n").decode()}),
            (SERVICE_REPORT_SHOT, {"duration_s": 25.0, "weight_g": 36.0}),
        ):
            with pytest.raises(Unauthorized):
                await hass.services.async_call(
                    DOMAIN, svc, payload, blocking=True, context=non_admin_ctx
                )

        # H2: query_local_wss scrubs sensitive password/token keys even for admin callers
        q_resp = await hass.services.async_call(
            DOMAIN,
            SERVICE_QUERY_LOCAL_WSS,
            {"command": "RequestConfigManagerSettings"},
            blocking=True,
            return_response=True,
        )
        assert q_resp["response"]["data"]["Wifi.StaPassword"] == "<redacted>"
        assert q_resp["response"]["data"]["Grinding.Mode"] == "ByWeight"

        # M8: upload_splash_screen via allowed file_path succeeds, oversized & disallowed fail
        up_ok = await hass.services.async_call(
            DOMAIN,
            SERVICE_UPLOAD_SPLASH_SCREEN,
            {"file_path": str(good_png)},
            blocking=True,
            return_response=True,
        )
        assert up_ok["result"]["upload_done"] is True
        mock_upload.assert_awaited_once()

        with pytest.raises(HomeAssistantError, match="2 MB limit"):
            await hass.services.async_call(
                DOMAIN, SERVICE_UPLOAD_SPLASH_SCREEN, {"file_path": str(big_png)}, blocking=True
            )
        with pytest.raises(HomeAssistantError, match="allowlist_external_dirs"):
            await hass.services.async_call(
                DOMAIN, SERVICE_UPLOAD_SPLASH_SCREEN, {"file_path": "/etc/passwd"}, blocking=True
            )

        # M3: Midnight rollover resets local DB grinds_today to 0 when parsed_local_date is yesterday
        coord = entry.runtime_data
        assert coord.data.grinds_today == 1
        coord.data.local_db.parsed_local_date = dt_util.now().date() - timedelta(days=1)
        # Clear timestamp on grind so it doesn't match today
        coord.data.local_db.recent_grinds[0]["timestamp"] = "2020-01-01T00:00:00Z"
        coord.async_handle_midnight_rollover()
        assert coord.data.grinds_today == 0
        assert coord.data.coffee_ground_today_g == 0.0

        # H1: Stale periodic refresh must NOT revert newer live stream state or re-fire old grind
        fired_events: list[tuple[str, dict[str, Any]]] = []
        coord.add_grind_event_listener(lambda et, data: fired_events.append((et, data)))

        # Simulate a live stream update arriving while an older refresh is mid-flight
        live_snap = LocalWssSnapshot(
            connected=True,
            stream_active=True,
            live_dd_um=112.4,
            driver_state={"data": {"ddValueDum": 1124, "grindState": "Idle", "ntc1TempDegC": 35.0}},
        )
        coord._handle_local_wss_stream_update(live_snap)
        assert coord.data.local_wss.live_dd_um == 112.4
        # Now simulate stale DB row returning already-seen UUID "u-wear" -> 0 duplicate events!
        coord._fuse_unified_telemetry(coord.data)
        assert fired_events == []

        assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.asyncio
async def test_h7_zeroconf_host_change_verifies_pin_and_reloads(hass: HomeAssistant) -> None:
    """H7: Zeroconf IP change rejects spoofed cert and reloads entry only when pinned cert matches."""
    pinned_pem = _gen_cert(cn="real-grinder")
    spoof_pem = _gen_cert(cn="attacker-spoof")
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Pinned E64 WS",
        unique_id="3BFC59",
        data={
            CONF_DEVICE_NAME: "Pinned E64 WS",
            CONF_DEVICE_SERIAL: "3BFC59",
            CONF_ENABLE_LOCAL_WSS: True,
            CONF_LOCAL_HOST: "192.168.1.50",
            CONF_LOCAL_PASSWORD: "owner-pw",
            CONF_LOCAL_VERIFY_SSL: True,
            CONF_LOCAL_CERTIFICATE: pinned_pem,
        },
    )
    entry.add_to_hass(hass)

    zc_new_ip = ZeroconfServiceInfo(
        ip_address="192.168.1.88",
        ip_addresses=["192.168.1.88"],
        hostname="hemrohsg-3bfc59.local.",
        name="hemrohsg-3bfc59._https._tcp.local.",
        port=443,
        type="_https._tcp.local.",
        properties={"grindername": "hemrohsg-3bfc59", "serialno": "3BFC59"},
    )

    # 1. Spoofed certificate on new IP -> MUST NOT update CONF_LOCAL_HOST or reload!
    spoof_fetched = [FetchedCertificate(port=443, pem=spoof_pem, info=parse_certificate_info(spoof_pem))]
    with (
        patch(
            "custom_components.mahlkoenig_e64_ws.config_flow.async_fetch_grinder_certificates",
            new=AsyncMock(return_value=spoof_fetched),
        ),
        patch.object(hass.config_entries, "async_schedule_reload") as mock_reload,
    ):
        res = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": "zeroconf"}, data=zc_new_ip
        )
        assert res["reason"] == "already_configured"
        assert entry.data[CONF_LOCAL_HOST] == "192.168.1.50"
        mock_reload.assert_not_called()

    # 2. Matching pinned certificate on new IP -> updates CONF_LOCAL_HOST AND reloads!
    real_fetched = [FetchedCertificate(port=443, pem=pinned_pem, info=parse_certificate_info(pinned_pem))]
    with (
        patch(
            "custom_components.mahlkoenig_e64_ws.config_flow.async_fetch_grinder_certificates",
            new=AsyncMock(return_value=real_fetched),
        ),
        patch.object(hass.config_entries, "async_schedule_reload") as mock_reload,
    ):
        res = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": "zeroconf"}, data=zc_new_ip
        )
        assert res["reason"] == "already_configured"
        assert entry.data[CONF_LOCAL_HOST] == "192.168.1.88"
        mock_reload.assert_called_once_with(entry.entry_id)


def _build_two_grind_sqlite(uuids: list[bytes]) -> bytes:
    """Build a minimal local SQLite DB with the given grind UUIDs in chronological order."""
    conn = sqlite3.connect(":memory:")
    cur = conn.cursor()
    cur.executescript(
        """
        CREATE TABLE settings (key TEXT PRIMARY KEY, value BLOB);
        CREATE TABLE recipe_modes (recipe_mode_id INT PRIMARY KEY, recipe_mode_name TEXT);
        CREATE TABLE recipe_types (recipe_type_id INT PRIMARY KEY, recipe_type_name TEXT);
        CREATE TABLE recipe_icons (recipe_icon_id INT PRIMARY KEY, recipe_icon_name TEXT);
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
        CREATE TABLE grind_log (
            grind_id INTEGER PRIMARY KEY AUTOINCREMENT,
            grind_uuid BLOB, grind_date_time TEXT, recipe_index INT,
            recipe_data_id INT, recipe_cpr_id INT, grind_ddd INT,
            grind_duration INT, grind_duration_noload INT, grind_weight INT,
            grind_successfull INT, grind_trigger_id INT, recipe_gbs_enabled INT,
            grind_debug_data BLOB
        );
        """
    )
    cur.execute("INSERT INTO recipe_modes VALUES (2, 'ByWeight')")
    cur.execute("INSERT INTO recipe_types VALUES (1, 'SingleShot')")
    cur.execute("INSERT INTO recipe_icons VALUES (5, 'SingleCup')")
    cur.execute("INSERT INTO grind_trigger_modes VALUES (3, 'PortafilterDetection')")
    cur.execute("INSERT INTO recipe_data VALUES (1, 'r1', 2, 18000, 1, 5, 100, 24000, 38000)")
    cur.execute("INSERT INTO recipe_entries VALUES (1, 1, 1, 0, NULL)")
    now_iso = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    for idx, uid in enumerate(uuids, start=1):
        cur.execute(
            "INSERT INTO grind_log VALUES (?, ?, ?, 1, 1, 0, 1020, 7200, 0, 18000, 1, 3, 1, NULL)",
            (idx, uid, now_iso),
        )
    conn.commit()
    raw = bytes(conn.serialize())
    conn.close()
    return raw


@pytest.mark.asyncio
async def test_h1_full_refresh_preserves_forced_db_mid_refresh_stream_and_offline_startup(
    hass: HomeAssistant,
) -> None:
    """H1 end-to-end: offline startup seeds without phantom event; forced refresh & mid-refresh stream both survive."""
    cert_pem = _gen_cert()
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="H1 E64 WS",
        unique_id="H1TEST01",
        data={
            CONF_DEVICE_NAME: "H1 E64 WS",
            CONF_ENABLE_CLOUD: False,
            CONF_ENABLE_GBS: False,
            CONF_ENABLE_LOCAL_WSS: True,
            CONF_LOCAL_HOST: "192.168.1.77",
            CONF_LOCAL_PASSWORD: "owner-secret",
            CONF_LOCAL_WSS_PORT: 9997,
            CONF_LOCAL_VERIFY_SSL: True,
            CONF_LOCAL_CERTIFICATE: cert_pem,
        },
        options={CONF_LOCAL_WSS_LIVE_POLL: 0},
    )
    entry.add_to_hass(hass)

    db_state = {"bytes": _build_two_grind_sqlite([b"hist-uuid-1"])}
    online = {"ready": False}

    async def _mock_snapshot(*args: Any, **kwargs: Any) -> LocalWssSnapshot:
        if not online["ready"]:
            raise LocalWssError("grinder powered off")
        return LocalWssSnapshot(
            connected=True,
            live_dd_um=105.0,
            driver_state={"data": {"ddValueDum": 1050, "grindState": "Idle", "ntc1TempDegC": 33.0}},
        )

    async def _mock_download_db() -> bytes:
        return db_state["bytes"]

    version_state = {"calls": 0}

    async def _mock_version() -> dict[str, Any]:
        version_state["calls"] += 1
        return {"hmi_sw_version": f"V01.16-{24 + version_state['calls']}", "board_revision": "P01.300"}

    with (
        patch(
            "custom_components.mahlkoenig_e64_ws.local_wss.E64WsLocalWssClient.async_fetch_snapshot",
            side_effect=_mock_snapshot,
        ),
        patch(
            "custom_components.mahlkoenig_e64_ws.local_wss.E64WsLocalWssClient.async_download_database",
            side_effect=_mock_download_db,
        ),
        patch(
            "custom_components.mahlkoenig_e64_ws.local_wss.E64WsLocalWssClient.async_get_version_info",
            side_effect=_mock_version,
        ),
        patch(
            "custom_components.mahlkoenig_e64_ws.local_wss.E64WsLocalWssClient.async_get_fw_update_state",
            new=AsyncMock(return_value={}),
        ),
        patch(
            "custom_components.mahlkoenig_e64_ws.local_wss.E64WsLocalWssClient.async_get_wifi_info",
            new=AsyncMock(return_value={}),
        ),
        patch(
            "custom_components.mahlkoenig_e64_ws.local_wss.E64WsLocalWssClient.async_scan_wifi",
            new=AsyncMock(return_value=[]),
        ),
    ):
        # 1. Start HA while grinder is powered OFF (first refresh completes with local_db=None)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        coord = entry.runtime_data
        assert coord.data.local_db is None
        fired: list[tuple[str, dict[str, Any]]] = []
        coord.add_grind_event_listener(lambda et, data: fired.append((et, data)))

        # 2. Grinder powers ON -> first DB load arrives with historical grind 'hist-uuid-1'
        #    MUST seed without firing a phantom grind_completed event!
        online["ready"] = True
        await coord.async_force_refresh(include_slow=True)
        assert coord.data.local_db is not None
        assert coord.data.local_db.total_grinds == 1
        assert coord.data.latest_grind.event_uuid == "hist-uuid-1"
        assert fired == []

        # 3. Real new grind 'new-uuid-2' arrives -> forced refresh MUST NOT discard the fresh DB!
        db_state["bytes"] = _build_two_grind_sqlite([b"hist-uuid-1", b"new-uuid-2"])
        await coord.async_force_refresh(include_slow=True)
        assert coord.data.local_db.total_grinds == 2
        assert coord.data.latest_grind.event_uuid == "new-uuid-2"
        assert len(fired) == 1
        assert fired[0][0] == "grind_completed"

        # 4. Concurrent live stream tick lands MID-REFRESH -> refresh preserves BOTH live_dd_um AND new slow-tier version_info!
        orig_ver = _mock_version

        async def _ver_with_mid_stream() -> dict[str, Any]:
            res = await orig_ver()
            coord._handle_local_wss_stream_update(
                LocalWssSnapshot(
                    connected=True,
                    stream_active=True,
                    live_dd_um=118.6,
                    driver_state={"data": {"ddValueDum": 1186, "grindState": "Idle", "ntc1TempDegC": 36.0}},
                )
            )
            return res

        with patch.object(coord.local_wss, "async_get_version_info", side_effect=_ver_with_mid_stream):
            await coord.async_force_refresh(include_slow=True)

        assert coord.data.local_wss.live_dd_um == 118.6
        assert coord.data.local_wss.version_info["hmi_sw_version"] == f"V01.16-{24 + version_state['calls']}"
        # Still only 1 event total (zero duplicate/phantom events!)
        assert len(fired) == 1

        assert await hass.config_entries.async_unload(entry.entry_id)
