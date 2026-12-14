"""Tests for the Mahlkönig Sync Cloud API client and analytics helpers."""

from __future__ import annotations

from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
import pytest

from custom_components.mahlkoenig_e64_ws.analytics import (
    compute_today_grind_stats,
    extract_device_status,
    extract_live_dd_um,
    summarize_grind_record,
)
from custom_components.mahlkoenig_e64_ws.const import (
    CLOUD_ADMIN_DEVICES_PATH,
    CLOUD_ADMIN_GRIND_EVENTS_PATH,
    CLOUD_ADMIN_MY_PROFILE_PATH,
    CLOUD_ADMIN_RECIPE_SLOTS_PUT_PATH,
    CLOUD_ADMIN_RECIPES_CREATE_PATH,
    CLOUD_AUTH_ACCOUNT_PATH,
    CLOUD_AUTH_TOKEN_PATH,
    CLOUD_BASE_URL,
    CLOUD_DASHBOARD_STORES_MANAGED_PATH,
    CLOUD_DEVICE_LATEST_GRIND_PATH,
    CONF_DEVICE_ID,
    CONF_ENABLE_CLOUD,
    DOMAIN,
)
from custom_components.mahlkoenig_e64_ws.coordinator import (
    E64WsCoordinatorData,
    MahlkoenigE64WsCoordinator,
)
from custom_components.mahlkoenig_e64_ws.services import (
    SERVICE_ASSIGN_RECIPE_SLOT,
    async_register_services,
    async_unregister_services,
)
from custom_components.mahlkoenig_e64_ws.sync_api import (
    MahlkoenigApiError,
    MahlkoenigAuthError,
    MahlkoenigForbiddenError,
    MahlkoenigSyncApiClient,
)
from tests.ha import MockConfigEntry, mock_http_session, post_sequence


async def test_manual_store_overrides_incomplete_profile() -> None:
    """Use the requested store and ignore devices known to belong elsewhere."""
    async with mock_http_session() as (mocked, session):
        mocked.post(f"{CLOUD_BASE_URL}{CLOUD_AUTH_TOKEN_PATH}", json={"token": "test"})
        mocked.get(f"{CLOUD_BASE_URL}{CLOUD_AUTH_ACCOUNT_PATH}", json={"account": {"details": None}})
        mocked.get(
            f"{CLOUD_BASE_URL}{CLOUD_ADMIN_MY_PROFILE_PATH}",
            json={"managedStores": [{"storeId": 9}, {"storeId": "invalid"}]},
        )
        mocked.post(
            f"{CLOUD_BASE_URL}{CLOUD_ADMIN_DEVICES_PATH}",
            json={"items": [
                {"storeId": 9, "deviceId": "other"},
                {"store": {"storeId": "12"}, "deviceId": "wanted"},
                {"deviceId": "unknown-store"},
            ]},
        )
        api = MahlkoenigSyncApiClient(session, "test@example.com", "test", store_id=12)
        result = await api.async_discover_account()
        assert mocked.mock_calls[-1][2]["storeId"] == 12
        assert [s["storeId"] for s in result.stores] == [12]
        assert [d["deviceId"] for d in result.devices] == ["wanted", "unknown-store"]


async def test_cloud_partial_device_list_keeps_configured_target(hass: HomeAssistant) -> None:
    """A partial listing must not switch a configured or previously discovered grinder."""
    wanted = {"deviceId": "wanted", "type": "E64WS"}
    other = {"deviceId": "other", "type": "E64WS"}
    async with mock_http_session() as (_, session):
        for data in ({CONF_DEVICE_ID: "wanted"}, {}):
            api = MahlkoenigSyncApiClient(session, "test@example.com", "test", device_id="wanted")
            entry = MockConfigEntry(domain=DOMAIN, data=data)
            coord = MahlkoenigE64WsCoordinator(hass, entry, sync_api=api)
            assert coord._pick_device([other]) is None
            assert coord._pick_device([other, wanted]) is wanted


async def test_malformed_cloud_responses_are_api_errors() -> None:
    """A non-JSON server response should follow the normal cloud error path."""
    async with mock_http_session() as (mocked, session):
        post_sequence(
            mocked, f"{CLOUD_BASE_URL}{CLOUD_AUTH_TOKEN_PATH}",
            {"text": "Unavailable"}, {"json": {"token": "test"}},
        )
        mocked.post(
            f"{CLOUD_BASE_URL}{CLOUD_ADMIN_DEVICES_PATH}",
            text="{", headers={"Content-Type": "application/json"},
        )
        api = MahlkoenigSyncApiClient(session, "test@example.com", "test")
        with pytest.raises(MahlkoenigApiError, match="Invalid Sync Cloud login response"):
            await api.async_login()
        with pytest.raises(MahlkoenigApiError, match="Invalid Sync Cloud response"):
            await api.async_get_devices()


@pytest.mark.asyncio
async def test_sync_login_and_auto_discovery(sample_device: dict[str, Any]) -> None:
    """Verify automatic companyId, store, and device discovery without manual Store ID."""
    async with mock_http_session() as (mocked, session):
        mocked.post(
            f"{CLOUD_BASE_URL}{CLOUD_AUTH_TOKEN_PATH}",
            json={"access_token": "jwt-token-1"},
        )
        mocked.get(
            f"{CLOUD_BASE_URL}{CLOUD_AUTH_ACCOUNT_PATH}",
            json={"account": {"details": {"comp": 1001}}},
        )
        mocked.get(
            f"{CLOUD_BASE_URL}{CLOUD_ADMIN_MY_PROFILE_PATH}",
            json={
                "company": {"companyId": 1001},
                "managedStores": [
                    {"store": {"storeId": 3868, "companyId": 1001, "info": {"name": "Home Bar"}}}
                ],
            },
        )
        mocked.post(
            f"{CLOUD_BASE_URL}{CLOUD_ADMIN_DEVICES_PATH}",
            json={"items": [sample_device]},
        )

        api = MahlkoenigSyncApiClient(session, "user@example.com", "secret")
        res = await api.async_discover_account()

    assert res.company_id == 1001
    assert len(res.stores) == 1
    assert res.stores[0]["storeId"] == 3868
    assert len(res.devices) == 1
    assert res.devices[0]["deviceId"] == "dev-e64-001"


@pytest.mark.asyncio
async def test_sync_auth_error_on_401() -> None:
    """Verify HTTP 401 on login raises MahlkoenigAuthError."""
    async with mock_http_session() as (mocked, session):
        mocked.post(f"{CLOUD_BASE_URL}{CLOUD_AUTH_TOKEN_PATH}", status=401)
        api = MahlkoenigSyncApiClient(session, "bad@example.com", "wrong")
        with pytest.raises(MahlkoenigAuthError):
            await api.async_login()


@pytest.mark.asyncio
async def test_sync_retry_on_expired_token(sample_grind_event: dict[str, Any]) -> None:
    """Verify a 401 mid-flight triggers a clean re-login and succeeds on retry."""
    async with mock_http_session() as (mocked, session):
        post_sequence(
            mocked,
            f"{CLOUD_BASE_URL}{CLOUD_AUTH_TOKEN_PATH}",
            {"json": {"access_token": "old-token"}},
            {"json": {"access_token": "fresh-token"}},
        )
        post_sequence(
            mocked,
            f"{CLOUD_BASE_URL}{CLOUD_ADMIN_GRIND_EVENTS_PATH}",
            {"status": 401},
            {"json": {"items": [sample_grind_event]}},
        )

        api = MahlkoenigSyncApiClient(
            session, "user@example.com", "secret", store_id=3868, company_id=1001
        )
        items = await api.async_get_grind_events()
        assert mocked.call_count == 4
        assert mocked.mock_calls[-1][3]["Authorization"] == "Bearer fresh-token"

    assert len(items) == 1
    assert items[0]["eventUuid"] == "grind-uuid-1"


@pytest.mark.asyncio
async def test_sync_write_recipe_and_slots() -> None:
    """Verify Cloud Recipe creation and slot assignment requests."""
    async with mock_http_session() as (mocked, session):
        mocked.post(
            f"{CLOUD_BASE_URL}{CLOUD_AUTH_TOKEN_PATH}",
            json={"access_token": "jwt-1"},
        )
        mocked.post(
            f"{CLOUD_BASE_URL}{CLOUD_ADMIN_RECIPES_CREATE_PATH}",
            json={"cloudRecipeId": 777, "name": "Test Shot"},
        )
        mocked.post(
            f"{CLOUD_BASE_URL}{CLOUD_ADMIN_RECIPE_SLOTS_PUT_PATH}",
            json=[{"slot": 1, "deviceId": "dev-e64-001"}],
        )
        mocked.post(
            f"{CLOUD_BASE_URL}{CLOUD_DASHBOARD_STORES_MANAGED_PATH}",
            json={"items": []},
        )

        api = MahlkoenigSyncApiClient(
            session, "user@example.com", "secret", store_id=3868, company_id=1001
        )
        created = await api.async_create_cloud_recipe({"name": "Test Shot"})
        slots = await api.async_assign_recipe_slots(
            [{"deviceId": "dev-e64-001", "slot": 1, "recipe": {"cloudRecipeId": 777}}]
        )

    assert created["cloudRecipeId"] == 777
    assert slots[0]["slot"] == 1


@pytest.mark.parametrize("store_id", [None, 12])
async def test_cloud_slot_rejection_is_not_retried_or_reported_as_success(
    hass: HomeAssistant, store_id: int | None
) -> None:
    """Only pass known store IDs and surface a cloud rejection without selecting a local recipe."""
    async with mock_http_session() as (mocked, session):
        mocked.post(f"{CLOUD_BASE_URL}{CLOUD_AUTH_TOKEN_PATH}", json={"token": "test"})
        mocked.post(
            f"{CLOUD_BASE_URL}{CLOUD_ADMIN_RECIPE_SLOTS_PUT_PATH}",
            status=500,
            json={"error": "UnsupportedOperationException"},
        )
        api = MahlkoenigSyncApiClient(session, "test@example.com", "test", store_id=store_id)
        entry = MockConfigEntry(domain=DOMAIN, data={CONF_ENABLE_CLOUD: True, CONF_DEVICE_ID: "bar"})
        coord = MahlkoenigE64WsCoordinator(hass, entry, sync_api=api)
        coord.data = E64WsCoordinatorData(device_id="bar")
        hass.data[DOMAIN] = {"coordinators": {entry.entry_id: coord}}
        async_register_services(hass)
        try:
            with pytest.raises(HomeAssistantError, match="HTTP 500"):
                await hass.services.async_call(
                    DOMAIN,
                    SERVICE_ASSIGN_RECIPE_SLOT,
                    {"entry_id": entry.entry_id, "slot": 2, "cloud_recipe_id": 45},
                    blocking=True,
                    return_response=True,
                )
        finally:
            async_unregister_services(hass)
        expected = {"deviceId": "bar", "slot": 2, "recipe": {"cloudRecipeId": 45}}
        if store_id is not None:
            expected["storeId"] = store_id
        assert len(mocked.mock_calls) == 2  # Login and one assignment.
        assert mocked.mock_calls[-1][2] == [expected]
        assert coord.selected_local_recipe_slot is None


@pytest.mark.asyncio
async def test_sync_403_raises_forbidden_not_auth_and_device_service_latest_works(
    sample_grind_event: dict[str, Any],
) -> None:
    """Verify HTTP 403 caches forbidden path (no false reauth) and device-service latest works."""
    async with mock_http_session() as (mocked, session):
        mocked.post(
            f"{CLOUD_BASE_URL}{CLOUD_AUTH_TOKEN_PATH}",
            json={"access_token": "consumer-jwt"},
        )
        mocked.post(f"{CLOUD_BASE_URL}{CLOUD_ADMIN_GRIND_EVENTS_PATH}", status=403)
        mocked.get(
            f"{CLOUD_BASE_URL}{CLOUD_DEVICE_LATEST_GRIND_PATH}?deviceId=dev-e64-001",
            json=sample_grind_event,
        )

        api = MahlkoenigSyncApiClient(
            session, "home@example.com", "secret", device_id="dev-e64-001"
        )
        with pytest.raises(MahlkoenigForbiddenError):
            await api.async_get_grind_events()
        # Second call is short-circuited without hitting HTTP again
        with pytest.raises(MahlkoenigForbiddenError):
            await api.async_get_grind_events()

        latest = await api.async_get_latest_grind_event("dev-e64-001")
        assert mocked.call_count == 3

    assert latest is not None
    assert latest["eventUuid"] == "grind-uuid-1"


def test_analytics_normalization(
    sample_device: dict[str, Any],
    sample_grind_event: dict[str, Any],
    sample_shot_history: list[dict[str, Any]],
) -> None:
    """Verify GrindSummary calculations, today totals, device status & live WSS extraction."""
    summary = summarize_grind_record(sample_grind_event, sample_shot_history[0]["brew"])
    assert summary is not None
    assert summary.dose_g == 18.2
    assert summary.dose_target_g == 18.0
    assert summary.dose_deviation_g == 0.2
    assert summary.grind_setting_um == 312
    assert summary.grind_setting_deviation_um == 2
    assert summary.grind_time_s == 5.4
    assert summary.yield_g == 38.2
    assert summary.shot_time_s == 27.6
    assert summary.brew_ratio == 2.1
    assert summary.shot_quality_overall == "GOOD"

    count, coffee_g = compute_today_grind_stats([sample_grind_event])
    assert count == 1
    assert coffee_g == 18.2

    status = extract_device_status(sample_device)
    assert status["discHealth"] == 88
    assert status["motorTemperature"] == 34

    assert extract_live_dd_um({"type": "RequestDriverStateResult", "data": {"ddValueDum": 951}}) == 95.1
    assert extract_live_dd_um({"ddValueDum": 305}) == 30.5
    assert extract_live_dd_um({"ddValueUm": 312}) == 312.0
