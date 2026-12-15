"""End-to-end integration tests: all 3 paths, entities, MARO Auto-Sync, services, WS & diagnostics."""

from __future__ import annotations

import json
from pathlib import Path
import re
import tomllib
from typing import Any
from unittest.mock import AsyncMock, patch

from homeassistant.const import EVENT_COMPONENT_LOADED
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.loader import async_get_integration
from homeassistant.setup import ATTR_COMPONENT, async_setup_component
from homeassistant.util.yaml import load_yaml
import pytest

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
    CONF_GBS_PORT,
    CONF_LOCAL_HOST,
    CONF_LOCAL_PASSWORD,
    CONF_MARO_AUTO_SYNC,
    CONF_STORE_ID,
    DOMAIN,
    EVENT_GBS_BREW_START,
    EVENT_GBS_SHOT_REPORTED,
    EVENT_MARO_NEW_SHOT,
    FRONTEND_CARD_URL,
    VERSION,
)
from custom_components.mahlkoenig_e64_ws.diagnostics import (
    async_get_config_entry_diagnostics,
)
from custom_components.mahlkoenig_e64_ws.local_wss import LocalWssSnapshot
from custom_components.mahlkoenig_e64_ws.services import (
    SERVICE_ABORT_SHOT,
    SERVICE_ARM_SHOT,
    SERVICE_ASSIGN_RECIPE_SLOT,
    SERVICE_CREATE_CLOUD_RECIPE,
    SERVICE_QUERY_LOCAL_WSS,
    SERVICE_REPORT_SHOT,
    SERVICE_SET_GBS_MACHINE_STATE,
)
from tests.ha import MockConfigEntry


def _dashboard_grinder_entities() -> set[str]:
    """Read active grinder references, excluding commented examples and MARO entities."""
    references: set[str] = set()
    for dashboard in (Path(__file__).parent.parent / "dashboards").glob("*.yaml"):
        parsed = load_yaml(str(dashboard))
        assert isinstance(parsed, dict)
        references.update(re.findall(r"\b[a-z_]+\.mahlkonig_e64_ws_\w+", json.dumps(parsed)))
    return references


async def test_frontend_registration_waits_for_frontend(hass: HomeAssistant) -> None:
    """Register the bundled cards once, even if the frontend loads later."""
    await async_get_integration(hass, "frontend")
    with (
        patch.object(hass, "http", create=True) as http,
        patch("custom_components.mahlkoenig_e64_ws.add_extra_js_url") as add_url,
    ):
        register = http.async_register_static_paths = AsyncMock()
        assert await async_setup_component(hass, DOMAIN, {})
        await hass.async_block_till_done()
        register.assert_not_awaited()
        add_url.assert_not_called()
        for _ in range(2):
            hass.bus.async_fire(EVENT_COMPONENT_LOADED, {ATTR_COMPONENT: "frontend"})
            await hass.async_block_till_done()
        register.assert_awaited_once()
        add_url.assert_called_once_with(hass, FRONTEND_CARD_URL)


async def test_legacy_and_active_grinders_keep_separate_state(
    hass: HomeAssistant, hass_ws_client: Any, socket_enabled: None
) -> None:
    """Only the unconfigured entry pauses, with no impact on another listener."""
    base = {CONF_ENABLE_GBS: True, CONF_GBS_PORT: 0, CONF_GBS_BIND_HOST: "127.0.0.1"}
    old = MockConfigEntry(domain=DOMAIN, title="Old grinder", unique_id="old", data=base)
    active = MockConfigEntry(
        domain=DOMAIN, title="Bar grinder", unique_id="bar",
        data={**base, CONF_LOCAL_HOST: "192.0.2.90"},
    )
    for entry in (old, active):
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    ws = await hass_ws_client(hass)
    for index, entry in enumerate((old, active), 1):
        await ws.send_json(
            {"id": index, "type": f"{DOMAIN}/get_overview", "entry_id": entry.entry_id}
        )
        overview = (await ws.receive_json())["result"]
        assert overview["entry_id"] == entry.entry_id
        assert overview["paths"]["gbs_requires_host"] is (entry is old)
        assert overview["paths"]["gbs_server_running"] is (entry is active)
        diag = await async_get_config_entry_diagnostics(hass, entry)
        assert diag["paths"]["gbs_requires_host"] is (entry is old)
        assert "192.0.2.90" not in json.dumps(diag)
    assert old.runtime_data.get_maro_sync_status() == "disabled"
    await hass.services.async_call(
        DOMAIN, SERVICE_ARM_SHOT, {"entry_id": active.entry_id}, blocking=True
    )
    assert old.runtime_data.gbs_machine.phase() == "idle"
    assert active.runtime_data.gbs_machine.phase() == "running"
    await hass.config_entries.async_remove(old.entry_id)
    assert active.runtime_data.gbs_server.running
    assert hass.services.has_service(DOMAIN, SERVICE_ARM_SHOT)
    assert await hass.config_entries.async_unload(active.entry_id)
    assert not hass.services.has_service(DOMAIN, SERVICE_ARM_SHOT)


@pytest.mark.asyncio
async def test_full_three_path_setup_entities_maro_sync_and_services(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    sample_device: dict[str, Any],
    sample_grind_event: dict[str, Any],
    sample_shot_history: list[dict[str, Any]],
    sample_cloud_recipes: list[dict[str, Any]],
    hass_ws_client: Any,
) -> None:
    """Verify full setup with Cloud + Local GbS + Local WSS, MARO Auto-Sync, services & WS."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Kitchen E64 WS",
        unique_id="dev-e64-001",
        data={
            CONF_DEVICE_NAME: "Kitchen E64 WS",
            CONF_ENABLE_CLOUD: True,
            CONF_CLOUD_USERNAME: "barista@example.com",
            CONF_CLOUD_PASSWORD: "secret",
            CONF_STORE_ID: 3868,
            CONF_COMPANY_ID: 1001,
            CONF_DEVICE_ID: "dev-e64-001",
            CONF_ENABLE_GBS: True,
            CONF_GBS_BIND_HOST: "127.0.0.1",
            CONF_GBS_PORT: 0,  # OS-assigned ephemeral free port for test isolation
            CONF_MARO_AUTO_SYNC: True,
            CONF_ENABLE_LOCAL_WSS: True,
            CONF_LOCAL_HOST: "192.168.1.50",
            CONF_LOCAL_PASSWORD: "owner-secret",
        },
    )
    entry.add_to_hass(hass)

    wss_snap = LocalWssSnapshot(
        connected=True,
        live_dd_um=95.1,
        driver_state={
            "type": "RequestDriverStateResult",
            "data": {"ddValueDum": 951, "ntc1TempDegC": 34.25, "grindCurrentWeightGr": 0.2, "grindState": "Idle"},
        },
        machine_info={"type": "RequestNachineInfoResult", "data": {"serial": "E64WS-2026-0042"}},
    )

    with (
        patch(
            "custom_components.mahlkoenig_e64_ws.sync_api.MahlkoenigSyncApiClient.async_get_devices",
            new=AsyncMock(return_value=[sample_device]),
        ),
        patch(
            "custom_components.mahlkoenig_e64_ws.sync_api.MahlkoenigSyncApiClient.async_get_grind_events",
            new=AsyncMock(return_value=[sample_grind_event]),
        ),
        patch(
            "custom_components.mahlkoenig_e64_ws.sync_api.MahlkoenigSyncApiClient.async_get_shot_history",
            new=AsyncMock(return_value=sample_shot_history),
        ),
        patch(
            "custom_components.mahlkoenig_e64_ws.sync_api.MahlkoenigSyncApiClient.async_get_error_events",
            new=AsyncMock(return_value=[]),
        ),
        patch(
            "custom_components.mahlkoenig_e64_ws.sync_api.MahlkoenigSyncApiClient.async_get_quick_stats",
            new=AsyncMock(return_value={"totalGrinds": 420, "totalShots": 380, "shotsOnTarget": 310}),
        ),
        patch(
            "custom_components.mahlkoenig_e64_ws.sync_api.MahlkoenigSyncApiClient.async_get_unread_notification_count",
            new=AsyncMock(return_value=2),
        ),
        patch(
            "custom_components.mahlkoenig_e64_ws.sync_api.MahlkoenigSyncApiClient.async_get_notifications",
            new=AsyncMock(return_value=[{"notificationId": 11, "read": False}]),
        ),
        patch(
            "custom_components.mahlkoenig_e64_ws.sync_api.MahlkoenigSyncApiClient.async_get_cloud_recipes",
            new=AsyncMock(return_value=sample_cloud_recipes),
        ),
        patch(
            "custom_components.mahlkoenig_e64_ws.sync_api.MahlkoenigSyncApiClient.async_get_device_recipe_slots",
            new=AsyncMock(return_value=[{"slot": 0, "recipe": sample_cloud_recipes[0]}]),
        ),
        patch(
            "custom_components.mahlkoenig_e64_ws.sync_api.MahlkoenigSyncApiClient.async_get_recipe_threshold",
            new=AsyncMock(return_value={"brewTime": [2000, 4000]}),
        ),
        patch(
            "custom_components.mahlkoenig_e64_ws.sync_api.MahlkoenigSyncApiClient.async_get_device_settings",
            new=AsyncMock(return_value=None),
        ),
        patch(
            "custom_components.mahlkoenig_e64_ws.sync_api.MahlkoenigSyncApiClient.async_get_firmware_releases",
            new=AsyncMock(return_value=[{"versionText": "1.17.0", "notes": "GbS stability"}]),
        ),
        patch(
            "custom_components.mahlkoenig_e64_ws.sync_api.MahlkoenigSyncApiClient.async_create_cloud_recipe",
            new=AsyncMock(return_value={"cloudRecipeId": 503, "name": "Light Roast"}),
        ),
        patch(
            "custom_components.mahlkoenig_e64_ws.sync_api.MahlkoenigSyncApiClient.async_assign_recipe_slots",
            new=AsyncMock(return_value=[{"slot": 2, "deviceId": "dev-e64-001"}]),
        ),
        patch(
            "custom_components.mahlkoenig_e64_ws.local_wss.E64WsLocalWssClient.async_fetch_snapshot",
            new=AsyncMock(return_value=wss_snap),
        ),
        patch(
            "custom_components.mahlkoenig_e64_ws.local_wss.E64WsLocalWssClient.async_query_command",
            new=AsyncMock(return_value={"type": "RequestDriverStateResult", "data": {"ddValueDum": 316}}),
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        (device,) = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
        assert device.serial_number == sample_device["serial"]
        assert device.configuration_url == "https://192.168.1.50"
        assert device.sw_version == "1.16.24"
        assert device.hw_version == "ESP V03.02"
        assert not any("DeviceInfo" in record.message for record in caplog.records)

        # The test device has a different name from the dashboard examples.
        refs = await hass.async_add_executor_job(_dashboard_grinder_entities)
        assert refs
        expected = {ref.replace(".mahlkonig_e64_ws_", ".kitchen_e64_ws_") for ref in refs}
        assert not expected.difference(hass.states.async_entity_ids())

        # Verify unified entities across all 3 paths
        grind_state = hass.states.get("sensor.kitchen_e64_ws_grind_setting")
        assert grind_state is not None
        assert grind_state.state == "95.1"  # Prefers real-time Local WSS µm (ddValueDum / 10)!
        assert grind_state.attributes["source"] == "local_wss"

        live_scale = hass.states.get("sensor.kitchen_e64_ws_live_scale_weight")
        assert live_scale is not None
        assert live_scale.state == "0.2"

        live_state = hass.states.get("sensor.kitchen_e64_ws_grinder_state_live_wss")
        assert live_state is not None
        assert live_state.state == "Idle"

        dose_state = hass.states.get("sensor.kitchen_e64_ws_dose_weight")
        assert dose_state is not None
        assert dose_state.state == "18.2"

        disc_state = hass.states.get("sensor.kitchen_e64_ws_burr_health")
        assert disc_state is not None
        assert disc_state.state == "88"

        fw_state = hass.states.get("update.kitchen_e64_ws_firmware")
        assert fw_state is not None
        assert fw_state.attributes["installed_version"] == "1.16.24"
        assert fw_state.attributes["latest_version"] == "1.17.0"

        # Closed-loop MARO Model 1 -> E64 WS GbS Auto-Sync!
        reported_events: list[dict[str, Any]] = []
        hass.bus.async_listen(
            EVENT_GBS_SHOT_REPORTED, lambda ev: reported_events.append(dict(ev.data))
        )

        # Local arming starts the HA timer without a grinder start request.
        brew_starts: list[dict[str, Any]] = []
        hass.bus.async_listen(EVENT_GBS_BREW_START, lambda ev: brew_starts.append(dict(ev.data)))
        await hass.services.async_call(DOMAIN, SERVICE_ARM_SHOT, {}, blocking=True)
        await hass.async_block_till_done()
        assert not brew_starts
        assert hass.states.get("binary_sensor.kitchen_e64_ws_gbs_shot_running").state == "on"
        phase = hass.states.get("sensor.kitchen_e64_ws_grind_by_sync_phase")
        assert phase.attributes["start_source"] == "home_assistant"

        # Fire maro_model_1_new_shot from MARO Model 1 integration
        hass.bus.async_fire(
            EVENT_MARO_NEW_SHOT,
            {
                "shot_id": "maro-shot-99",
                "duration_s": 29.2,
                "yield_g": 37.8,
                "coffee": "Ethiopia Guji",
            },
        )
        await hass.async_block_till_done()

        assert len(reported_events) == 1
        assert reported_events[0]["source"] == "maro_model_1"
        assert reported_events[0]["duration_s"] == 29.2
        assert reported_events[0]["weight_g"] == 37.8
        assert reported_events[0]["in_grinder_range"] is True
        assert hass.states.get(phase.entity_id).attributes["start_source"] is None
        assert hass.states.get("sensor.kitchen_e64_ws_gbs_last_shot_time").state == "29.2"

        # Test manual report_shot, set_gbs_machine_state, abort_shot, Cloud Recipe & Local WSS services
        resp = await hass.services.async_call(
            DOMAIN,
            SERVICE_REPORT_SHOT,
            {"duration_s": 26.5, "weight_g": 36.0},
            blocking=True,
            return_response=True,
        )
        assert resp["in_grinder_range"] is True

        await hass.services.async_call(
            DOMAIN,
            SERVICE_SET_GBS_MACHINE_STATE,
            {"status": "on", "tank_full": False, "bg_sens_temp": 92.5},
            blocking=True,
        )
        assert hass.states.get("binary_sensor.kitchen_e64_ws_machine_ready_for_gbs").state == "off"

        await hass.services.async_call(DOMAIN, SERVICE_ABORT_SHOT, {}, blocking=True)

        created = await hass.services.async_call(
            DOMAIN,
            SERVICE_CREATE_CLOUD_RECIPE,
            {"name": "Light Roast", "grind_weight_g": 18.0, "coarseness_um": 300},
            blocking=True,
            return_response=True,
        )
        assert created["recipe"]["cloudRecipeId"] == 503

        assigned = await hass.services.async_call(
            DOMAIN,
            SERVICE_ASSIGN_RECIPE_SLOT,
            {"slot": 2, "cloud_recipe_id": 501},
            blocking=True,
            return_response=True,
        )
        assert assigned["slots"][0]["slot"] == 2

        wss_resp = await hass.services.async_call(
            DOMAIN,
            SERVICE_QUERY_LOCAL_WSS,
            {"command": "RequestDriverState"},
            blocking=True,
            return_response=True,
        )
        assert wss_resp["response"]["data"]["ddValueDum"] == 316

        # Test WebSocket API commands powering the Lovelace cards
        ws_client = await hass_ws_client(hass)
        await ws_client.send_json({"id": 1, "type": f"{DOMAIN}/get_overview"})
        ov_msg = await ws_client.receive_json()
        assert ov_msg["success"] is True
        assert ov_msg["result"]["paths"]["cloud_connected"] is True
        assert ov_msg["result"]["paths"]["gbs_server_running"] is True
        assert ov_msg["result"]["paths"]["local_wss_connected"] is True

        await ws_client.send_json({"id": 2, "type": f"{DOMAIN}/get_grind_history", "limit": 10})
        hist_msg = await ws_client.receive_json()
        assert hist_msg["success"] is True
        assert len(hist_msg["result"]["items"]) == 1

        await ws_client.send_json({"id": 3, "type": f"{DOMAIN}/get_recipes"})
        rec_msg = await ws_client.receive_json()
        assert rec_msg["success"] is True
        assert len(rec_msg["result"]["recipes"]) == 2
        # Only the card translates Sync indices into display positions.
        assert rec_msg["result"]["slots"][0]["slot"] == 0
        assert rec_msg["result"]["slots"][0]["cloud_recipe_id"] == 501

        await ws_client.send_json(
            {"id": 4, "type": f"{DOMAIN}/gbs_report_shot", "duration_s": 27.0, "weight_g": 38.0}
        )
        rep_msg = await ws_client.receive_json()
        assert rep_msg["success"] is True
        assert rep_msg["result"]["in_grinder_range"] is True

        # Diagnostics must use a strict allowlist (zero secrets, PII, IDs, IPs, names, or serials)
        diag = await async_get_config_entry_diagnostics(hass, entry)
        serialized = json.dumps(diag)
        for forbidden in (
            "secret",
            "owner-secret",
            "barista@example.com",
            "3868",
            "1001",
            "dev-e64-001",
            "Kitchen E64 WS",
            "192.168.1.50",
            "127.0.0.1",
            "E64WS-2026-0042",
            "grind-uuid-1",
            "brew-uuid-1",
        ):
            assert forbidden not in serialized, f"Diagnostics leaked sensitive value: {forbidden}"
        assert diag["paths"]["cloud_connected"] is True
        assert diag["paths"]["gbs_server_running"] is True
        assert diag["paths"]["local_wss_connected"] is True
        assert diag["firmware"]["hmi_sw_version"] == "V01.16"
        assert diag["firmware"]["bundle_version"] == "1.16.24"
        assert diag["telemetry_summary"]["local_wss_live_dd_um"] == 95.1

        # Clean unload stops GbS server and removes services
        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()
        assert not hass.services.has_service(DOMAIN, SERVICE_REPORT_SHOT)


@pytest.mark.asyncio
async def test_manifest_translations_and_brand_assets_valid(hass: HomeAssistant) -> None:
    """Validate manifest key ordering, DE/EN translations JSON, brand PNGs, and frontend JS."""
    base = Path(__file__).parent.parent / "custom_components" / DOMAIN

    def _read_all() -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any], str]:
        manifest = json.loads((base / "manifest.json").read_text(encoding="utf-8"))
        strings = json.loads((base / "strings.json").read_text(encoding="utf-8"))
        en = json.loads((base / "translations" / "en.json").read_text(encoding="utf-8"))
        de = json.loads((base / "translations" / "de.json").read_text(encoding="utf-8"))
        js = (base / "frontend" / "mahlkoenig-e64-ws-cards.js").read_text(encoding="utf-8")
        return manifest, strings, en, de, js

    manifest, strings, en, de, js = await hass.async_add_executor_job(_read_all)

    # Hassfest manifest key order: domain, name, then alphabetical
    keys = list(manifest.keys())
    assert keys[:2] == ["domain", "name"]
    assert keys[2:] == sorted(keys[2:])
    assert "after_dependencies" in manifest
    assert "dependencies" not in manifest

    # Check all steps, errors, entities and repairs including template parameters.
    def translation_keys(data: Any) -> Any:
        if isinstance(data, dict):
            return {key: translation_keys(value) for key, value in data.items()}
        return sorted(re.findall(r"\{\w+\}", data))

    assert strings == en
    assert translation_keys(en) == translation_keys(de)
    project_text = await hass.async_add_executor_job((base.parents[1] / "pyproject.toml").read_text)
    assert tomllib.loads(project_text)["project"]["version"] == manifest["version"] == VERSION
    assert f'const VERSION = "{VERSION}"' in js
    assert FRONTEND_CARD_URL.endswith(f"?v={VERSION}")

    # Brand PNGs exist for HACS brands check
    for png in ("icon.png", "icon@2x.png", "logo.png", "logo@2x.png"):
        assert (base / "brand" / png).is_file()

    # icons.json and services.yaml parse cleanly
    def _validate_extra_assets() -> None:
        json.loads((base / "icons.json").read_text(encoding="utf-8"))
        services_data = load_yaml(str(base / "services.yaml"))
        assert isinstance(services_data, dict)
        assert "get_local_database_summary" in services_data
        assert "upload_splash_screen" in services_data

    await hass.async_add_executor_job(_validate_extra_assets)

    # All 4 Lovelace custom card tags declared
    for tag in (
        "mahlkoenig-e64-ws-overview-card",
        "mahlkoenig-e64-ws-gbs-card",
        "mahlkoenig-e64-ws-history-card",
        "mahlkoenig-e64-ws-recipes-card",
    ):
        assert tag in js


@pytest.mark.asyncio
async def test_gbs_brew_start_fast_polls_maro_and_cancels_on_shot(
    hass: HomeAssistant,
    socket_enabled: Any,
) -> None:
    """Verify GbS brew start fast-polls MARO Model 1 and stops as soon as the shot arrives."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Fast Poll E64 WS",
        unique_id="gbs-fastpoll-001",
        data={
            CONF_DEVICE_NAME: "Fast Poll E64 WS",
            CONF_ENABLE_CLOUD: False,
            CONF_ENABLE_GBS: True,
            CONF_GBS_BIND_HOST: "127.0.0.1",
            CONF_GBS_PORT: 0,
            CONF_LOCAL_HOST: "127.0.0.1",
            CONF_MARO_AUTO_SYNC: True,
            CONF_ENABLE_LOCAL_WSS: False,
        },
    )
    entry.add_to_hass(hass)

    poll_calls = 0
    force_refresh_calls = 0

    class FakeMaroCoordinator:
        last_update_success = True

        async def async_check_for_new_shot(self) -> bool:
            nonlocal poll_calls
            poll_calls += 1
            hass.bus.async_fire(
                EVENT_MARO_NEW_SHOT,
                {"shot_id": "fast-shot-1", "duration_s": 27.4, "yield_g": 36.2},
            )
            return True

        async def async_force_refresh(self, **_kwargs: Any) -> None:
            nonlocal force_refresh_calls
            force_refresh_calls += 1

    hass.data.setdefault("maro_model_1", {})["coordinators"] = {
        "maro-1": FakeMaroCoordinator()
    }

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    coord = entry.runtime_data
    coord._maro_fast_poll_initial_delay_s = 0.0
    coord._maro_fast_poll_interval_s = 0.05

    coord.arm_gbs_shot()
    await hass.async_block_till_done(wait_background_tasks=True)

    assert poll_calls == 1
    assert force_refresh_calls == 0
    assert coord.gbs_machine.phase() == "finishing"
    assert coord.gbs_machine.last_shot_record is not None
    assert coord.gbs_machine.last_shot_record.source == "maro_model_1"
    assert coord.gbs_machine.last_shot_record.duration_ms == 27400
    assert coord._maro_fast_poll_task is None

    # Verify max_attempts caps polling cleanly when no shot ever arrives
    no_shot_calls = 0

    class SilentMaroCoordinator:
        last_update_success = True

        async def async_check_for_new_shot(self) -> bool:
            nonlocal no_shot_calls
            no_shot_calls += 1
            return False

    hass.data["maro_model_1"]["coordinators"] = {"maro-1": SilentMaroCoordinator()}
    coord._maro_fast_poll_max_attempts = 3
    coord._maro_fast_poll_interval_s = 0.0
    coord.arm_gbs_shot()
    await hass.async_block_till_done(wait_background_tasks=True)
    assert no_shot_calls == 3
    assert coord._maro_fast_poll_task is None

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.asyncio
async def test_maro_sync_status_and_local_only_warning(
    hass: HomeAssistant,
    socket_enabled: Any,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Verify MARO Auto-Sync detects Hybrid, Cloud, Local-Only, and logs clear Local-Only hint."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="MARO Sync Status E64",
        unique_id="gbs-maro-status-001",
        data={
            CONF_DEVICE_NAME: "MARO Sync Status E64",
            CONF_ENABLE_CLOUD: False,
            CONF_ENABLE_GBS: True,
            CONF_GBS_BIND_HOST: "127.0.0.1",
            CONF_GBS_PORT: 0,
            CONF_LOCAL_HOST: "127.0.0.1",
            CONF_MARO_AUTO_SYNC: True,
            CONF_ENABLE_LOCAL_WSS: False,
        },
    )
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    coord = entry.runtime_data
    assert coord.get_maro_sync_status() == "maro_not_installed"

    class LocalOnlyMaro:
        cloud_enabled = False
        local_enabled = True

    class HybridMaro:
        cloud_enabled = True
        local_enabled = True

    class CloudOnlyMaro:
        cloud_enabled = True
        local_enabled = False

    # Local-only MARO: reports maro_local_only and emits clear warning on GbS shot start
    hass.data.setdefault("maro_model_1", {})["coordinators"] = {"m1": LocalOnlyMaro()}
    assert coord.get_maro_sync_status() == "maro_local_only"
    with caplog.at_level("WARNING"):
        coord.arm_gbs_shot()
    assert "Local-Only mode" in caplog.text
    assert "Hybrid mode" in caplog.text
    assert coord.data.gbs["maro_sync_status"] == "maro_local_only"

    # Hybrid MARO
    hass.data["maro_model_1"]["coordinators"] = {"m1": HybridMaro()}
    assert coord.get_maro_sync_status() == "ready_hybrid"

    # Cloud-only MARO
    hass.data["maro_model_1"]["coordinators"] = {"m1": CloudOnlyMaro()}
    assert coord.get_maro_sync_status() == "ready_cloud"

    # Turn off during a brew, then resume without waiting for a coordinator poll.
    switch = er.async_get(hass).async_get_entity_id(
        "switch", DOMAIN, f"{entry.entry_id}_switch_maro_auto_sync"
    )
    assert switch is not None
    coord.arm_gbs_shot()
    task = coord._maro_fast_poll_task
    assert task is not None
    await hass.services.async_call("switch", "turn_off", {"entity_id": switch}, blocking=True)
    await hass.async_block_till_done()
    assert task.done()
    assert coord._maro_fast_poll_task is None
    assert coord.data.gbs["maro_sync_status"] == "disabled"
    assert not entry.options[CONF_MARO_AUTO_SYNC]
    await hass.services.async_call("switch", "turn_on", {"entity_id": switch}, blocking=True)
    assert coord._maro_fast_poll_task is not None
    assert coord.data.gbs["maro_sync_status"] == "ready_cloud"
    assert entry.options[CONF_MARO_AUTO_SYNC]

    for duration, weight in ((False, 30), (25, -1), (float("nan"), 35), (28, float("inf"))):
        hass.bus.async_fire(EVENT_MARO_NEW_SHOT, {"duration_s": duration, "yield_g": weight})
    await hass.async_block_till_done()
    assert coord.data.last_maro_shot is None
    assert coord.gbs_machine.phase() == "running"
    assert coord.gbs_machine.last_shot_record is None

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
