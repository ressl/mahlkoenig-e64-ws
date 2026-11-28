"""Tests for the multi-path Config Flow, Reauth Flow, and Options Flow."""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, patch

from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.mahlkoenig_e64_ws.const import (
    CONF_CLOUD_PASSWORD,
    CONF_CLOUD_USERNAME,
    CONF_COMPANY_ID,
    CONF_DEVICE_ID,
    CONF_DEVICE_NAME,
    CONF_ENABLE_CLOUD,
    CONF_ENABLE_GBS,
    CONF_ENABLE_LOCAL_WSS,
    CONF_GBS_BIND_HOST,
    CONF_GBS_FINISHING_HOLD,
    CONF_GBS_PORT,
    CONF_GBS_SHOT_WINDOW,
    CONF_LOCAL_HOST,
    CONF_LOCAL_PASSWORD,
    CONF_LOCAL_ROLE,
    CONF_LOCAL_VERIFY_SSL,
    CONF_LOCAL_WSS_PORT,
    CONF_MARO_AUTO_SYNC,
    CONF_SCAN_INTERVAL,
    CONF_STORE_ID,
    DOMAIN,
)
from custom_components.mahlkoenig_e64_ws.local_wss import LocalWssAuthError, LocalWssSnapshot
from custom_components.mahlkoenig_e64_ws.sync_api import (
    MahlkoenigAuthError,
    SyncDiscoveryResult,
)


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


@pytest.mark.asyncio
async def test_config_flow_all_three_paths(
    hass: HomeAssistant, sample_device: dict[str, Any]
) -> None:
    """Verify walking through user -> cloud -> gbs -> local_wss creates a unified entry."""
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

    with (
        patch(
            "custom_components.mahlkoenig_e64_ws.config_flow.MahlkoenigSyncApiClient.async_discover_account",
            new=AsyncMock(return_value=discovery),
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
        assert res["step_id"] == "gbs"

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
        assert res["step_id"] == "local_wss"

        res = await hass.config_entries.flow.async_configure(
            res["flow_id"],
            {
                CONF_LOCAL_HOST: "192.168.1.50",
                CONF_LOCAL_WSS_PORT: 9997,
                CONF_LOCAL_ROLE: "Owner",
                CONF_LOCAL_PASSWORD: "owner-secret",
                CONF_LOCAL_VERIFY_SSL: False,
            },
        )

    assert res["type"] is FlowResultType.CREATE_ENTRY
    assert res["data"][CONF_STORE_ID] == 3868
    assert res["data"][CONF_COMPANY_ID] == 1001
    assert res["data"][CONF_DEVICE_ID] == "dev-e64-001"
    assert res["data"][CONF_GBS_PORT] == 8088
    assert res["data"][CONF_LOCAL_HOST] == "192.168.1.50"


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

    # Local WSS invalid auth
    with patch(
        "custom_components.mahlkoenig_e64_ws.config_flow.E64WsLocalWssClient.async_fetch_snapshot",
        new=AsyncMock(side_effect=LocalWssAuthError("wrong password")),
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
                CONF_LOCAL_VERIFY_SSL: False,
            },
        )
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
