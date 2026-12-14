"""Comprehensive tests for Mahlkönig E64 WS v1.1.0 security, repairs, reconfigure, events & MARO synergy."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from homeassistant.components.automation.config import AUTOMATION_BLUEPRINT_SCHEMA
from homeassistant.components.blueprint.models import Blueprint, BlueprintInputs
from homeassistant.components.repairs import DOMAIN as REPAIRS_DOMAIN, repairs_flow_manager
from homeassistant.config_entries import SOURCE_REAUTH, SOURCE_RECONFIGURE
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import (
    entity_registry as er,
    issue_registry as ir,
    template as template_helper,
)
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
from homeassistant.util.yaml import load_yaml
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed

from custom_components.mahlkoenig_e64_ws import async_remove_entry
from custom_components.mahlkoenig_e64_ws.const import (
    CONF_BURR_HEALTH_THRESHOLD,
    CONF_CLOUD_PASSWORD,
    CONF_CLOUD_USERNAME,
    CONF_DEVICE_NAME,
    CONF_ENABLE_CLOUD,
    CONF_ENABLE_GBS,
    CONF_ENABLE_LOCAL_WSS,
    CONF_GBS_FINISHING_HOLD,
    CONF_GBS_PORT,
    CONF_GBS_SHOT_WINDOW,
    CONF_LOCAL_CERTIFICATE,
    CONF_LOCAL_HOST,
    CONF_LOCAL_PASSWORD,
    CONF_LOCAL_ROLE,
    CONF_LOCAL_VERIFY_SSL,
    CONF_LOCAL_WSS_PORT,
    CONF_MARO_AUTO_SYNC,
    CONF_SCAN_INTERVAL,
    DOMAIN,
    EVENT_MARO_NEW_SHOT,
    EVENT_MARO_STATUS_CHANGED,
)
from custom_components.mahlkoenig_e64_ws.diagnostics import async_get_config_entry_diagnostics
from custom_components.mahlkoenig_e64_ws.local_wss import (
    E64WsLocalWssClient,
    LocalWssAuthError,
    LocalWssCertificateError,
    LocalWssSnapshot,
)
from custom_components.mahlkoenig_e64_ws.tls import (
    E64CertificateError,
    FetchedCertificate,
    bundle_expiry_summary,
    create_ssl_context,
    parse_certificate_info,
    validate_certificate,
)


def _fetched(pem: str, port: int = 443) -> list[FetchedCertificate]:
    return [FetchedCertificate(port=port, pem=pem, info=parse_certificate_info(pem))]


def _gen_cert(
    *,
    cn: str = "e64ws-local",
    not_before_days: int = -1,
    valid_days: int = 365,
) -> str:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    now = dt_util.utcnow()
    subj = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])
    cert = (
        x509.CertificateBuilder()
        .subject_name(subj)
        .issuer_name(subj)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now + timedelta(days=not_before_days))
        .not_valid_after(now + timedelta(days=valid_days))
        .sign(key, hashes.SHA256())
    )
    return cert.public_bytes(serialization.Encoding.PEM).decode("ascii")


def _sample_wss_snap() -> LocalWssSnapshot:
    return LocalWssSnapshot(
        connected=True,
        live_dd_um=95.1,
        driver_state={"data": {"ddValueDum": 951, "grindState": "Idle", "grindCurrentWeightGr": 0.0}},
        machine_info={"data": {"serial": "E64WS-2026-0042", "swVersion": "V01.16"}},
    )


# ---------------------------------------------------------------------------
# 1. TLS module & Local WSS defense-in-depth
# ---------------------------------------------------------------------------


async def test_tls_helpers_and_client_refuses_unverified_tls() -> None:
    """TLS helpers parse/validate/build pinned SSLContext; client refuses ssl=False."""
    valid_pem = _gen_cert(valid_days=180)
    expired_pem = _gen_cert(not_before_days=-10, valid_days=-1)

    info = parse_certificate_info(valid_pem)
    assert "e64ws-local" in info.subject
    validate_certificate(info)
    ctx = create_ssl_context(valid_pem)
    assert ctx.verify_mode.name == "CERT_REQUIRED"

    exp_info, days = bundle_expiry_summary(expired_pem)
    assert days < 0
    with pytest.raises(E64CertificateError):
        validate_certificate(exp_info)

    async with aiohttp.ClientSession() as session:
        unpinned = E64WsLocalWssClient(
            session,
            "192.168.1.50",
            "OwnerPass1",
            verify_ssl=False,
            ssl_context=None,
        )
        with pytest.raises(LocalWssCertificateError):
            await unpinned.async_login()


# ---------------------------------------------------------------------------
# 2. Legacy unpinned upgrade + Fixable Inline TOFU Repairs (`repairs.py`)
# ---------------------------------------------------------------------------


async def test_legacy_unpinned_creates_fixable_repair_and_inline_tofu_pins_safely(
    hass: HomeAssistant,
) -> None:
    """Legacy v1.0.x unpinned entry raises fixable Repair, never blind-pins on retry, pins on confirm."""
    assert await async_setup_component(hass, REPAIRS_DOMAIN, {})
    new_pem = _gen_cert(cn="e64ws-grinder-1")
    new_fp = parse_certificate_info(new_pem).fingerprint

    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="legacy_wss_unpinned",
        title="Kitchen E64 WS",
        data={
            CONF_DEVICE_NAME: "Kitchen E64 WS",
            CONF_ENABLE_CLOUD: False,
            CONF_ENABLE_GBS: False,
            CONF_ENABLE_LOCAL_WSS: True,
            CONF_LOCAL_HOST: "192.168.1.50",
            CONF_LOCAL_WSS_PORT: 9997,
            CONF_LOCAL_ROLE: "Owner",
            CONF_LOCAL_PASSWORD: "OwnerPass1",
            CONF_LOCAL_VERIFY_SSL: False,
        },
    )
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    issue_reg = ir.async_get(hass)
    issue_id = f"local_wss_tls_unpinned_{entry.entry_id}"
    issue = issue_reg.async_get_issue(DOMAIN, issue_id)
    assert issue is not None
    assert issue.is_fixable is True
    assert hass.states.get("binary_sensor.kitchen_e64_ws_local_wss_connected").state == "off"

    # WSS-only entry now ALSO creates grind_event entity (local WSS + SQLite DB emits grind_completed!)
    assert hass.states.get("event.kitchen_e64_ws_grind_event") is not None

    flow_mgr = repairs_flow_manager(hass)

    # 1. Grinder offline on open -> cannot_connect_local
    with patch(
        "custom_components.mahlkoenig_e64_ws.repairs.async_fetch_grinder_certificates",
        new=AsyncMock(side_effect=TimeoutError("offline")),
    ):
        step1 = await flow_mgr.async_init(DOMAIN, context={"issue_id": issue_id}, data={"issue_id": issue_id})
    assert step1["type"] is FlowResultType.FORM
    assert step1["errors"] == {"base": "cannot_connect_local"}

    # 2. Grinder comes online -> submit shows fingerprint FIRST (never blind-pins!)
    with patch(
        "custom_components.mahlkoenig_e64_ws.repairs.async_fetch_grinder_certificates",
        new=AsyncMock(return_value=_fetched(new_pem)),
    ):
        step2 = await flow_mgr.async_configure(step1["flow_id"], {})
    assert step2["type"] is FlowResultType.FORM
    assert step2["errors"] == {}
    assert new_fp in step2["description_placeholders"]["cert_details"]
    assert CONF_LOCAL_CERTIFICATE not in entry.data

    # 3. Wrong Owner password -> invalid_local_auth without pinning
    bad_client = MagicMock()
    bad_client.async_fetch_snapshot = AsyncMock(side_effect=LocalWssAuthError("401"))
    with patch("custom_components.mahlkoenig_e64_ws.repairs.E64WsLocalWssClient", return_value=bad_client) as bad_login:
        step3 = await flow_mgr.async_configure(step2["flow_id"], {})
    failed_session = bad_login.call_args.args[0]
    assert isinstance(failed_session.cookie_jar, aiohttp.DummyCookieJar)
    assert failed_session.closed
    assert step3["type"] is FlowResultType.FORM
    assert step3["errors"] == {"base": "invalid_local_auth"}
    assert CONF_LOCAL_CERTIFICATE not in entry.data

    # 4. Valid password -> pins certificate, clears Repair, schedules reload!
    good_client = MagicMock()
    good_client.async_fetch_snapshot = AsyncMock(return_value=_sample_wss_snap())
    with (
        patch("custom_components.mahlkoenig_e64_ws.repairs.E64WsLocalWssClient", return_value=good_client) as retry,
        patch("custom_components.mahlkoenig_e64_ws.E64WsLocalWssClient", return_value=good_client) as runtime,
    ):
        done = await flow_mgr.async_configure(step3["flow_id"], {})
        await hass.async_block_till_done()

    assert done["type"] is FlowResultType.CREATE_ENTRY
    repair_session = retry.call_args.args[0]
    runtime_session = runtime.call_args.args[0]
    assert isinstance(repair_session.cookie_jar, aiohttp.DummyCookieJar)
    assert repair_session is not failed_session
    assert repair_session.closed
    assert isinstance(runtime_session.cookie_jar, aiohttp.DummyCookieJar)
    assert not runtime_session.closed
    assert entry.data[CONF_LOCAL_CERTIFICATE] == new_pem
    assert entry.data[CONF_LOCAL_VERIFY_SSL] is True
    assert issue_reg.async_get_issue(DOMAIN, issue_id) is None

    # Diagnostics exposes safe TLS expiry metadata without leaking host/cert
    diag = await async_get_config_entry_diagnostics(hass, entry)
    assert diag["local_wss_tls"]["pinned"] is True
    assert diag["local_wss_tls"]["days_until_expiry"] >= 360
    assert "192.168.1.50" not in str(diag)
    assert "BEGIN CERTIFICATE" not in str(diag)

    # 5. Orphan issue aborts with entry_not_found and deletes itself
    orphan_id = "local_wss_tls_unpinned_missing"
    ir.async_create_issue(
        hass,
        DOMAIN,
        orphan_id,
        is_fixable=True,
        severity=ir.IssueSeverity.WARNING,
        translation_key="local_wss_tls_unpinned",
        translation_placeholders={"name": "Orphan"},
        data={"entry_id": "missing"},
    )
    aborted = await flow_mgr.async_init(DOMAIN, context={"issue_id": orphan_id}, data={"issue_id": orphan_id})
    assert aborted["type"] is FlowResultType.ABORT
    assert aborted["reason"] == "entry_not_found"
    assert issue_reg.async_get_issue(DOMAIN, orphan_id) is None

    assert await hass.config_entries.async_unload(entry.entry_id)


# ---------------------------------------------------------------------------
# 3. Runtime TLS mismatch vs expired pin, scoped reauth abort & Repair persistence
# ---------------------------------------------------------------------------


async def test_runtime_mismatch_expired_pin_and_repair_lifecycle(
    hass: HomeAssistant,
) -> None:
    """Verify expired pin creates expired Repair; valid mismatch starts scoped TLS reauth & auto-recovers."""
    valid_pem = _gen_cert(valid_days=200)
    expired_pem = _gen_cert(not_before_days=-10, valid_days=-1)
    issue_reg = ir.async_get(hass)

    # 1. Expired pin -> creates certificate_expired (NOT mismatch/reauth)
    mock_wss = MagicMock()
    mock_wss.host = "192.168.1.50"
    mock_wss.async_fetch_snapshot = AsyncMock(side_effect=LocalWssCertificateError("expired"))

    entry_exp = MockConfigEntry(
        domain=DOMAIN,
        unique_id="expired_pin_e64",
        title="E64 Expired",
        data={
            CONF_ENABLE_CLOUD: False,
            CONF_ENABLE_GBS: False,
            CONF_ENABLE_LOCAL_WSS: True,
            CONF_LOCAL_HOST: "192.168.1.50",
            CONF_LOCAL_PASSWORD: "OwnerPass1",
            CONF_LOCAL_CERTIFICATE: expired_pem,
            CONF_LOCAL_VERIFY_SSL: True,
        },
    )
    entry_exp.add_to_hass(hass)
    with patch("custom_components.mahlkoenig_e64_ws.E64WsLocalWssClient", return_value=mock_wss):
        assert await hass.config_entries.async_setup(entry_exp.entry_id)
        await hass.async_block_till_done()

    assert issue_reg.async_get_issue(DOMAIN, f"local_wss_certificate_mismatch_{entry_exp.entry_id}") is None
    exp_issue = issue_reg.async_get_issue(DOMAIN, f"local_wss_certificate_expiring_{entry_exp.entry_id}")
    assert exp_issue is not None
    assert exp_issue.translation_key == "local_wss_certificate_expired"

    # Unload preserves Repairs; async_remove_entry clears them
    assert await hass.config_entries.async_unload(entry_exp.entry_id)
    assert issue_reg.async_get_issue(DOMAIN, f"local_wss_certificate_expiring_{entry_exp.entry_id}") is not None
    await async_remove_entry(hass, entry_exp)
    assert issue_reg.async_get_issue(DOMAIN, f"local_wss_certificate_expiring_{entry_exp.entry_id}") is None

    # 2. Valid pin mismatch -> raises fixable mismatch Repair + scoped mk_tls_reauth -> auto-clears on recovery
    mock_wss.async_fetch_snapshot = AsyncMock(return_value=_sample_wss_snap())
    entry_ok = MockConfigEntry(
        domain=DOMAIN,
        unique_id="valid_pin_e64",
        title="E64 Valid",
        data={
            CONF_ENABLE_CLOUD: False,
            CONF_ENABLE_GBS: False,
            CONF_ENABLE_LOCAL_WSS: True,
            CONF_LOCAL_HOST: "192.168.1.50",
            CONF_LOCAL_PASSWORD: "OwnerPass1",
            CONF_LOCAL_CERTIFICATE: valid_pem,
            CONF_LOCAL_VERIFY_SSL: True,
        },
    )
    entry_ok.add_to_hass(hass)
    with patch("custom_components.mahlkoenig_e64_ws.E64WsLocalWssClient", return_value=mock_wss):
        assert await hass.config_entries.async_setup(entry_ok.entry_id)
        await hass.async_block_till_done()

    mock_wss.async_fetch_snapshot = AsyncMock(side_effect=LocalWssCertificateError("cert rotated"))
    await entry_ok.runtime_data.async_refresh()
    await hass.async_block_till_done()

    mismatch_id = f"local_wss_certificate_mismatch_{entry_ok.entry_id}"
    assert issue_reg.async_get_issue(DOMAIN, mismatch_id) is not None
    tls_reauths = [
        f
        for f in hass.config_entries.flow.async_progress_by_handler(DOMAIN)
        if f.get("context", {}).get("source") == SOURCE_REAUTH
        and f.get("context", {}).get("mk_tls_reauth") is True
    ]
    assert len(tls_reauths) == 1

    # Machine answers with valid pinned cert again -> clears Repair and aborts TLS reauth
    mock_wss.async_fetch_snapshot = AsyncMock(return_value=_sample_wss_snap())
    await entry_ok.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert issue_reg.async_get_issue(DOMAIN, mismatch_id) is None
    assert [
        f
        for f in hass.config_entries.flow.async_progress_by_handler(DOMAIN)
        if f.get("context", {}).get("source") == SOURCE_REAUTH
        and f.get("context", {}).get("mk_tls_reauth") is True
    ] == []

    assert await hass.config_entries.async_unload(entry_ok.entry_id)


# ---------------------------------------------------------------------------
# 4. Reconfigure flow (keep password, certificate_changed, disable path)
# ---------------------------------------------------------------------------


async def test_reconfigure_flow_cert_rotation_and_disable_path(hass: HomeAssistant) -> None:
    """Reconfigure keeps password when left blank, shows old+new fingerprint, and disables paths."""
    old_pem = _gen_cert(cn="e64ws-old")
    new_pem = _gen_cert(cn="e64ws-new")
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="reconf_e64",
        title="Kitchen E64 WS",
        data={
            CONF_ENABLE_CLOUD: True,
            CONF_CLOUD_USERNAME: "barista@example.com",
            CONF_CLOUD_PASSWORD: "secret",
            CONF_ENABLE_GBS: False,
            CONF_ENABLE_LOCAL_WSS: True,
            CONF_LOCAL_HOST: "192.168.1.50",
            CONF_LOCAL_WSS_PORT: 9997,
            CONF_LOCAL_ROLE: "Owner",
            CONF_LOCAL_PASSWORD: "SavedOwnerPassword1",
            CONF_LOCAL_CERTIFICATE: old_pem,
            CONF_LOCAL_VERIFY_SSL: True,
        },
    )
    entry.add_to_hass(hass)

    with (
        patch(
            "custom_components.mahlkoenig_e64_ws.config_flow.async_fetch_grinder_certificates",
            new=AsyncMock(return_value=_fetched(new_pem)),
        ),
        patch(
            "custom_components.mahlkoenig_e64_ws.config_flow.E64WsLocalWssClient.async_fetch_snapshot",
            new=AsyncMock(return_value=_sample_wss_snap()),
        ),
        patch("custom_components.mahlkoenig_e64_ws.async_setup_entry", return_value=True),
    ):
        menu = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": SOURCE_RECONFIGURE, "entry_id": entry.entry_id},
        )
        assert menu["type"] is FlowResultType.MENU
        assert "disable_cloud" in menu["menu_options"]
        assert "disable_local_wss" in menu["menu_options"]

        wss_form = await hass.config_entries.flow.async_configure(
            menu["flow_id"], {"next_step_id": "local_wss"}
        )
        # Leave password blank -> keeps SavedOwnerPassword1; cert changed -> shows certificate_changed
        changed = await hass.config_entries.flow.async_configure(
            wss_form["flow_id"],
            {
                CONF_LOCAL_HOST: "192.168.1.51",
                CONF_LOCAL_WSS_PORT: 9997,
                CONF_LOCAL_ROLE: "Owner",
                CONF_LOCAL_PASSWORD: "",
            },
        )
        assert changed["step_id"] == "certificate_changed"
        assert changed["description_placeholders"]["old_fingerprint"] == parse_certificate_info(old_pem).fingerprint
        assert parse_certificate_info(new_pem).fingerprint in changed["description_placeholders"]["cert_details"]

        done = await hass.config_entries.flow.async_configure(changed["flow_id"], {})
        assert done["type"] is FlowResultType.ABORT
        assert done["reason"] == "reconfigure_successful"
        assert entry.data[CONF_LOCAL_HOST] == "192.168.1.51"
        assert entry.data[CONF_LOCAL_PASSWORD] == "SavedOwnerPassword1"
        assert entry.data[CONF_LOCAL_CERTIFICATE] == new_pem

        # Disable Local WSS via Reconfigure
        menu2 = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": SOURCE_RECONFIGURE, "entry_id": entry.entry_id},
        )
        confirm = await hass.config_entries.flow.async_configure(
            menu2["flow_id"], {"next_step_id": "disable_local_wss"}
        )
        done2 = await hass.config_entries.flow.async_configure(confirm["flow_id"], {})
        assert done2["type"] is FlowResultType.ABORT
        assert done2["reason"] == "reconfigure_successful"
        assert entry.data[CONF_ENABLE_LOCAL_WSS] is False
        assert CONF_LOCAL_CERTIFICATE not in entry.data


# ---------------------------------------------------------------------------
# 5. No reload on data-only update, @callback timers, EventEntity, GbS Repair & MARO v2.2 synergy
# ---------------------------------------------------------------------------


async def test_no_reload_on_data_update_timers_events_gbs_repair_and_maro_synergy(
    hass: HomeAssistant,
    sample_device: dict[str, Any],
    sample_grind_event: dict[str, Any],
) -> None:
    """Verify options-only reload, event-loop timers, EventEntity, GbS bind Repair & MARO v2.2 synergy."""
    expiring_pem = _gen_cert(valid_days=5)
    mock_wss = MagicMock()
    mock_wss.host = "192.168.1.50"
    mock_wss.async_fetch_snapshot = AsyncMock(return_value=_sample_wss_snap())

    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="full_v110_test",
        title="Kitchen E64 WS",
        data={
            CONF_DEVICE_NAME: "Kitchen E64 WS",
            CONF_ENABLE_CLOUD: True,
            CONF_CLOUD_USERNAME: "barista@example.com",
            CONF_CLOUD_PASSWORD: "secret",
            CONF_ENABLE_GBS: True,
            CONF_GBS_PORT: 8099,
            CONF_MARO_AUTO_SYNC: True,
            CONF_ENABLE_LOCAL_WSS: True,
            CONF_LOCAL_HOST: "192.168.1.50",
            CONF_LOCAL_PASSWORD: "OwnerPass1",
            CONF_LOCAL_CERTIFICATE: expiring_pem,
            CONF_LOCAL_VERIFY_SSL: True,
        },
        options={CONF_SCAN_INTERVAL: 60},
    )
    entry.add_to_hass(hass)

    with (
        patch("custom_components.mahlkoenig_e64_ws.sync_api.MahlkoenigSyncApiClient.async_get_devices", new=AsyncMock(return_value=[sample_device])),
        patch("custom_components.mahlkoenig_e64_ws.sync_api.MahlkoenigSyncApiClient.async_get_grind_events", new=AsyncMock(return_value=[sample_grind_event])),
        patch("custom_components.mahlkoenig_e64_ws.sync_api.MahlkoenigSyncApiClient.async_get_shot_history", new=AsyncMock(return_value=[])),
        patch("custom_components.mahlkoenig_e64_ws.sync_api.MahlkoenigSyncApiClient.async_find_device_brew_events", new=AsyncMock(return_value=[])),
        patch("custom_components.mahlkoenig_e64_ws.sync_api.MahlkoenigSyncApiClient.async_get_error_events", new=AsyncMock(return_value=[])),
        patch("custom_components.mahlkoenig_e64_ws.sync_api.MahlkoenigSyncApiClient.async_get_quick_stats", new=AsyncMock(return_value={"totalGrinds": 50})),
        patch("custom_components.mahlkoenig_e64_ws.sync_api.MahlkoenigSyncApiClient.async_get_unread_notification_count", new=AsyncMock(return_value=0)),
        patch("custom_components.mahlkoenig_e64_ws.sync_api.MahlkoenigSyncApiClient.async_get_notifications", new=AsyncMock(return_value=[])),
        patch("custom_components.mahlkoenig_e64_ws.sync_api.MahlkoenigSyncApiClient.async_get_cloud_recipes", new=AsyncMock(return_value=[])),
        patch("custom_components.mahlkoenig_e64_ws.sync_api.MahlkoenigSyncApiClient.async_get_device_recipe_slots", new=AsyncMock(return_value=[])),
        patch("custom_components.mahlkoenig_e64_ws.sync_api.MahlkoenigSyncApiClient.async_get_recipe_threshold", new=AsyncMock(return_value=None)),
        patch("custom_components.mahlkoenig_e64_ws.sync_api.MahlkoenigSyncApiClient.async_get_device_settings", new=AsyncMock(return_value=None)),
        patch("custom_components.mahlkoenig_e64_ws.sync_api.MahlkoenigSyncApiClient.async_get_firmware_releases", new=AsyncMock(return_value=[])),
        patch("custom_components.mahlkoenig_e64_ws.E64WsLocalWssClient", return_value=mock_wss),
        patch("custom_components.mahlkoenig_e64_ws.gbs_server.LocalGbsHttpServer.async_start", new=AsyncMock(return_value=False)),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        issue_reg = ir.async_get(hass)
        # GbS bind failure created Repair warning
        assert issue_reg.async_get_issue(DOMAIN, f"gbs_port_bind_failed_{entry.entry_id}") is not None

        # Data-only & direct options updates must NOT trigger redundant reloads (OptionsFlowWithReload handles UI reloads)
        with patch.object(hass.config_entries, "async_reload", new=AsyncMock()) as mock_reload:
            hass.config_entries.async_update_entry(entry, data={**entry.data, CONF_DEVICE_NAME: "Renamed"})
            await hass.async_block_till_done()
            mock_reload.assert_not_called()

        # Native EventEntity triggers on GbS shot report AFTER state update, without entry_id/grinder_ip
        coord = entry.runtime_data
        coord.arm_gbs_shot()
        coord.report_gbs_shot(duration_s=28.5, weight_g=38.0, source="maro_model_1")
        await hass.async_block_till_done()
        ev = hass.states.get("event.kitchen_e64_ws_grind_event")
        assert ev is not None
        assert ev.attributes.get("event_type") == "gbs_shot_reported"
        assert ev.attributes.get("duration_s") == 28.5
        assert "entry_id" not in ev.attributes
        assert "grinder_ip" not in ev.attributes

        # MARO v2.2 Local-only coordinator is skipped; Cloud-enabled coordinator is checked on brewing->idle!
        local_only_maro = MagicMock(cloud_enabled=False, last_update_success=True)
        local_only_maro.async_check_for_new_shot = AsyncMock()
        hybrid_maro = MagicMock(cloud_enabled=True, last_update_success=True)
        hybrid_maro.async_check_for_new_shot = AsyncMock()
        hass.data["maro_model_1"] = {
            "coordinators": {"local": local_only_maro, "hybrid": hybrid_maro}
        }
        coord._maro_fast_poll_initial_delay_s = 0.0
        coord._maro_fast_poll_interval_s = 0.01
        coord._maro_fast_poll_max_attempts = 1
        coord.arm_gbs_shot()
        hass.bus.async_fire(
            EVENT_MARO_STATUS_CHANGED,
            {"old_status": "brewing", "new_status": "idle"},
        )
        await hass.async_block_till_done()
        hybrid_maro.async_check_for_new_shot.assert_awaited()
        local_only_maro.async_check_for_new_shot.assert_not_called()

        # Daily cert check & midnight rollover timers execute cleanly on the event loop
        cert_issue_id = f"local_wss_certificate_expiring_{entry.entry_id}"
        ir.async_delete_issue(hass, DOMAIN, cert_issue_id)
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(days=1, seconds=10))
        await hass.async_block_till_done()
        assert issue_reg.async_get_issue(DOMAIN, cert_issue_id) is not None

        next_midnight = (dt_util.now() + timedelta(days=2)).replace(
            hour=0, minute=0, second=5, microsecond=0
        )
        async_fire_time_changed(hass, next_midnight)
        await hass.async_block_till_done()

    assert await hass.config_entries.async_unload(entry.entry_id)


# ---------------------------------------------------------------------------
# 6. Blueprint Schema, BlueprintInputs Substitution & Jinja Render Validation
# ---------------------------------------------------------------------------


def test_all_blueprints_validate_and_render_templates(hass: HomeAssistant) -> None:
    """Validate all 3 blueprints against HA AUTOMATION_BLUEPRINT_SCHEMA and Jinja templates."""
    bp_dir = Path("blueprints/automation/mahlkoenig_e64_ws")
    yamls = sorted(bp_dir.glob("*.yaml"))
    assert len(yamls) == 3

    for bp_path in yamls:
        raw = load_yaml(str(bp_path))
        bp = Blueprint(
            raw,
            expected_domain="automation",
            path=str(bp_path),
            schema=AUTOMATION_BLUEPRINT_SCHEMA,
        )
        bp.validate()
        if bp_path.name == "maro_model_1_gbs_sync.yaml":
            inputs = BlueprintInputs(
                bp,
                {
                    "use_blueprint": {
                        "path": "mahlkoenig_e64_ws/maro_model_1_gbs_sync.yaml",
                        "input": {
                            "only_when_gbs_running": True,
                            "gbs_shot_running_sensor": "binary_sensor.e64_gbs_shot_running",
                            "notify_device": "notify.mobile_app_phone",
                        },
                    }
                },
            )
            inputs.validate()
            resolved = inputs.async_substitute()
            for cond in resolved["conditions"]:
                tpl_str = cond["value_template"]
                assert "!input" not in tpl_str
                template_helper.Template(tpl_str, hass).ensure_valid()
            choose_cond = resolved["actions"][1]["choose"][0]["conditions"][0]["value_template"]
            assert "!input" not in choose_cond
            template_helper.Template(choose_cond, hass).ensure_valid()
        elif bp_path.name == "generic_scale_or_machine_gbs_sync.yaml":
            inputs = BlueprintInputs(
                bp,
                {
                    "use_blueprint": {
                        "path": "mahlkoenig_e64_ws/generic_scale_or_machine_gbs_sync.yaml",
                        "input": {
                            "brew_active_sensor": "binary_sensor.espresso_brewing",
                            "shot_duration_sensor": "sensor.scale_shot_time",
                            "yield_weight_sensor": "sensor.scale_weight",
                            "only_when_gbs_running": True,
                            "gbs_shot_running_sensor": "binary_sensor.e64_gbs_shot_running",
                            "settle_delay_seconds": 2,
                        },
                    }
                },
            )
            inputs.validate()
            resolved = inputs.async_substitute()
            for cond in resolved["conditions"]:
                tpl_str = cond["value_template"]
                assert "!input" not in tpl_str
                template_helper.Template(tpl_str, hass).ensure_valid()
            action_cond = resolved["actions"][1]["value_template"]
            assert "!input" not in action_cond
            template_helper.Template(action_cond, hass).ensure_valid()


# ---------------------------------------------------------------------------
# 7. Fable Regression Tests: H1 (2-cert TOFU), H2/M6 (Options single source of truth),
#    M3 (EventEntity after sensor update), M4 (GbS snapshot), M5 (no self-cancel)
# ---------------------------------------------------------------------------


async def test_two_cert_bundle_wss_port_change_prompts_tofu_and_displays_both_certs(
    hass: HomeAssistant,
) -> None:
    """H1 regression: if :443 is unchanged but :9997 presents a new cert, MUST show TOFU with both."""
    cert_a = _gen_cert(cn="e64ws-443")
    cert_b = _gen_cert(cn="e64ws-9997-attacker")
    fp_a = parse_certificate_info(cert_a).fingerprint
    fp_b = parse_certificate_info(cert_b).fingerprint

    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="h1_two_cert",
        title="E64 Two Cert",
        data={
            CONF_ENABLE_CLOUD: False,
            CONF_ENABLE_GBS: False,
            CONF_ENABLE_LOCAL_WSS: True,
            CONF_LOCAL_HOST: "192.168.1.50",
            CONF_LOCAL_WSS_PORT: 9997,
            CONF_LOCAL_ROLE: "Owner",
            CONF_LOCAL_PASSWORD: "OwnerPass1",
            CONF_LOCAL_CERTIFICATE: cert_a,
            CONF_LOCAL_VERIFY_SSL: True,
        },
    )
    entry.add_to_hass(hass)

    two_certs = [
        FetchedCertificate(port=443, pem=cert_a, info=parse_certificate_info(cert_a)),
        FetchedCertificate(port=9997, pem=cert_b, info=parse_certificate_info(cert_b)),
    ]
    with (
        patch(
            "custom_components.mahlkoenig_e64_ws.config_flow.async_fetch_grinder_certificates",
            new=AsyncMock(return_value=two_certs),
        ),
        patch(
            "custom_components.mahlkoenig_e64_ws.config_flow.E64WsLocalWssClient.async_fetch_snapshot",
            new=AsyncMock(return_value=_sample_wss_snap()),
        ),
        patch("custom_components.mahlkoenig_e64_ws.async_setup_entry", return_value=True),
    ):
        flow = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": SOURCE_REAUTH, "entry_id": entry.entry_id, "mk_tls_reauth": True},
        )
        assert flow["step_id"] == "local_wss"
        res = await hass.config_entries.flow.async_configure(
            flow["flow_id"],
            {
                CONF_LOCAL_HOST: "192.168.1.50",
                CONF_LOCAL_WSS_PORT: 9997,
                CONF_LOCAL_ROLE: "Owner",
                CONF_LOCAL_PASSWORD: "",
            },
        )
        # MUST NOT silently skip TOFU and pin cert_b!
        assert res["type"] is FlowResultType.FORM
        assert res["step_id"] == "certificate_changed"
        details = res["description_placeholders"]["cert_details"]
        assert "Port 443 *(unchanged)*" in details
        assert "Port 9997 *(NEW)*" in details
        assert fp_a in details
        assert fp_b in details
        assert cert_b not in entry.data[CONF_LOCAL_CERTIFICATE]

        done = await hass.config_entries.flow.async_configure(res["flow_id"], {})
        assert done["type"] is FlowResultType.ABORT
        assert done["reason"] == "reauth_successful"
        assert cert_a.strip() in entry.data[CONF_LOCAL_CERTIFICATE]
        assert cert_b.strip() in entry.data[CONF_LOCAL_CERTIFICATE]


async def test_options_flow_and_entity_writes_share_single_source_of_truth(
    hass: HomeAssistant,
) -> None:
    """H2 & M6 regression: OptionsFlowWithReload changes are NOT reverted by entity restore."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="h2_options_truth",
        title="E64 Options",
        data={
            CONF_ENABLE_CLOUD: False,
            CONF_ENABLE_GBS: True,
            CONF_GBS_PORT: 8098,
            CONF_LOCAL_HOST: "192.0.2.25",
            CONF_MARO_AUTO_SYNC: True,
            CONF_ENABLE_LOCAL_WSS: False,
        },
        options={
            CONF_SCAN_INTERVAL: 60,
            CONF_GBS_FINISHING_HOLD: 6.0,
            CONF_GBS_SHOT_WINDOW: 180,
            CONF_MARO_AUTO_SYNC: True,
        },
    )
    entry.add_to_hass(hass)

    with patch("custom_components.mahlkoenig_e64_ws.gbs_server.LocalGbsHttpServer.async_start", new=AsyncMock(return_value=True)):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        assert entry.runtime_data.gbs_machine.finishing_hold_s == 6.0
        assert entry.runtime_data.maro_auto_sync is True

        # Change options via OptionsFlowWithReload -> triggers reload, new values MUST stick!
        opt = await hass.config_entries.options.async_init(entry.entry_id)
        done = await hass.config_entries.options.async_configure(
            opt["flow_id"],
            {
                CONF_SCAN_INTERVAL: 60,
                "stats_scan_interval": 300,
                CONF_BURR_HEALTH_THRESHOLD: 15,
                CONF_ENABLE_GBS: True,
                CONF_GBS_PORT: 8098,
                CONF_MARO_AUTO_SYNC: False,
                CONF_GBS_FINISHING_HOLD: 20.0,
                CONF_GBS_SHOT_WINDOW: 300,
                "gbs_accept_browser_headers": False,
            },
        )
        await hass.async_block_till_done()
        assert done["type"] is FlowResultType.CREATE_ENTRY
        assert entry.runtime_data.gbs_machine.finishing_hold_s == 20.0
        assert entry.runtime_data.gbs_machine.shot_window_s == 300
        assert entry.runtime_data.maro_auto_sync is False

        # Toggling the switch entity persists into entry.options WITHOUT reloading!
        ent_reg = er.async_get(hass)
        maro_switch_id = next(
            e.entity_id
            for e in er.async_entries_for_config_entry(ent_reg, entry.entry_id)
            if e.unique_id.endswith("switch_maro_auto_sync")
        )
        with patch.object(hass.config_entries, "async_reload", new=AsyncMock()) as mock_reload:
            await hass.services.async_call(
                "switch",
                "turn_on",
                {"entity_id": maro_switch_id},
                blocking=True,
            )
            mock_reload.assert_not_called()
            assert entry.options[CONF_MARO_AUTO_SYNC] is True
            assert entry.runtime_data.maro_auto_sync is True

    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_fast_poll_does_not_self_cancel_maro_refresh_and_gbs_snapshot_not_clobbered(
    hass: HomeAssistant,
) -> None:
    """M4 & M5 regression: fast-poll never cancels itself mid-MARO refresh; mid-poll knob press preserved."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="m4_m5_test",
        title="E64 Sync",
        data={
            CONF_ENABLE_CLOUD: False,
            CONF_ENABLE_GBS: True,
            CONF_GBS_PORT: 8097,
            CONF_LOCAL_HOST: "192.0.2.25",
            CONF_MARO_AUTO_SYNC: True,
            CONF_ENABLE_LOCAL_WSS: False,
        },
    )
    entry.add_to_hass(hass)

    with patch("custom_components.mahlkoenig_e64_ws.gbs_server.LocalGbsHttpServer.async_start", new=AsyncMock(return_value=True)):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        coord = entry.runtime_data
        coord._maro_fast_poll_initial_delay_s = 0.0
        coord._maro_fast_poll_interval_s = 0.01
        coord._maro_fast_poll_max_attempts = 2

        maro_finished_after_event = False

        async def _maro_check() -> None:
            nonlocal maro_finished_after_event
            # Fires maro_model_1_new_shot synchronously, which calls report_gbs_shot -> _stop_maro_fast_poll
            hass.bus.async_fire(EVENT_MARO_NEW_SHOT, {"duration_s": 28.0, "yield_g": 38.0})
            await asyncio.sleep(0)  # Must NOT raise CancelledError!
            maro_finished_after_event = True

        fake_maro = MagicMock(cloud_enabled=True, last_update_success=True)
        fake_maro.async_check_for_new_shot = AsyncMock(side_effect=_maro_check)
        hass.data["maro_model_1"] = {"coordinators": {"m1": fake_maro}}

        coord.arm_gbs_shot()
        await hass.async_block_till_done()
        assert maro_finished_after_event is True
        assert coord.gbs_machine.last_shot_record is not None
        assert coord.gbs_machine.last_shot_record.weight_g == 38.0

    assert await hass.config_entries.async_unload(entry.entry_id)

