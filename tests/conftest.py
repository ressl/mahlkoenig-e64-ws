"""Shared pytest fixtures for Mahlkönig E64 WS tests."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

pytest_plugins = "pytest_homeassistant_custom_component"


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: Any) -> None:
    """Enable loading custom_components/mahlkoenig_e64_ws in every HA test."""


@pytest.fixture
def sample_device() -> dict[str, Any]:
    """Sample Mahlkönig Sync Cloud Device record with nested DeviceStatus."""
    return {
        "deviceId": "dev-e64-001",
        "serial": "E64WS-2026-0042",
        "companyId": 1001,
        "storeId": 3868,
        "name": "Kitchen E64 WS",
        "type": "E64WS",
        "status": {
            "deviceId": "dev-e64-001",
            "cloudDate": "2026-11-28T10:15:00Z",
            "status": {
                "discUsageTime": 18000,
                "discHealth": 88,
                "motorTemperature": 34,
                "motorOnTime": 21600,
                "wifiOnTime": 86400,
                "wifiConnectTime": 86350,
                "hmiSwVersion": "V01.16",
                "espSwVersion": "V03.02",
                "bundleVersion": "1.16.24",
                "standbyActive": False,
                "timeZone": "Europe/Zurich",
            },
        },
    }


@pytest.fixture
def sample_grind_event() -> dict[str, Any]:
    """Sample GrindEvent record from admin-service/event/grind-event/query."""
    now_iso = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {
        "eventUuid": "grind-uuid-1",
        "deviceId": "dev-e64-001",
        "storeId": 3868,
        "cloudDate": now_iso,
        "payload": {
            "recipeIndex": 1,
            "recipeMode": "GBS",
            "recipeType": "ESPRESSO",
            "filterType": "DOUBLE",
            "triggerMode": "PORTAFILTER",
            "durationActual": 5400,
            "durationRecipe": 5500,
            "dddActual": 312,
            "dddRecipe": 310,
            "weightActual": 18200,
            "weightRecipe": 18000,
            "brewTimeRecipe": 28000,
            "successful": True,
            "recipeM2mLinked": True,
            "cloudRecipeId": 501,
        },
    }


@pytest.fixture
def sample_shot_history(sample_grind_event: dict[str, Any]) -> list[dict[str, Any]]:
    """Sample ShotHistory item pairing grind with a Sync Scale brew event."""
    return [
        {
            "grind": sample_grind_event,
            "brew": {
                "eventUuid": "brew-uuid-1",
                "cloudDate": sample_grind_event["cloudDate"],
                "payload": {
                    "mass": 38200,
                    "duration": 27600,
                    "grindEventUuid": "grind-uuid-1",
                    "grinderId": "dev-e64-001",
                    "validity": True,
                },
                "shotQuality": {
                    "overall": "GOOD",
                    "brewTime": "GOOD",
                    "grindWeight": "GOOD",
                    "grindTime": "GOOD",
                },
            },
        }
    ]


@pytest.fixture
def sample_cloud_recipes() -> list[dict[str, Any]]:
    """Sample Mahlkönig Sync CloudRecipe list."""
    return [
        {
            "cloudRecipeId": 501,
            "companyId": 1001,
            "model": "E64WS",
            "name": "House Espresso",
            "bean": "Ethiopia Guji",
            "type": "ESPRESSO",
            "mode": "GBS",
            "grindWeight": 18000,
            "grindTime": 5500,
            "coarseness": 310,
            "brewWeight": 38000,
            "brewTemperature": 93,
            "brewTime": 28000,
            "brewRatio": 2.11,
            "status": "ACTIVE",
        },
        {
            "cloudRecipeId": 502,
            "companyId": 1001,
            "model": "E64WS",
            "name": "Decaf Night",
            "bean": "Colombia Decaf",
            "type": "ESPRESSO",
            "mode": "GBW",
            "grindWeight": 17500,
            "grindTime": 5200,
            "coarseness": 295,
            "brewWeight": 35000,
            "brewTemperature": 92,
            "brewTime": 26000,
            "brewRatio": 2.0,
            "status": "ACTIVE",
        },
    ]
