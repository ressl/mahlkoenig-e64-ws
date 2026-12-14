"""Tests for the multi-path Config Flow, Reauth Flow, and Options Flow."""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from unittest.mock import AsyncMock, patch

import aiohttp
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from homeassistant import config_entries
from homeassistant.components.repairs import repairs_flow_manager
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
import pytest

from custom_components.mahlkoenig_e64_ws.const import (
    CONF_CLOUD_PASSWORD,
    CONF_CLOUD_USERNAME,
    CONF_COMPANY_ID,
    CONF_DEVICE_ID,
    CONF_DEVICE_NAME,
    CONF_DEVICE_SERIAL,
    CONF_ENABLE_CLOUD,
    CONF_ENABLE_GBS,
    CONF_ENABLE_LOCAL_WSS,
    CONF_GBS_BIND_HOST,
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
    CONF_STORE_ID,
    CONF_STORE_NAME,
    DOMAIN,
)
from custom_components.mahlkoenig_e64_ws.local_wss import LocalWssAuthError, LocalWssSnapshot
from custom_components.mahlkoenig_e64_ws.sync_api import (
    MahlkoenigAuthError,
    SyncDiscoveryResult,
)
from custom_components.mahlkoenig_e64_ws.tls import (
    FetchedCertificate,
    parse_certificate_info,
)
from tests.ha import MockConfigEntry


def _gen_test_cert(cn: str = "e64ws-local") -> str:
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


def _fetched(pem: str, port: int = 443) -> list[FetchedCertificate]:
    return [FetchedCertificate(port=port, pem=pem, info=parse_certificate_info(pem))]


@pytest.mark.parametrize("login_ok", [True, False])
async def test_local_login_session_lifetime(hass: HomeAssistant, login_ok: bool) -> None:
    """Keep the session private through serial fallback and detach on every exit."""
    from custom_components.mahlkoenig_e64_ws.config_flow import MahlkoenigE64WsConfigFlow

    flow = MahlkoenigE64WsConfigFlow()
    flow.hass = hass
    shared = async_get_clientsession(hass)
    with patch("custom_components.mahlkoenig_e64_ws.config_flow.E64WsLocalWssClient") as factory:
        async def snapshot(**kwargs: Any) -> LocalWssSnapshot:
            session = factory.call_args.args[0]
            assert session is not shared
            assert isinstance(session.cookie_jar, aiohttp.DummyCookieJar)
            assert not session.closed
            if not login_ok:
                raise LocalWssAuthError("login rejected")
            return LocalWssSnapshot()

        async def version() -> dict[str, str]:
            assert not factory.call_args.args[0].closed
            return {"board_serial": "TEST-BOARD"}

        factory.return_value.async_fetch_snapshot = snapshot
        factory.return_value.async_get_version_info = version
        error, _ = await flow._async_test_and_store_local_wss(
            host="grinder.example", port=9997, role="Owner", password="test", pem_bundle=None
        )
        assert factory.call_args.args[0].closed
    assert not shared.closed
    assert error == (None if login_ok else "invalid_local_auth")
    assert flow._data.get(CONF_DEVICE_SERIAL) == ("TEST-BOARD" if login_ok else None)


@pytest.mark.asyncio
async def test_config_flow_requires_at_least_one_mode(hass: HomeAssistant) -> None:
    """Verify disabling all 3 communication paths yields no_mode_selected error."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_DEVICE_NAME: "My E64",
            CONF_ENABLE_CLOUD: False,
            CONF_ENABLE_GBS: False,
            CONF_ENABLE_LOCAL_WSS: False,
        },
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "no_mode_selected"}


async def test_gbs_only_requires_grinder_address(hass: HomeAssistant) -> None:
    """Configure a local-only grinder with no WSS login or cloud account."""
    manager = hass.config_entries.flow
    result = await manager.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    result = await manager.async_configure(
        result["flow_id"],
        {CONF_ENABLE_CLOUD: False, CONF_ENABLE_GBS: True, CONF_ENABLE_LOCAL_WSS: False},
    )
    assert result["step_id"] == "gbs"
    assert CONF_LOCAL_HOST in result["data_schema"].schema
    for invalid in ("", "0.0.0.0", "::", "bad host", "192.0.2.999", "bad..local"):
        result = await manager.async_configure(result["flow_id"], {CONF_LOCAL_HOST: invalid})
        assert result["errors"] == {CONF_LOCAL_HOST: "invalid_host"}
    with patch("custom_components.mahlkoenig_e64_ws.async_setup_entry", return_value=True):
        done = await manager.async_configure(
            result["flow_id"],
            {CONF_LOCAL_HOST: " Grinder.Example ", CONF_GBS_BIND_HOST: "192.0.2.10"},
        )
    assert done["type"] is FlowResultType.CREATE_ENTRY
    assert done["data"][CONF_LOCAL_HOST] == "grinder.example"
    assert done["data"][CONF_GBS_BIND_HOST] == "192.0.2.10"
    assert CONF_LOCAL_PASSWORD not in done["data"]


async def test_gbs_reconfigure_shares_wss_host_and_keeps_it_on_disable(hass: HomeAssistant) -> None:
    """Only WSS can change the common address while both paths are active."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_LOCAL_HOST: "192.0.2.20",
            CONF_ENABLE_LOCAL_WSS: True,
            CONF_LOCAL_PASSWORD: "test-password",
            CONF_ENABLE_GBS: False,
        },
        options={CONF_GBS_BIND_HOST: "192.0.2.12"},
    )
    entry.add_to_hass(hass)
    manager = hass.config_entries.flow
    context = {"source": config_entries.SOURCE_RECONFIGURE, "entry_id": entry.entry_id}
    with patch("custom_components.mahlkoenig_e64_ws.async_setup_entry", return_value=True):
        menu = await manager.async_init(DOMAIN, context=context.copy())
        form = await manager.async_configure(menu["flow_id"], {"next_step_id": "gbs"})
        assert CONF_LOCAL_HOST not in form["data_schema"].schema
        await manager.async_configure(form["flow_id"], {CONF_GBS_BIND_HOST: "192.0.2.10"})
        assert entry.data[CONF_LOCAL_HOST] == "192.0.2.20"
        assert entry.data[CONF_GBS_BIND_HOST] == "192.0.2.10"
        assert CONF_GBS_BIND_HOST not in entry.options
        menu = await manager.async_init(DOMAIN, context=context.copy())
        form = await manager.async_configure(menu["flow_id"], {"next_step_id": "disable_local_wss"})
        await manager.async_configure(form["flow_id"], {})
        assert not entry.data[CONF_ENABLE_LOCAL_WSS]
        assert CONF_LOCAL_PASSWORD not in entry.data
        assert entry.data[CONF_LOCAL_HOST] == "192.0.2.20"
        menu = await manager.async_init(DOMAIN, context=context.copy())
        form = await manager.async_configure(menu["flow_id"], {"next_step_id": "gbs"})
        assert form["data_schema"]({})[CONF_LOCAL_HOST] == "192.0.2.20"
        await manager.async_configure(form["flow_id"], {CONF_LOCAL_HOST: "192.0.2.21"})
        assert entry.data[CONF_LOCAL_HOST] == "192.0.2.21"


async def test_gbs_legacy_repair(hass: HomeAssistant, socket_enabled: None) -> None:
    """Pause an old entry until its owner configures the grinder in Repairs."""
    assert await async_setup_component(hass, "repairs", {})
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="gbs_80",
        data={CONF_GBS_PORT: 0, CONF_GBS_BIND_HOST: "127.0.0.1"},
        options={CONF_ENABLE_GBS: True},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert not entry.runtime_data.gbs_server.running
    assert not entry.runtime_data.gbs_enabled
    registry = ir.async_get(hass)
    issue_id = f"gbs_host_required_{entry.entry_id}"
    assert registry.async_get_issue(DOMAIN, issue_id).is_fixable
    assert registry.async_get_issue(DOMAIN, f"gbs_port_bind_failed_{entry.entry_id}") is None
    manager = repairs_flow_manager(hass)
    result = await manager.async_init(
        DOMAIN, context={"issue_id": issue_id}, data={"issue_id": issue_id}
    )
    assert result["type"] is FlowResultType.FORM
    result = await manager.async_configure(result["flow_id"], {CONF_LOCAL_HOST: "0.0.0.0"})
    assert result["errors"] == {CONF_LOCAL_HOST: "invalid_host"}
    assert not entry.runtime_data.gbs_server.running
    result = await manager.async_configure(result["flow_id"], {CONF_LOCAL_HOST: "192.0.2.20"})
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.runtime_data.gbs_server.running
    assert entry.runtime_data.gbs_server.grinder_host == "192.0.2.20"
    assert entry.unique_id == "gbs_80"
    assert registry.async_get_issue(DOMAIN, issue_id) is None
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_options_require_host_and_keep_one_path(hass: HomeAssistant) -> None:
    """Options must not leave GbS unconfigured or disable every path."""
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_ENABLE_GBS: True})
    entry.add_to_hass(hass)
    manager = hass.config_entries.options
    form = await manager.async_init(entry.entry_id)
    result = await manager.async_configure(form["flow_id"], {CONF_ENABLE_GBS: True})
    assert result["errors"] == {CONF_ENABLE_GBS: "gbs_host_required"}
    result = await manager.async_configure(form["flow_id"], {CONF_ENABLE_GBS: False})
    assert result["errors"] == {"base": "no_mode_selected"}
    assert not entry.options


@pytest.mark.parametrize("manual_store", [False, True])
async def test_cloud_grinder_selection(hass: HomeAssistant, manual_store: bool) -> None:
    """Do not silently pick a grinder when a store has more than one."""
    manager = hass.config_entries.flow
    flow = await manager.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    form = await manager.async_configure(
        flow["flow_id"],
        {
            CONF_DEVICE_NAME: "Bar",
            CONF_ENABLE_CLOUD: True,
            CONF_ENABLE_GBS: False,
            CONF_ENABLE_LOCAL_WSS: False,
        },
    )
    assert form["step_id"] == "cloud"
    credentials = {CONF_CLOUD_USERNAME: "bar@example.com", CONF_CLOUD_PASSWORD: "test"}
    discovery = SyncDiscoveryResult(
        stores=[{"storeId": 1}] if manual_store else [{"storeId": 1}, {"storeId": 2}],
        devices=[
            {"storeId": 1, "deviceId": "first"},
            {"store": {"storeId": 1}, "deviceId": "second", "serial": "TEST2", "name": "E64"},
        ],
    )
    with (
        patch(
            "custom_components.mahlkoenig_e64_ws.config_flow.MahlkoenigSyncApiClient.async_discover_account",
            return_value=discovery,
        ) as discover,
        patch("custom_components.mahlkoenig_e64_ws.async_setup_entry", return_value=True),
    ):
        for invalid in ("0", "-1", "1.1", "²"):
            error = await manager.async_configure(
                form["flow_id"], {**credentials, CONF_STORE_ID: invalid}
            )
            assert error["errors"] == {CONF_STORE_ID: "invalid_store_id"}
        discover.assert_not_awaited()
        select = await manager.async_configure(
            form["flow_id"], {**credentials, CONF_STORE_ID: "1" if manual_store else ""}
        )
        assert select["step_id"] == "cloud_select"
        if not manual_store:
            mismatch = await manager.async_configure(
                select["flow_id"], {CONF_STORE_ID: "2", CONF_DEVICE_ID: "second"}
            )
            assert mismatch["errors"] == {CONF_DEVICE_ID: "store_device_mismatch"}
        done = await manager.async_configure(
            select["flow_id"], {CONF_STORE_ID: "1", CONF_DEVICE_ID: "second"}
        )
    assert done["type"] is FlowResultType.CREATE_ENTRY
    assert done["data"][CONF_DEVICE_ID] == "second"
    assert done["data"][CONF_DEVICE_SERIAL] == "TEST2"
    assert done["data"][CONF_DEVICE_NAME] == "Bar"
    assert done["data"][CONF_STORE_ID] == 1


async def test_cloud_reconfigure_preserves_grinder_identity(hass: HomeAssistant) -> None:
    """Refuse a different device and clear metadata absent from the new profile."""
    data = {
        CONF_ENABLE_CLOUD: True,
        CONF_CLOUD_USERNAME: "old@example.com",
        CONF_CLOUD_PASSWORD: "old",
        CONF_COMPANY_ID: 1,
        CONF_STORE_ID: 2,
        CONF_STORE_NAME: "Old store",
        CONF_DEVICE_ID: "original",
    }
    entry = MockConfigEntry(domain=DOMAIN, unique_id="original", data=data)
    entry.add_to_hass(hass)
    manager = hass.config_entries.flow
    with (
        patch(
            "custom_components.mahlkoenig_e64_ws.config_flow.MahlkoenigSyncApiClient.async_discover_account",
            side_effect=[
                SyncDiscoveryResult(devices=[{"deviceId": "other"}]),
                SyncDiscoveryResult(devices=[{"deviceId": "original"}]),
            ],
        ),
        patch("custom_components.mahlkoenig_e64_ws.async_setup_entry", return_value=True),
    ):
        for reason in ("grinder_not_found", "reconfigure_successful"):
            menu = await manager.async_init(
                DOMAIN,
                context={"source": config_entries.SOURCE_RECONFIGURE, "entry_id": entry.entry_id},
            )
            form = await manager.async_configure(menu["flow_id"], {"next_step_id": "cloud"})
            done = await manager.async_configure(
                form["flow_id"],
                {CONF_CLOUD_USERNAME: "new@example.com", CONF_CLOUD_PASSWORD: "new", CONF_STORE_ID: ""},
            )
            assert done["reason"] == reason
            if reason == "grinder_not_found":
                assert entry.data == data
    assert entry.data[CONF_DEVICE_ID] == "original"
    assert entry.data[CONF_CLOUD_USERNAME] == "new@example.com"
    assert not {CONF_STORE_ID, CONF_COMPANY_ID, CONF_STORE_NAME}.intersection(entry.data)


@pytest.mark.asyncio
async def test_config_flow_all_three_paths(
    hass: HomeAssistant, sample_device: dict[str, Any]
) -> None:
    """Verify walking through user -> cloud -> local_wss -> gbs creates a unified entry."""
    discovery = SyncDiscoveryResult(
        company_id=1001,
        stores=[{"storeId": 3868, "info": {"name": "Home Bar"}}],
        devices=[sample_device],
    )
    wss_snap = LocalWssSnapshot(
        connected=True,
        live_dd_um=312,
        machine_info={"data": {"serial": "E64WS-2026-0042"}},
    )

    test_pem = _gen_test_cert()
    with (
        patch(
            "custom_components.mahlkoenig_e64_ws.config_flow.MahlkoenigSyncApiClient.async_discover_account",
            new=AsyncMock(return_value=discovery),
        ),
        patch(
            "custom_components.mahlkoenig_e64_ws.config_flow.async_fetch_grinder_certificates",
            new=AsyncMock(return_value=_fetched(test_pem)),
        ),
        patch(
            "custom_components.mahlkoenig_e64_ws.config_flow.E64WsLocalWssClient.async_fetch_snapshot",
            new=AsyncMock(return_value=wss_snap),
        ),
        patch(
            "custom_components.mahlkoenig_e64_ws.async_setup_entry",
            return_value=True,
        ),
    ):
        res = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        res = await hass.config_entries.flow.async_configure(
            res["flow_id"],
            {
                CONF_DEVICE_NAME: "Mahlkönig E64 WS",
                CONF_ENABLE_CLOUD: True,
                CONF_ENABLE_GBS: True,
                CONF_ENABLE_LOCAL_WSS: True,
            },
        )
        assert res["step_id"] == "cloud"

        res = await hass.config_entries.flow.async_configure(
            res["flow_id"],
            {
                CONF_CLOUD_USERNAME: "barista@example.com",
                CONF_CLOUD_PASSWORD: "secret",
                CONF_STORE_ID: "",
            },
        )
        assert res["step_id"] == "local_wss"

        res = await hass.config_entries.flow.async_configure(
            res["flow_id"],
            {
                CONF_LOCAL_HOST: "192.168.1.50",
                CONF_LOCAL_WSS_PORT: 9997,
                CONF_LOCAL_ROLE: "Owner",
                CONF_LOCAL_PASSWORD: "owner-secret",
            },
        )
        assert res["type"] is FlowResultType.FORM
        assert res["step_id"] == "trust_certificate"
        assert (
            parse_certificate_info(test_pem).fingerprint
            in res["description_placeholders"]["cert_details"]
        )

        res = await hass.config_entries.flow.async_configure(res["flow_id"], {})
        assert res["step_id"] == "gbs"
        assert CONF_LOCAL_HOST not in res["data_schema"].schema

        res = await hass.config_entries.flow.async_configure(
            res["flow_id"],
            {
                CONF_GBS_BIND_HOST: "0.0.0.0",
                CONF_GBS_PORT: 8088,
                CONF_MARO_AUTO_SYNC: True,
                CONF_GBS_FINISHING_HOLD: 6.0,
                CONF_GBS_SHOT_WINDOW: 180,
            },
        )
    assert res["type"] is FlowResultType.CREATE_ENTRY
    assert res["data"][CONF_STORE_ID] == 3868
    assert res["data"][CONF_COMPANY_ID] == 1001
    assert res["data"][CONF_DEVICE_ID] == "dev-e64-001"
    assert res["data"][CONF_GBS_PORT] == 8088
    assert res["data"][CONF_LOCAL_HOST] == "192.168.1.50"
    assert res["data"][CONF_LOCAL_CERTIFICATE] == test_pem
    assert res["data"][CONF_LOCAL_VERIFY_SSL] is True


@pytest.mark.asyncio
async def test_config_flow_auth_errors_and_reauth(hass: HomeAssistant) -> None:
    """Verify Cloud & Local WSS auth errors and Reauth flow password update."""
    with patch(
        "custom_components.mahlkoenig_e64_ws.config_flow.MahlkoenigSyncApiClient.async_discover_account",
        new=AsyncMock(side_effect=MahlkoenigAuthError("rejected")),
    ):
        res = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        res = await hass.config_entries.flow.async_configure(
            res["flow_id"],
            {
                CONF_DEVICE_NAME: "E64",
                CONF_ENABLE_CLOUD: True,
                CONF_ENABLE_GBS: False,
                CONF_ENABLE_LOCAL_WSS: False,
            },
        )
        res = await hass.config_entries.flow.async_configure(
            res["flow_id"],
            {CONF_CLOUD_USERNAME: "a@b.c", CONF_CLOUD_PASSWORD: "bad", CONF_STORE_ID: ""},
        )
        assert res["errors"] == {"base": "invalid_auth"}

    # Local WSS invalid auth (only tested AFTER user confirms TOFU certificate!)
    test_pem = _gen_test_cert()
    with (
        patch(
            "custom_components.mahlkoenig_e64_ws.config_flow.async_fetch_grinder_certificates",
            new=AsyncMock(return_value=_fetched(test_pem)),
        ),
        patch(
            "custom_components.mahlkoenig_e64_ws.config_flow.E64WsLocalWssClient.async_fetch_snapshot",
            new=AsyncMock(side_effect=LocalWssAuthError("wrong password")),
        ),
    ):
        res = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        res = await hass.config_entries.flow.async_configure(
            res["flow_id"],
            {
                CONF_DEVICE_NAME: "E64 Local",
                CONF_ENABLE_CLOUD: False,
                CONF_ENABLE_GBS: False,
                CONF_ENABLE_LOCAL_WSS: True,
            },
        )
        res = await hass.config_entries.flow.async_configure(
            res["flow_id"],
            {
                CONF_LOCAL_HOST: "192.168.1.50",
                CONF_LOCAL_WSS_PORT: 9997,
                CONF_LOCAL_ROLE: "Owner",
                CONF_LOCAL_PASSWORD: "bad",
            },
        )
        assert res["step_id"] == "trust_certificate"
        res = await hass.config_entries.flow.async_configure(res["flow_id"], {})
        assert res["step_id"] == "local_wss"
        assert res["errors"] == {"base": "invalid_local_auth"}

    # Reauth flow updates stored Sync Cloud password
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="dev-e64-001",
        data={
            CONF_ENABLE_CLOUD: True,
            CONF_CLOUD_USERNAME: "barista@example.com",
            CONF_CLOUD_PASSWORD: "old-password",
            CONF_STORE_ID: 3868,
        },
    )
    entry.add_to_hass(hass)

    with (
        patch(
            "custom_components.mahlkoenig_e64_ws.config_flow.MahlkoenigSyncApiClient.async_login",
            new=AsyncMock(return_value="fresh-jwt"),
        ),
        patch(
            "custom_components.mahlkoenig_e64_ws.async_setup_entry",
            return_value=True,
        ),
    ):
        reauth_res = await entry.start_reauth_flow(hass)
        assert reauth_res["step_id"] == "reauth_confirm"
        done = await hass.config_entries.flow.async_configure(
            reauth_res["flow_id"],
            {CONF_CLOUD_PASSWORD: "new-password"},
        )
        assert done["type"] is FlowResultType.ABORT
        assert done["reason"] == "reauth_successful"
        assert entry.data[CONF_CLOUD_PASSWORD] == "new-password"


@pytest.mark.asyncio
async def test_options_flow_updates_settings(hass: HomeAssistant) -> None:
    """Verify Options Flow stores polling, GbS, and MARO Auto-Sync settings."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="dev-e64-002",
        data={
            CONF_ENABLE_CLOUD: False,
            CONF_ENABLE_GBS: True,
            CONF_GBS_PORT: 8088,
            CONF_LOCAL_HOST: "192.0.2.22",
            CONF_MARO_AUTO_SYNC: True,
        },
    )
    entry.add_to_hass(hass)

    with patch("custom_components.mahlkoenig_e64_ws.async_setup_entry", return_value=True):
        res = await hass.config_entries.options.async_init(entry.entry_id)
        assert res["type"] is FlowResultType.FORM
        done = await hass.config_entries.options.async_configure(
            res["flow_id"],
            {
                CONF_SCAN_INTERVAL: 30,
                "stats_scan_interval": 180,
                "burr_health_threshold": 20,
                CONF_ENABLE_GBS: True,
                CONF_GBS_PORT: 8090,
                CONF_MARO_AUTO_SYNC: False,
                CONF_GBS_FINISHING_HOLD: 8.0,
                CONF_GBS_SHOT_WINDOW: 240,
                "gbs_accept_browser_headers": False,
            },
        )
    assert done["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options[CONF_SCAN_INTERVAL] == 30
    assert entry.options[CONF_GBS_PORT] == 8090
    assert entry.options[CONF_MARO_AUTO_SYNC] is False


@pytest.mark.asyncio
async def test_password_fields_use_masked_password_selector(hass: HomeAssistant) -> None:
    """Verify Cloud, Local WSS, and Reauth password fields use masked PASSWORD TextSelector."""
    from homeassistant.helpers.selector import TextSelector, TextSelectorType

    def _assert_password_selector(schema: Any, field: str) -> None:
        matched = [
            validator
            for key, validator in schema.schema.items()
            if getattr(key, "schema", key) == field
        ]
        assert len(matched) == 1, f"Expected {field} in schema"
        selector = matched[0]
        assert isinstance(selector, TextSelector)
        assert selector.config["type"] == TextSelectorType.PASSWORD

    # 1. Cloud setup step
    res = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    res = await hass.config_entries.flow.async_configure(
        res["flow_id"],
        {
            CONF_DEVICE_NAME: "E64 Mask Test",
            CONF_ENABLE_CLOUD: True,
            CONF_ENABLE_GBS: False,
            CONF_ENABLE_LOCAL_WSS: False,
        },
    )
    assert res["step_id"] == "cloud"
    _assert_password_selector(res["data_schema"], CONF_CLOUD_PASSWORD)

    # 2. Local WSS setup step
    res = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    res = await hass.config_entries.flow.async_configure(
        res["flow_id"],
        {
            CONF_DEVICE_NAME: "E64 Local Mask Test",
            CONF_ENABLE_CLOUD: False,
            CONF_ENABLE_GBS: False,
            CONF_ENABLE_LOCAL_WSS: True,
        },
    )
    assert res["step_id"] == "local_wss"
    _assert_password_selector(res["data_schema"], CONF_LOCAL_PASSWORD)

    # 3. Cloud reauth step
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="mask-reauth-001",
        data={
            CONF_ENABLE_CLOUD: True,
            CONF_CLOUD_USERNAME: "barista@example.com",
            CONF_CLOUD_PASSWORD: "secret",
            CONF_STORE_ID: 3868,
        },
    )
    entry.add_to_hass(hass)
    reauth_res = await entry.start_reauth_flow(hass)
    assert reauth_res["step_id"] == "reauth_confirm"
    _assert_password_selector(reauth_res["data_schema"], CONF_CLOUD_PASSWORD)
