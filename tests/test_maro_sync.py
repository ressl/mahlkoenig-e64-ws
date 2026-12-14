"""MARO Auto-Sync transitions with a local grinder and simulated MARO entries."""

from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
import pytest

from custom_components.mahlkoenig_e64_ws.const import (
    CONF_ENABLE_GBS,
    CONF_LOCAL_HOST,
    CONF_MARO_AUTO_SYNC,
    DOMAIN,
    EVENT_MARO_NEW_SHOT,
    EVENT_MARO_STATUS_CHANGED,
)
from custom_components.mahlkoenig_e64_ws.coordinator import MahlkoenigE64WsCoordinator
from custom_components.mahlkoenig_e64_ws.diagnostics import async_get_config_entry_diagnostics
from custom_components.mahlkoenig_e64_ws.gbs_server import LocalGbsHttpServer
from tests.ha import MockConfigEntry


@pytest.fixture
async def grinder(hass: HomeAssistant) -> AsyncIterator[MahlkoenigE64WsCoordinator]:
    """Use the real event listeners without binding a port or reaching a grinder."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="bar-grinder",
        title="Bar grinder",
        data={CONF_ENABLE_GBS: True, CONF_LOCAL_HOST: "192.0.2.90", CONF_MARO_AUTO_SYNC: True},
    )
    entry.add_to_hass(hass)
    with patch.object(LocalGbsHttpServer, "async_start", return_value=True):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        yield entry.runtime_data
        assert await hass.config_entries.async_unload(entry.entry_id)


def _hybrid() -> SimpleNamespace:
    return SimpleNamespace(
        cloud_configured=True,
        cloud_enabled=True,
        cloud_available=True,
        local_enabled=True,
        last_update_success=True,
        async_check_for_new_shot=AsyncMock(return_value=False),
    )


async def test_only_a_confirmed_brew_end_accelerates_checks(
    hass: HomeAssistant, grinder: MahlkoenigE64WsCoordinator
) -> None:
    """An unknown state from either local transport must leave the original timer alone."""
    maro = _hybrid()
    paused = _hybrid()
    paused.cloud_enabled = paused.cloud_available = False
    hass.data["maro_model_1"] = {"coordinators": {"bar": maro, "other": paused}}
    grinder.arm_gbs_shot()
    timer = grinder._maro_fast_poll_task
    assert timer is not None
    with patch.object(
        grinder, "_start_maro_fast_poll", wraps=grinder._start_maro_fast_poll
    ) as start:
        for status in ("unknown", " UNKNOWN ", "panic", "offline", "brewing", "", None, 5):
            hass.bus.async_fire(
                EVENT_MARO_STATUS_CHANGED,
                {"entry_id": "bar", "old_status": "brewing", "new_status": status},
            )
        hass.bus.async_fire(
            EVENT_MARO_STATUS_CHANGED,
            {"entry_id": "other", "old_status": "brewing", "new_status": "idle"},
        )
        await hass.async_block_till_done()
        start.assert_not_called()
        assert grinder._maro_fast_poll_task is timer
        assert grinder.gbs_machine.phase() == "running"
        assert grinder.gbs_machine.last_shot_record is None
        maro.async_check_for_new_shot.assert_not_awaited()

        hass.bus.async_fire(
            EVENT_MARO_STATUS_CHANGED,
            {"entry_id": "bar", "old_status": "brewing", "new_status": "idle"},
        )
        await hass.async_block_till_done()
        start.assert_called_once_with(initial_delay_s=12.0)
        assert timer.done()
        assert grinder._maro_fast_poll_task is not None


async def test_live_cloud_state_and_recovery_during_a_shot(
    hass: HomeAssistant,
    grinder: MahlkoenigE64WsCoordinator,
    hass_ws_client: Any,
    socket_enabled: Any,
) -> None:
    """Keep the setting, the real cloud readiness and local input independent."""
    maro = _hybrid()
    maro.cloud_enabled = maro.cloud_available = False
    hass.data["maro_model_1"] = {"coordinators": {"bar": maro}}
    entry = grinder.config_entry
    phase = er.async_get(hass).async_get_entity_id(
        "sensor", DOMAIN, f"{entry.entry_id}_sensor_gbs_phase"
    )
    assert phase is not None
    grinder.gbs_machine.note_poll("192.0.2.90")
    grinder._handle_gbs_poll()
    grinder.arm_gbs_shot()
    assert grinder._maro_fast_poll_task is None
    assert grinder.data.gbs["maro_sync_status"] == "maro_cloud_paused"
    ws = await hass_ws_client(hass)
    for index, (enabled, available, expected) in enumerate(
        [
            (True, False, "maro_cloud_unavailable"),
            (False, False, "maro_cloud_paused"),
            (True, True, "ready_hybrid"),
        ],
        1,
    ):
        maro.cloud_enabled, maro.cloud_available = enabled, available
        # The dashboard may refresh before the grinder polls or any E64 entity updates.
        await ws.send_json(
            {"id": index, "type": f"{DOMAIN}/get_overview", "entry_id": entry.entry_id}
        )
        overview = (await ws.receive_json())["result"]
        assert overview["maro_auto_sync"] is True
        assert overview["maro_sync_status"] == overview["gbs"]["maro_sync_status"] == expected
        diagnostics = await async_get_config_entry_diagnostics(hass, entry)
        assert diagnostics["gbs_state"]["maro_sync_status"] == expected
        grinder._handle_gbs_poll()
        assert hass.states.get(phase).attributes["maro_sync_status"] == expected
        assert (grinder._maro_fast_poll_task is not None) is available
        maro.async_check_for_new_shot.assert_not_awaited()

    hass.bus.async_fire(EVENT_MARO_NEW_SHOT, {"duration_s": 27.3, "yield_g": 36.5})
    await hass.async_block_till_done()
    assert grinder._maro_fast_poll_task is None
    assert grinder.gbs_machine.last_shot_record.duration_ms == 27300
    assert grinder.gbs_machine.last_shot_record.weight_g == 36.5


async def test_only_ready_maro_entries_are_polled(
    hass: HomeAssistant, grinder: MahlkoenigE64WsCoordinator
) -> None:
    """Prefer a working cloud-only entry over a disconnected hybrid or paused account."""
    hybrid, paused, local = _hybrid(), _hybrid(), _hybrid()
    hybrid.cloud_available = False
    paused.cloud_enabled = paused.cloud_available = False
    local.cloud_configured = local.cloud_enabled = local.cloud_available = False
    legacy = SimpleNamespace(last_update_success=False, async_refresh=AsyncMock())
    entries = {"local": local, "paused": paused}
    hass.data["maro_model_1"] = {"coordinators": entries}
    assert grinder.get_maro_sync_status() == "maro_cloud_paused"
    entries["legacy"] = legacy
    assert grinder.get_maro_sync_status() == "maro_cloud_unavailable"
    entries["hybrid"] = hybrid
    grinder.arm_gbs_shot()
    assert grinder._maro_fast_poll_task is None
    legacy.last_update_success = True
    assert grinder.get_maro_sync_status() == "ready_cloud"
    grinder._maro_fast_poll_initial_delay_s = 0
    grinder._maro_fast_poll_max_attempts = 1
    # Recovery can reach the cached snapshot through a normal refresh first.
    await grinder.async_refresh()
    assert grinder.data.gbs["maro_sync_status"] == "ready_cloud"
    grinder._handle_gbs_poll()
    await hass.async_block_till_done(wait_background_tasks=True)
    grinder._handle_gbs_poll()
    await hass.async_block_till_done(wait_background_tasks=True)
    legacy.async_refresh.assert_awaited_once()
    for coord in (hybrid, paused, local):
        coord.async_check_for_new_shot.assert_not_awaited()
    hybrid.cloud_available = True
    assert grinder.get_maro_sync_status() == "ready_hybrid"


async def test_pause_during_a_check_stops_further_requests(
    hass: HomeAssistant, grinder: MahlkoenigE64WsCoordinator
) -> None:
    """Recheck availability after awaiting a different entry, including during the same pass."""
    first, second, removed = _hybrid(), _hybrid(), _hybrid()
    entries = {"one": first, "two": second, "removed": removed}

    async def pause() -> bool:
        first.cloud_enabled = second.cloud_enabled = False
        del entries["removed"]
        return False

    first.async_check_for_new_shot.side_effect = pause
    hass.data["maro_model_1"] = {"coordinators": entries}
    grinder._maro_fast_poll_initial_delay_s = grinder._maro_fast_poll_interval_s = 0
    grinder.arm_gbs_shot()
    await hass.async_block_till_done(wait_background_tasks=True)
    first.async_check_for_new_shot.assert_awaited_once()
    second.async_check_for_new_shot.assert_not_awaited()
    removed.async_check_for_new_shot.assert_not_awaited()
    assert grinder._maro_fast_poll_task is None
    assert grinder.get_maro_sync_status() == "maro_cloud_paused"
    assert grinder.report_gbs_shot(duration_s=25, weight_g=32).source == "manual"
    first.cloud_enabled = True
    grinder._handle_gbs_poll()
    assert grinder._maro_fast_poll_task is None
    first.async_check_for_new_shot.assert_awaited_once()
