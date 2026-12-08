"""Regression tests for real E64 WS V01.16-24 firmware ground-truth audit fixes (v1.2.4)."""

from __future__ import annotations

from datetime import timedelta
import io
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
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.mahlkoenig_e64_ws.const import (
    CONF_DEVICE_NAME,
    CONF_DEVICE_SERIAL,
    CONF_ENABLE_CLOUD,
    CONF_ENABLE_GBS,
    CONF_ENABLE_LOCAL_WSS,
    CONF_LOCAL_CERTIFICATE,
    CONF_LOCAL_HOST,
    CONF_LOCAL_PASSWORD,
    CONF_LOCAL_VERIFY_SSL,
    CONF_LOCAL_WSS_LIVE_POLL,
    CONF_LOCAL_WSS_PORT,
    DOMAIN,
    LOCAL_DEV_GRINDER_ACTIONS,
    LOCAL_LOGIN_PATH,
    LOCAL_UPLOAD_SPLASH_PATH,
)
from custom_components.mahlkoenig_e64_ws.diagnostics import _CONFIG_ALLOWLIST_KEYS
from custom_components.mahlkoenig_e64_ws.local_db import (
    LocalDatabaseSnapshot,
    parse_machine_logs_zip,
)
from custom_components.mahlkoenig_e64_ws.local_wss import (
    E64WsLocalWssClient,
    LocalWssError,
    LocalWssSnapshot,
    parse_version_info_html,
)
from custom_components.mahlkoenig_e64_ws.tls import FetchedCertificate, parse_certificate_info

# Exact stock firmware nested-<table> HTML from /app/www/includeVersionInfo.php
REAL_NESTED_VERSION_HTML = """
<div id="grinderBackground" style="width:100%;height:300px;color:white;background-color:black;padding:0;">
  <table style="margin:auto;position:relative;top:50%;transform:translateY(-50%);">
    <tr>
      <td></td>
      <td style="text-align:left;padding:100px;">
        <p><div style="font-size:50px;font-weight: bold;">HSG Test Interface</div></p>
        <p></p>
        <p>
          <table>
            <tr style="padding: 20px;">
              <td>FW VERSION</td><td>S/N</td><td></td>
            </tr>
            <tr style="padding: 20px;">
              <td>V01.16 build #24 from 06.08.2026 (custom)</td><td>A1B2C3</td><td></td>
            </tr>
            <tr style="padding: 20px;">
              <td>BOARD REVISION</td><td></td><td></td>
            </tr>
            <tr>
              <td>HEM-HSG-HMI-P01.300</td><td></td><td></td>
            </tr>
            <tr>
              <td colspan="3">RootFS Version</td>
            </tr>
            <tr>
              <td colspan="3">HEM-HSG.140-git-g273ab65<br>Tue, 23 Jun 2026 11:02:11 +0000 custom</td>
            </tr>
          </table>
        </p>
      </td>
    </tr>
  </table>
</div>
"""


def _gen_cert(cn: str = "e64ws-v124") -> str:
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


@pytest.mark.asyncio
async def test_fix1_upload_splash_screen_handles_stock_trailing_at_char() -> None:
    """Fix #1: Stock /app/www/upload_splash_screen.php ends with stray '\\n@' after JSON."""
    png_bytes = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
    ok_body = (
        '{\n'
        '    "message": "Upload successful!",\n'
        '    "error": false,\n'
        '    "upload_done": true,\n'
        '    "file": ""\n'
        '}\n@'
    )
    err_body = (
        '{\n'
        '    "message": "Image resolution exceeds 480x360",\n'
        '    "error": true,\n'
        '    "upload_done": false,\n'
        '    "file": ""\n'
        '}\n@'
    )
    with aioresponses() as mocked:
        mocked.post(
            f"https://192.168.1.50{LOCAL_LOGIN_PATH}",
            status=200,
            headers={"Authorization": "Bearer tok-splash", "Set-Cookie": "PHPSESSID=sidsplash; Path=/"},
            payload={"success": True},
        )
        mocked.post(
            f"https://192.168.1.50{LOCAL_UPLOAD_SPLASH_PATH}",
            status=200,
            body=ok_body,
        )
        mocked.post(
            f"https://192.168.1.50{LOCAL_UPLOAD_SPLASH_PATH}",
            status=200,
            body=err_body,
        )
        async with aiohttp.ClientSession() as session:
            client = E64WsLocalWssClient(session, "192.168.1.50", "owner-pw")
            res = await client.async_upload_splash_screen(png_bytes)
            assert res["upload_done"] is True
            assert res["error"] is False
            assert res["message"] == "Upload successful!"

            with pytest.raises(LocalWssError, match="480x360"):
                await client.async_upload_splash_screen(png_bytes)


def test_fix2_parse_machine_logs_zip_real_desc_order_and_asc_order() -> None:
    """Fix #2: Real E64 WS CSVs are ORDER BY id DESC; parser must always return newest limit rows."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        grind_header = "grind_id,grind_uuid,grind_date_time,grind_weight"
        grind_rows = [
            f"{gid},uuid-{gid},2026-11-29T14:{gid:02d}:00Z,{17700 + gid}"
            for gid in range(34, 0, -1)
        ]
        zf.writestr(
            "HemroHsgGrindLogs_SN28L0000001_20261129_150000.csv",
            "\n".join([grind_header, *grind_rows]),
        )
        svc_header = "event_id,event_type_id,event_type,event_date_time,event_details"
        svc_rows = [
            '5,6,PasswordChange,2026-11-28T18:34:31Z,"{""@type"":""UserRole"",""role"":""OwnerHsg""}"',
            '4,12,LoadcellCalibration,2026-11-20T12:00:00Z,""',
            '3,6,PasswordChange,2026-11-17T12:05:53Z,"{""@type"":""UserRole"",""role"":""DefaultHsg""}"',
            '2,2,LogIn,2026-11-17T12:05:53Z,"{""@type"":""UserRole"",""role"":""OwnerHsg""}"',
            '1,1,GrinderStartUp,2026-11-17T12:00:00Z,""',
        ]
        zf.writestr(
            "HemroHsgServiceLogs_SN28L0000001_20261129_150000.csv",
            "\n".join([svc_header, *svc_rows]),
        )

    parsed = parse_machine_logs_zip(buf.getvalue(), limit=5)
    assert [r["grind_id"] for r in parsed["grind_logs"]] == ["34", "33", "32", "31", "30"]
    assert [r["event_id"] for r in parsed["service_logs"]] == ["5", "4", "3", "2", "1"]

    parsed_small = parse_machine_logs_zip(buf.getvalue(), limit=2)
    assert [r["grind_id"] for r in parsed_small["grind_logs"]] == ["34", "33"]
    assert [r["event_id"] for r in parsed_small["service_logs"]] == ["5", "4"]


@pytest.mark.asyncio
async def test_fix3_grinder_action_raises_on_data_success_false(
    monkeypatch: pytest.MonkeyPatch, socket_enabled: None
) -> None:
    """Fix #3: GrinderActionResult with data.success == false must raise LocalWssError."""

    async def ws_handler(request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        async for msg in ws:
            if msg.type == aiohttp.WSMsgType.TEXT:
                req = msg.json()
                act = req["data"]["actionType"]
                mid = req["msgId"]
                if act == "StopAgsa":
                    await ws.send_json(
                        {"type": "GrinderActionResult", "refId": mid, "data": {"success": False}}
                    )
                else:
                    await ws.send_json(
                        {"type": "GrinderActionResult", "refId": mid, "data": {"success": True}}
                    )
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
            client._token = "tok-act"
            client._token_ts = time.monotonic()

            orig_ws = session.ws_connect

            def _plain_ws(url: str, **kwargs: Any) -> Any:
                kwargs.pop("ssl", None)
                return orig_ws(url.replace("wss://", "ws://", 1), **kwargs)

            monkeypatch.setattr(session, "ws_connect", _plain_ws)

            with pytest.raises(LocalWssError, match="Grinder rejected GrinderAction"):
                await client.async_send_dev_grinder_action("StopAgsa")

            ok = await client.async_send_dev_grinder_action("StartTara")
            assert ok["data"]["success"] is True
    finally:
        await server.close()


@pytest.mark.asyncio
async def test_fix4_manual_local_setup_populates_device_serial_and_zeroconf_dedup(
    hass: HomeAssistant,
) -> None:
    """Fix #4: Manual local setup populates CONF_DEVICE_SERIAL from grinderSn / board_serial, and Zeroconf dedups."""
    cert_pem = _gen_cert()
    fetched = [FetchedCertificate(port=443, pem=cert_pem, info=parse_certificate_info(cert_pem))]

    # Case A: RequestNachineInfo has NO serial (real FW), RequestDriverConfig has grinderSn
    snap_with_cfg = LocalWssSnapshot(
        connected=True,
        machine_info={"type": "RequestNachineInfoResult", "data": {"grinderType": "E64 WS", "sessionId": "000"}},
        driver_config={"type": "RequestDriverConfigResult", "data": {"grinderSn": "28L0000001"}},
    )
    with (
        patch(
            "custom_components.mahlkoenig_e64_ws.config_flow.async_fetch_grinder_certificates",
            new=AsyncMock(return_value=fetched),
        ),
        patch(
            "custom_components.mahlkoenig_e64_ws.local_wss.E64WsLocalWssClient.async_fetch_snapshot",
            new=AsyncMock(return_value=snap_with_cfg),
        ) as mock_snap,
        patch(
            "custom_components.mahlkoenig_e64_ws.async_setup_entry",
            new=AsyncMock(return_value=True),
        ),
    ):
        r1 = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
        r2 = await hass.config_entries.flow.async_configure(
            r1["flow_id"],
            {
                CONF_DEVICE_NAME: "Manual E64 WS",
                CONF_ENABLE_CLOUD: False,
                CONF_ENABLE_GBS: False,
                CONF_ENABLE_LOCAL_WSS: True,
            },
        )
        r3 = await hass.config_entries.flow.async_configure(
            r2["flow_id"],
            {CONF_LOCAL_HOST: "192.168.1.50", CONF_LOCAL_PASSWORD: "owner-pw"},
        )
        assert r3["step_id"] == "trust_certificate"
        r4 = await hass.config_entries.flow.async_configure(r3["flow_id"], {})
        assert r4["type"] is FlowResultType.CREATE_ENTRY
        assert r4["data"][CONF_DEVICE_SERIAL] == "28L0000001"
        assert r4["result"].unique_id == "28L0000001"
        mock_snap.assert_awaited_once_with(include_config=True)

        # Zeroconf announcing 6-char board_serial on a NEW IP still dedups via runtime board_serial
        created_entry = r4["result"]

        class _FakeCoordData:
            board_serial = "A1B2C3"
            serial = "28L0000001"

        class _FakeCoord:
            data = _FakeCoordData()

        created_entry.runtime_data = _FakeCoord()
        zc_info = ZeroconfServiceInfo(
            ip_address="192.168.1.91",
            ip_addresses=["192.168.1.91"],
            hostname="hem-hsg-a1b2c3.local.",
            name="hem-hsg-a1b2c3._https._tcp.local.",
            port=443,
            type="_https._tcp.local.",
            properties={"grindername": "hemrohsg-a1b2c3", "serialno": "A1B2C3"},
        )
        with patch.object(hass.config_entries, "async_schedule_reload") as mock_reload:
            zc_res = await hass.config_entries.flow.async_init(
                DOMAIN, context={"source": "zeroconf"}, data=zc_info
            )
            assert zc_res["reason"] == "already_configured"
            assert created_entry.data[CONF_LOCAL_HOST] == "192.168.1.91"
            mock_reload.assert_called_once_with(created_entry.entry_id)

    # Case B: Fallback to /includeVersionInfo.php board_serial when driver_config lacks grinderSn
    snap_no_cfg_sn = LocalWssSnapshot(
        connected=True,
        machine_info={"data": {"grinderType": "E64 WS"}},
        driver_config={"data": {}},
    )
    with (
        patch(
            "custom_components.mahlkoenig_e64_ws.config_flow.async_fetch_grinder_certificates",
            new=AsyncMock(return_value=fetched),
        ),
        patch(
            "custom_components.mahlkoenig_e64_ws.local_wss.E64WsLocalWssClient.async_fetch_snapshot",
            new=AsyncMock(return_value=snap_no_cfg_sn),
        ),
        patch(
            "custom_components.mahlkoenig_e64_ws.local_wss.E64WsLocalWssClient.async_get_version_info",
            new=AsyncMock(return_value={"board_serial": "D4E5F6"}),
        ),
        patch(
            "custom_components.mahlkoenig_e64_ws.async_setup_entry",
            new=AsyncMock(return_value=True),
        ),
    ):
        r1 = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
        r2 = await hass.config_entries.flow.async_configure(
            r1["flow_id"],
            {
                CONF_DEVICE_NAME: "Fallback E64 WS",
                CONF_ENABLE_CLOUD: False,
                CONF_ENABLE_GBS: False,
                CONF_ENABLE_LOCAL_WSS: True,
            },
        )
        r3 = await hass.config_entries.flow.async_configure(
            r2["flow_id"],
            {CONF_LOCAL_HOST: "192.168.1.51", CONF_LOCAL_PASSWORD: "owner-pw"},
        )
        r4 = await hass.config_entries.flow.async_configure(r3["flow_id"], {})
        assert r4["type"] is FlowResultType.CREATE_ENTRY
        assert r4["data"][CONF_DEVICE_SERIAL] == "D4E5F6"


@pytest.mark.asyncio
async def test_fix5_local_recipe_select_exposes_gbs_attributes(hass: HomeAssistant) -> None:
    """Fix #5: LocalRecipeSelect.extra_state_attributes exposes gbs_target_um, gbs_init_um, gbs_mode."""
    cert_pem = _gen_cert()
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="GbS Recipe E64 WS",
        unique_id="GBSREC01",
        data={
            CONF_DEVICE_NAME: "GbS Recipe E64 WS",
            CONF_ENABLE_CLOUD: False,
            CONF_ENABLE_GBS: False,
            CONF_ENABLE_LOCAL_WSS: True,
            CONF_LOCAL_HOST: "192.168.1.52",
            CONF_LOCAL_PASSWORD: "owner-pw",
            CONF_LOCAL_WSS_PORT: 9997,
            CONF_LOCAL_VERIFY_SSL: True,
            CONF_LOCAL_CERTIFICATE: cert_pem,
        },
        options={CONF_LOCAL_WSS_LIVE_POLL: 0},
    )
    entry.add_to_hass(hass)

    snap = LocalWssSnapshot(
        connected=True,
        live_dd_um=102.0,
        driver_state={"data": {"ddValueDum": 1020, "grindState": "Idle"}},
    )
    fake_db = LocalDatabaseSnapshot(
        selected_recipe_index=1,
        recipes=[
            {
                "slot": 1,
                "active": True,
                "selected": True,
                "cloud_recipe_id": None,
                "mode": "ByWeight",
                "type": "DoubleShot",
                "icon": "DoublePortafilter",
                "dose_target_g": 18.0,
                "grind_time_target_s": None,
                "coarseness_um": 100,
                "brew_time_target_s": 24.0,
                "brew_weight_target_g": 38.0,
                "gbs_target_um": 102.0,
                "gbs_init_um": 102.0,
                "gbs_mode": "StandardGbs",
            }
        ],
    )

    with (
        patch(
            "custom_components.mahlkoenig_e64_ws.local_wss.E64WsLocalWssClient.async_fetch_snapshot",
            new=AsyncMock(return_value=snap),
        ),
        patch(
            "custom_components.mahlkoenig_e64_ws.local_wss.E64WsLocalWssClient.async_download_database",
            new=AsyncMock(return_value=b"SQLite format 3\x00dummy"),
        ),
        patch(
            "custom_components.mahlkoenig_e64_ws.coordinator.parse_local_database_bytes",
            return_value=fake_db,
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
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        sel = hass.states.get("select.gbs_recipe_e64_ws_local_grinder_recipe")
        assert sel is not None
        assert sel.attributes["gbs_target_um"] == 102.0
        assert sel.attributes["gbs_init_um"] == 102.0
        assert sel.attributes["gbs_mode"] == "StandardGbs"
        assert await hass.config_entries.async_unload(entry.entry_id)


def test_fix6_fix7_nested_version_html_dotted_bundle_version_allowlist_and_dev_actions() -> None:
    """Fix #6, Fix #7 & Optional Dev Actions: nested-<table> HTML, dotted bundle_version, clean allowlist."""
    vinfo = parse_version_info_html(REAL_NESTED_VERSION_HTML)
    assert vinfo["fw_version"] == "V01.16 build #24 from 06.08.2026 (custom)"
    assert vinfo["hmi_sw_version"] == "V01.16-24"
    assert vinfo["bundle_version"] == "1.16.24"
    assert vinfo["version_int"] == "10160024"
    assert vinfo["board_serial"] == "A1B2C3"
    assert vinfo["board_revision"] == "HEM-HSG-HMI-P01.300"
    assert vinfo["rootfs_version"] == "HEM-HSG.140-git-g273ab65 Tue, 23 Jun 2026 11:02:11 +0000 custom"
    assert vinfo["rootfs_type"] == "custom"

    # Fix #7: No duplicates in diagnostics allowlist
    assert len(_CONFIG_ALLOWLIST_KEYS) == len(set(_CONFIG_ALLOWLIST_KEYS))

    # Optional safe dev actions present; dangerous flash/config/endurance actions strictly absent
    for safe_act in ("CalibrateDdSensor", "CalibrateFan1", "CalibrateFan2", "GbsCreateReport"):
        assert safe_act in LOCAL_DEV_GRINDER_ACTIONS
    for dangerous_act in (
        "EspFlashApp",
        "EspEraseFlash",
        "UpdateDriverConfig",
        "UpdateCpuConfig",
        "SetSetupWizardState",
        "StartEnduranceTest",
        "StopEnduranceTest",
        "SaveLog",
        "ResetLog",
    ):
        assert dangerous_act not in LOCAL_DEV_GRINDER_ACTIONS
