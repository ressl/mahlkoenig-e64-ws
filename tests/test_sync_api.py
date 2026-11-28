"""Tests for the Mahlkönig Sync Cloud API client and analytics helpers."""

from __future__ import annotations

from typing import Any

import aiohttp
from aioresponses import aioresponses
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
)
from custom_components.mahlkoenig_e64_ws.sync_api import (
    MahlkoenigAuthError,
    MahlkoenigForbiddenError,
    MahlkoenigSyncApiClient,
)


@pytest.mark.asyncio
async def test_sync_login_and_auto_discovery(sample_device: dict[str, Any]) -> None:
    """Verify automatic companyId, store, and device discovery without manual Store ID."""
    with aioresponses() as mocked:
        mocked.post(
            f"{CLOUD_BASE_URL}{CLOUD_AUTH_TOKEN_PATH}",
            payload={"access_token": "jwt-token-1"},
        )
        mocked.get(
            f"{CLOUD_BASE_URL}{CLOUD_AUTH_ACCOUNT_PATH}",
            payload={"account": {"details": {"comp": 1001}}},
        )
        mocked.get(
            f"{CLOUD_BASE_URL}{CLOUD_ADMIN_MY_PROFILE_PATH}",
            payload={
                "company": {"companyId": 1001},
                "managedStores": [
                    {"store": {"storeId": 3868, "companyId": 1001, "info": {"name": "Home Bar"}}}
                ],
            },
        )
        mocked.post(
            f"{CLOUD_BASE_URL}{CLOUD_ADMIN_DEVICES_PATH}",
            payload={"items": [sample_device]},
        )

        async with aiohttp.ClientSession() as session:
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
    with aioresponses() as mocked:
        mocked.post(f"{CLOUD_BASE_URL}{CLOUD_AUTH_TOKEN_PATH}", status=401)
        async with aiohttp.ClientSession() as session:
            api = MahlkoenigSyncApiClient(session, "bad@example.com", "wrong")
            with pytest.raises(MahlkoenigAuthError):
                await api.async_login()


@pytest.mark.asyncio
async def test_sync_retry_on_expired_token(sample_grind_event: dict[str, Any]) -> None:
    """Verify a 401 mid-flight triggers a clean re-login and succeeds on retry."""
    with aioresponses() as mocked:
        mocked.post(
            f"{CLOUD_BASE_URL}{CLOUD_AUTH_TOKEN_PATH}",
            payload={"access_token": "old-token"},
        )
        mocked.post(f"{CLOUD_BASE_URL}{CLOUD_ADMIN_GRIND_EVENTS_PATH}", status=401)
        mocked.post(
            f"{CLOUD_BASE_URL}{CLOUD_AUTH_TOKEN_PATH}",
            payload={"access_token": "fresh-token"},
        )
        mocked.post(
            f"{CLOUD_BASE_URL}{CLOUD_ADMIN_GRIND_EVENTS_PATH}",
            payload={"items": [sample_grind_event]},
        )

        async with aiohttp.ClientSession() as session:
            api = MahlkoenigSyncApiClient(
                session, "user@example.com", "secret", store_id=3868, company_id=1001
            )
            items = await api.async_get_grind_events()

    assert len(items) == 1
    assert items[0]["eventUuid"] == "grind-uuid-1"


@pytest.mark.asyncio
async def test_sync_write_recipe_and_slots() -> None:
    """Verify Cloud Recipe creation and slot assignment requests."""
    with aioresponses() as mocked:
        mocked.post(
            f"{CLOUD_BASE_URL}{CLOUD_AUTH_TOKEN_PATH}",
            payload={"access_token": "jwt-1"},
        )
        mocked.post(
            f"{CLOUD_BASE_URL}{CLOUD_ADMIN_RECIPES_CREATE_PATH}",
            payload={"cloudRecipeId": 777, "name": "Test Shot"},
        )
        mocked.post(
            f"{CLOUD_BASE_URL}{CLOUD_ADMIN_RECIPE_SLOTS_PUT_PATH}",
            payload=[{"slot": 1, "deviceId": "dev-e64-001"}],
        )
        mocked.post(
            f"{CLOUD_BASE_URL}{CLOUD_DASHBOARD_STORES_MANAGED_PATH}",
            payload={"items": []},
        )

        async with aiohttp.ClientSession() as session:
            api = MahlkoenigSyncApiClient(
                session, "user@example.com", "secret", store_id=3868, company_id=1001
            )
            created = await api.async_create_cloud_recipe({"name": "Test Shot"})
            slots = await api.async_assign_recipe_slots(
                [{"deviceId": "dev-e64-001", "slot": 1, "recipe": {"cloudRecipeId": 777}}]
            )

    assert created["cloudRecipeId"] == 777
    assert slots[0]["slot"] == 1


@pytest.mark.asyncio
async def test_sync_403_raises_forbidden_not_auth_and_device_service_latest_works(
    sample_grind_event: dict[str, Any],
) -> None:
    """Verify HTTP 403 caches forbidden path (no false reauth) and device-service latest works."""
    with aioresponses() as mocked:
        mocked.post(
            f"{CLOUD_BASE_URL}{CLOUD_AUTH_TOKEN_PATH}",
            payload={"access_token": "consumer-jwt"},
        )
        mocked.post(f"{CLOUD_BASE_URL}{CLOUD_ADMIN_GRIND_EVENTS_PATH}", status=403)
        mocked.get(
            f"{CLOUD_BASE_URL}{CLOUD_DEVICE_LATEST_GRIND_PATH}?deviceId=dev-e64-001",
            payload=sample_grind_event,
        )

        async with aiohttp.ClientSession() as session:
            api = MahlkoenigSyncApiClient(
                session, "home@example.com", "secret", device_id="dev-e64-001"
            )
            with pytest.raises(MahlkoenigForbiddenError):
                await api.async_get_grind_events()
            # Second call is short-circuited without hitting HTTP again
            with pytest.raises(MahlkoenigForbiddenError):
                await api.async_get_grind_events()

            latest = await api.async_get_latest_grind_event("dev-e64-001")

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
