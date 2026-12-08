"""Async client for the Mahlkönig Sync Cloud API (sync.mahlkoenig.com)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
import logging
import time
from typing import Any

import aiohttp

from .const import (
    CLOUD_ADMIN_BREW_EVENTS_PATH,
    CLOUD_ADMIN_DEVICE_SETTINGS_PATH,
    CLOUD_ADMIN_DEVICE_STATUS_PATH,
    CLOUD_ADMIN_DEVICES_PATH,
    CLOUD_ADMIN_ERROR_EVENTS_PATH,
    CLOUD_ADMIN_FIRMWARE_QUERY_PATH,
    CLOUD_ADMIN_GRIND_EVENTS_PATH,
    CLOUD_ADMIN_GRIND_REPORT_PATH,
    CLOUD_ADMIN_MY_PROFILE_PATH,
    CLOUD_ADMIN_NOTIF_MARK_READ_PATH,
    CLOUD_ADMIN_NOTIF_QUERY_PATH,
    CLOUD_ADMIN_NOTIF_UNREAD_PATH,
    CLOUD_ADMIN_QUICK_STATS_PATH,
    CLOUD_ADMIN_RECIPE_SLOTS_FIND_PATH,
    CLOUD_ADMIN_RECIPE_SLOTS_PUT_PATH,
    CLOUD_ADMIN_RECIPE_THRESHOLD_GET_PATH,
    CLOUD_ADMIN_RECIPE_THRESHOLD_PUT_PATH,
    CLOUD_ADMIN_RECIPES_CREATE_PATH,
    CLOUD_ADMIN_RECIPES_MERGE_PATH,
    CLOUD_ADMIN_RECIPES_QUERY_PATH,
    CLOUD_ADMIN_STORES_MANAGED_PATH,
    CLOUD_AUTH_ACCOUNT_PATH,
    CLOUD_AUTH_TOKEN_PATH,
    CLOUD_BASE_URL,
    CLOUD_DASHBOARD_SHOT_HISTORY_PATH,
    CLOUD_DASHBOARD_STORES_MANAGED_PATH,
    CLOUD_DASHBOARD_STORES_PATH,
    CLOUD_DEVICE_BREW_FIND_PATH,
    CLOUD_DEVICE_FIRMWARE_CHECK_PATH,
    CLOUD_DEVICE_LATEST_GRIND_PATH,
    CLOUD_LOOKBACK_DAYS,
    CLOUD_TOKEN_TTL_S,
    RECENT_GRINDS_LIMIT,
)

_LOGGER = logging.getLogger(__name__)
_TOKEN_KEYS = ("access_token", "accessToken", "token", "id_token", "jwt")


class MahlkoenigApiError(Exception):
    """Generic error communicating with Mahlkönig Sync Cloud."""


class MahlkoenigAuthError(MahlkoenigApiError):
    """Authentication error (invalid/expired credentials — HTTP 401)."""


class MahlkoenigForbiddenError(MahlkoenigApiError):
    """Endpoint is forbidden for this account role (HTTP 403 — not a login failure)."""


@dataclass(slots=True)
class SyncDiscoveryResult:
    """Result of automatic account/store/device discovery on Mahlkönig Sync."""

    company_id: int | None = None
    stores: list[dict[str, Any]] = field(default_factory=list)
    devices: list[dict[str, Any]] = field(default_factory=list)


class MahlkoenigSyncApiClient:
    """Async client for all Mahlkönig Sync Cloud OpenAPI endpoints."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        username: str,
        password: str,
        *,
        store_id: int | None = None,
        company_id: int | None = None,
        device_id: str | None = None,
        base_url: str = CLOUD_BASE_URL,
    ) -> None:
        self._session = session
        self._username = username
        self._password = password
        self.store_id = store_id
        self.company_id = company_id
        self.device_id = device_id
        self._base_url = base_url.rstrip("/")
        self._token: str | None = None
        self._token_ts: float = 0.0
        self._forbidden_paths: set[str] = set()

    async def async_login(self) -> str:
        """Authenticate against security-service and store a fresh Bearer JWT."""
        url = f"{self._base_url}{CLOUD_AUTH_TOKEN_PATH}"
        payload = {
            "username": self._username,
            "password": self._password,
            "grant_type": "password",
        }
        try:
            async with self._session.post(
                url,
                json=payload,
                timeout=aiohttp.ClientTimeout(total=20),
            ) as resp:
                if resp.status in (400, 401, 403):
                    raise MahlkoenigAuthError(f"Sync Cloud login rejected (HTTP {resp.status})")
                if resp.status >= 400:
                    raise MahlkoenigApiError(f"Sync Cloud login failed (HTTP {resp.status})")
                data = await resp.json(content_type=None)
        except MahlkoenigApiError:
            raise
        except (aiohttp.ClientError, TimeoutError) as err:
            raise MahlkoenigApiError(f"Sync Cloud login connection error: {err}") from err

        token: str | None = None
        if isinstance(data, dict):
            for key in _TOKEN_KEYS:
                val = data.get(key)
                if isinstance(val, str) and val.strip():
                    token = val.strip()
                    break
        if not token:
            raise MahlkoenigAuthError("Sync Cloud login response did not include an access token")

        self._token = token
        self._token_ts = time.monotonic()
        return token

    async def _async_ensure_token(self) -> str:
        if not self._token or (time.monotonic() - self._token_ts) >= CLOUD_TOKEN_TTL_S:
            return await self.async_login()
        return self._token

    async def _async_request(
        self,
        method: str,
        path: str,
        *,
        json_body: Any | None = None,
        params: dict[str, Any] | None = None,
        retry_auth: bool = True,
    ) -> Any:
        """Send an authenticated JSON request with automatic single re-login on 401."""
        if path in self._forbidden_paths:
            raise MahlkoenigForbiddenError(f"Endpoint {path} is not permitted for this account")
        token = await self._async_ensure_token()
        url = f"{self._base_url}{path}"
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
        }
        try:
            async with self._session.request(
                method,
                url,
                json=json_body,
                params=params,
                headers=headers,
                timeout=aiohttp.ClientTimeout(total=25),
            ) as resp:
                if resp.status == 401:
                    if retry_auth:
                        await self.async_login()
                        return await self._async_request(
                            method,
                            path,
                            json_body=json_body,
                            params=params,
                            retry_auth=False,
                        )
                    raise MahlkoenigAuthError(f"Sync Cloud unauthorized on {path} (HTTP 401)")
                if resp.status == 403:
                    self._forbidden_paths.add(path)
                    raise MahlkoenigForbiddenError(
                        f"Sync Cloud endpoint {path} not available for this account role (HTTP 403)"
                    )
                if resp.status == 204:
                    return None
                if resp.status >= 400:
                    text = await resp.text()
                    raise MahlkoenigApiError(
                        f"Sync Cloud HTTP {resp.status} on {path}: {text[:200]}"
                    )
                ctype = resp.headers.get("Content-Type", "")
                if "application/json" in ctype or ctype == "":
                    raw = await resp.text()
                    if not raw.strip():
                        return None
                    return await resp.json(content_type=None)
                return await resp.text()
        except MahlkoenigApiError:
            raise
        except (aiohttp.ClientError, TimeoutError) as err:
            raise MahlkoenigApiError(f"Sync Cloud network error on {path}: {err}") from err

    # ── Account / Store / Device Auto-Discovery ──────────────────────────────

    async def async_get_account(self) -> dict[str, Any]:
        """Fetch security-service account info (contains company/org claims)."""
        data = await self._async_request("GET", CLOUD_AUTH_ACCOUNT_PATH)
        return data if isinstance(data, dict) else {}

    async def async_get_my_profile(self) -> dict[str, Any]:
        """Fetch admin-service profile including company and managed/barista stores."""
        data = await self._async_request("GET", CLOUD_ADMIN_MY_PROFILE_PATH)
        return data if isinstance(data, dict) else {}

    async def async_discover_account(self) -> SyncDiscoveryResult:
        """Auto-discover companyId, stores, and grinders with zero manual DevTools steps."""
        await self.async_login()
        result = SyncDiscoveryResult()

        # 1. Try security-service account + admin-service profile for companyId & stores
        try:
            account = await self.async_get_account()
            comp = (
                account.get("account", {}).get("details", {}).get("comp")
                if isinstance(account.get("account"), dict)
                else None
            )
            if isinstance(comp, int):
                result.company_id = comp
        except MahlkoenigApiError as err:
            _LOGGER.debug("Sync account lookup skipped: %s", err)

        try:
            profile = await self.async_get_my_profile()
            comp_obj = profile.get("company")
            if isinstance(comp_obj, dict) and isinstance(comp_obj.get("companyId"), int):
                result.company_id = comp_obj["companyId"]
            for store_list_key in ("managedStores", "baristaStores"):
                for item in profile.get(store_list_key) or []:
                    store = item.get("store") if isinstance(item, dict) and isinstance(item.get("store"), dict) else item
                    if (
                        isinstance(store, dict)
                        and store.get("storeId") is not None
                        and not any(s.get("storeId") == store["storeId"] for s in result.stores)
                    ):
                        result.stores.append(store)
        except MahlkoenigApiError as err:
            _LOGGER.debug("Sync profile lookup skipped: %s", err)

        # 2. Query stores via dashboard-service / admin-service
        pager_body: dict[str, Any] = {
            "pager": {"firstResult": 0, "pageSize": 50},
            "loadCompany": True,
        }
        if result.company_id is not None:
            pager_body["companyId"] = result.company_id

        for path in (
            CLOUD_DASHBOARD_STORES_MANAGED_PATH,
            CLOUD_ADMIN_STORES_MANAGED_PATH,
            CLOUD_DASHBOARD_STORES_PATH,
        ):
            if result.stores:
                break
            try:
                data = await self._async_request("POST", path, json_body=pager_body)
                items = data.get("items") if isinstance(data, dict) else None
                if isinstance(items, list):
                    for store in items:
                        if isinstance(store, dict) and store.get("storeId") is not None:
                            result.stores.append(store)
                            if result.company_id is None and isinstance(store.get("companyId"), int):
                                result.company_id = store["companyId"]
            except MahlkoenigApiError as err:
                _LOGGER.debug("Store query %s failed: %s", path, err)

        # 3. Discover devices for the discovered store(s) / company
        try:
            store_ids = [int(s["storeId"]) for s in result.stores if s.get("storeId") is not None]
            result.devices = await self.async_get_devices(
                store_id=store_ids[0] if len(store_ids) == 1 else None,
                company_id=result.company_id,
            )
            if not result.stores:
                for dev in result.devices:
                    if dev.get("storeId") is not None:
                        st = dev.get("store") if isinstance(dev.get("store"), dict) else {
                            "storeId": dev["storeId"],
                            "info": {"name": f"Store {dev['storeId']}"},
                        }
                        if not any(s.get("storeId") == st.get("storeId") for s in result.stores):
                            result.stores.append(st)
                    if result.company_id is None and isinstance(dev.get("companyId"), int):
                        result.company_id = dev["companyId"]
        except MahlkoenigApiError as err:
            _LOGGER.debug("Device auto-discovery skipped: %s", err)

        return result

    # ── Read Endpoints ───────────────────────────────────────────────────────

    async def async_get_devices(
        self,
        *,
        store_id: int | None = None,
        company_id: int | None = None,
    ) -> list[dict[str, Any]]:
        """Query registered devices (grinders & scales) including DeviceStatus."""
        body: dict[str, Any] = {
            "pager": {"firstResult": 0, "pageSize": 50},
            "loadStatus": True,
            "loadStore": True,
            "loadBindings": True,
        }
        effective_store = store_id if store_id is not None else self.store_id
        effective_company = company_id if company_id is not None else self.company_id
        if effective_store is not None:
            body["storeId"] = int(effective_store)
        if effective_company is not None:
            body["companyId"] = int(effective_company)

        data = await self._async_request("POST", CLOUD_ADMIN_DEVICES_PATH, json_body=body)
        items = data.get("items") if isinstance(data, dict) else None
        return [x for x in items if isinstance(x, dict)] if isinstance(items, list) else []

    async def async_get_latest_device_status(self, device_id: str | None = None) -> dict[str, Any] | None:
        """Query the latest DeviceStatusEntity for the configured grinder."""
        body: dict[str, Any] = {
            "pager": {"firstResult": 0, "pageSize": 1},
            "orderBy": "cloudDate",
            "orderDir": "DESC",
        }
        dev = device_id or self.device_id
        if dev:
            body["deviceId"] = dev
        elif self.store_id is not None:
            body["storeIds"] = [int(self.store_id)]

        data = await self._async_request("POST", CLOUD_ADMIN_DEVICE_STATUS_PATH, json_body=body)
        items = data.get("items") if isinstance(data, dict) else None
        if isinstance(items, list) and items and isinstance(items[0], dict):
            return items[0]
        return None

    async def async_get_device_settings(self, device_id: str | None = None) -> dict[str, Any] | None:
        """Query latest DeviceSettingsEntity snapshot."""
        body: dict[str, Any] = {
            "pager": {"firstResult": 0, "pageSize": 1},
            "orderBy": "cloudDate",
            "orderDir": "DESC",
        }
        dev = device_id or self.device_id
        if dev:
            body["deviceId"] = dev
        elif self.store_id is not None:
            body["storeIds"] = [int(self.store_id)]

        data = await self._async_request("POST", CLOUD_ADMIN_DEVICE_SETTINGS_PATH, json_body=body)
        items = data.get("items") if isinstance(data, dict) else None
        if isinstance(items, list) and items and isinstance(items[0], dict):
            return items[0]
        return None

    async def async_get_grind_events(
        self,
        *,
        limit: int = RECENT_GRINDS_LIMIT,
        lookback_days: int = CLOUD_LOOKBACK_DAYS,
    ) -> list[dict[str, Any]]:
        """Fetch recent GrindEvent records directly (works immediately even without Sync Scale)."""
        from_iso = (
            datetime.now(UTC) - timedelta(days=lookback_days)
        ).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        body: dict[str, Any] = {
            "pager": {"firstResult": 0, "pageSize": limit},
            "orderBy": "cloudDate",
            "orderDir": "DESC",
            "cloudDateRange": {"from": from_iso, "to": None},
            "loadDevice": True,
        }
        if self.device_id:
            body["deviceId"] = self.device_id
        elif self.store_id is not None:
            body["storeIds"] = [int(self.store_id)]
        if self.company_id is not None:
            body["companyId"] = int(self.company_id)

        data = await self._async_request("POST", CLOUD_ADMIN_GRIND_EVENTS_PATH, json_body=body)
        items = data.get("items") if isinstance(data, dict) else None
        return [x for x in items if isinstance(x, dict)] if isinstance(items, list) else []

    async def async_get_latest_grind_event(
        self, device_id: str | None = None
    ) -> dict[str, Any] | None:
        """Fetch latest GrindEvent via device-service (works on Home/Consumer accounts)."""
        dev = device_id or self.device_id
        if not dev:
            return None
        data = await self._async_request(
            "GET", CLOUD_DEVICE_LATEST_GRIND_PATH, params={"deviceId": dev}
        )
        return data if isinstance(data, dict) and data.get("eventUuid") else None

    async def async_find_device_brew_events(
        self,
        device_id: str | None = None,
        *,
        limit: int = RECENT_GRINDS_LIMIT,
    ) -> list[dict[str, Any]]:
        """Fetch BrewEvents via device-service (works on Home/Consumer accounts)."""
        dev = device_id or self.device_id
        if not dev:
            return []
        body: dict[str, Any] = {
            "deviceId": dev,
            "pager": {"firstResult": 0, "pageSize": limit},
            "orderBy": "cloudDate",
            "orderDir": "DESC",
        }
        data = await self._async_request("POST", CLOUD_DEVICE_BREW_FIND_PATH, json_body=body)
        if isinstance(data, list):
            return [x for x in data if isinstance(x, dict)]
        if isinstance(data, dict) and isinstance(data.get("items"), list):
            return [x for x in data["items"] if isinstance(x, dict)]
        return []

    async def async_check_firmware_update(
        self,
        device_id: str | None = None,
        *,
        device_type: str | None = None,
        current_ver: int = 0,
    ) -> dict[str, Any] | None:
        """Check latest firmware via device-service (works on Home/Consumer accounts)."""
        dev = device_id or self.device_id
        if not dev:
            return None
        params: dict[str, Any] = {"deviceId": dev, "currentVer": current_ver}
        if device_type:
            params["type"] = device_type
        data = await self._async_request(
            "GET", CLOUD_DEVICE_FIRMWARE_CHECK_PATH, params=params
        )
        if isinstance(data, dict) and isinstance(data.get("payload"), dict):
            return data["payload"]
        return None

    async def async_get_shot_history(
        self,
        *,
        limit: int = RECENT_GRINDS_LIMIT,
        lookback_days: int = CLOUD_LOOKBACK_DAYS,
    ) -> list[dict[str, Any]]:
        """Fetch paired grind+brew ShotHistory records (Sync Scale & ShotQuality)."""
        if self.store_id is None:
            return []
        from_iso = (
            datetime.now(UTC) - timedelta(days=lookback_days)
        ).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        body: dict[str, Any] = {
            "storeId": int(self.store_id),
            "grinderId": self.device_id,
            "cloudDate": {"from": from_iso, "to": None},
            "pager": {"firstResult": 0, "pageSize": limit},
            "orderBy": "brew.cloudDate",
            "orderDir": "DESC",
        }
        data = await self._async_request("POST", CLOUD_DASHBOARD_SHOT_HISTORY_PATH, json_body=body)
        items = data.get("items") if isinstance(data, dict) else None
        return [x for x in items if isinstance(x, dict)] if isinstance(items, list) else []

    async def async_get_brew_events(
        self,
        *,
        limit: int = RECENT_GRINDS_LIMIT,
        lookback_days: int = CLOUD_LOOKBACK_DAYS,
    ) -> list[dict[str, Any]]:
        """Fetch recent BrewEvent records."""
        from_iso = (
            datetime.now(UTC) - timedelta(days=lookback_days)
        ).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        body: dict[str, Any] = {
            "pager": {"firstResult": 0, "pageSize": limit},
            "orderBy": "cloudDate",
            "orderDir": "DESC",
            "cloudDateRange": {"from": from_iso, "to": None},
        }
        if self.device_id:
            body["grinderId"] = self.device_id
        elif self.store_id is not None:
            body["storeIds"] = [int(self.store_id)]

        data = await self._async_request("POST", CLOUD_ADMIN_BREW_EVENTS_PATH, json_body=body)
        items = data.get("items") if isinstance(data, dict) else None
        return [x for x in items if isinstance(x, dict)] if isinstance(items, list) else []

    async def async_get_error_events(self, *, limit: int = 20) -> list[dict[str, Any]]:
        """Fetch recent ErrorEvent records for the grinder/store."""
        body: dict[str, Any] = {
            "pager": {"firstResult": 0, "pageSize": limit},
            "orderBy": "cloudDate",
            "orderDir": "DESC",
        }
        if self.device_id:
            body["deviceId"] = self.device_id
        elif self.store_id is not None:
            body["storeIds"] = [int(self.store_id)]

        data = await self._async_request("POST", CLOUD_ADMIN_ERROR_EVENTS_PATH, json_body=body)
        items = data.get("items") if isinstance(data, dict) else None
        return [x for x in items if isinstance(x, dict)] if isinstance(items, list) else []

    async def async_get_quick_stats(self) -> dict[str, Any] | None:
        """Fetch StoreQuickStats (totalGrinds, totalShots, shotsOnTarget, etc.)."""
        body: dict[str, Any] = {"pager": {"firstResult": 0, "pageSize": 25}}
        if self.store_id is not None:
            body["storeIds"] = [int(self.store_id)]
        if self.company_id is not None:
            body["companyIds"] = [int(self.company_id)]

        data = await self._async_request("POST", CLOUD_ADMIN_QUICK_STATS_PATH, json_body=body)
        items = data.get("items") if isinstance(data, dict) else None
        if isinstance(items, list) and items:
            if self.store_id is not None:
                for row in items:
                    if isinstance(row, dict) and row.get("storeId") == self.store_id:
                        return row
            if isinstance(items[0], dict):
                return items[0]
        return None

    async def async_get_grind_count_report(
        self, *, lookback_days: int = CLOUD_LOOKBACK_DAYS
    ) -> dict[str, Any] | None:
        """Fetch Commercial grind-count-report (HTTP 403 on Home/Consumer accounts)."""
        from_iso = (
            datetime.now(UTC) - timedelta(days=lookback_days)
        ).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        body: dict[str, Any] = {
            "cloudDateRange": {"from": from_iso, "to": None},
        }
        if self.device_id:
            body["deviceId"] = self.device_id
        if self.store_id is not None:
            body["storeId"] = int(self.store_id)
        if self.company_id is not None:
            body["companyId"] = int(self.company_id)
        data = await self._async_request("POST", CLOUD_ADMIN_GRIND_REPORT_PATH, json_body=body)
        return data if isinstance(data, dict) else None

    async def async_get_cloud_recipes(self, *, model: str | None = None) -> list[dict[str, Any]]:
        """Fetch Mahlkönig Sync Cloud Recipes."""
        body: dict[str, Any] = {
            "pager": {"firstResult": 0, "pageSize": 100},
            "orderBy": "name",
            "orderDir": "ASC",
        }
        if self.company_id is not None:
            body["companyId"] = int(self.company_id)
        if model:
            body["model"] = model

        data = await self._async_request("POST", CLOUD_ADMIN_RECIPES_QUERY_PATH, json_body=body)
        items = data.get("items") if isinstance(data, dict) else None
        return [x for x in items if isinstance(x, dict)] if isinstance(items, list) else []

    async def async_get_device_recipe_slots(self, device_id: str | None = None) -> list[dict[str, Any]]:
        """Fetch CloudRecipeSlot assignments for a device."""
        dev = device_id or self.device_id
        if not dev:
            return []
        data = await self._async_request(
            "GET",
            CLOUD_ADMIN_RECIPE_SLOTS_FIND_PATH,
            params={"deviceId": dev},
        )
        return [x for x in data if isinstance(x, dict)] if isinstance(data, list) else []

    async def async_get_recipe_threshold(self) -> dict[str, Any] | None:
        """Fetch company RecipeThreshold quality targets."""
        if self.company_id is None:
            return None
        data = await self._async_request(
            "GET",
            CLOUD_ADMIN_RECIPE_THRESHOLD_GET_PATH,
            params={"key": str(self.company_id)},
        )
        return data if isinstance(data, dict) else None

    async def async_get_firmware_releases(self, *, device_type: str | None = None) -> list[dict[str, Any]]:
        """Fetch available firmware records from admin-service."""
        body: dict[str, Any] = {
            "pager": {"firstResult": 0, "pageSize": 20},
            "orderBy": "version",
            "orderDir": "DESC",
        }
        if device_type:
            body["type"] = device_type
        data = await self._async_request("POST", CLOUD_ADMIN_FIRMWARE_QUERY_PATH, json_body=body)
        items = data.get("items") if isinstance(data, dict) else None
        return [x for x in items if isinstance(x, dict)] if isinstance(items, list) else []

    async def async_get_unread_notification_count(self) -> int:
        """Fetch unread Sync Cloud notification count."""
        data = await self._async_request("GET", CLOUD_ADMIN_NOTIF_UNREAD_PATH)
        if isinstance(data, int):
            return data
        if isinstance(data, str) and data.strip().isdigit():
            return int(data.strip())
        return 0

    async def async_get_notifications(self, *, unread_only: bool = True, limit: int = 20) -> list[dict[str, Any]]:
        """Fetch Sync Cloud notifications."""
        body: dict[str, Any] = {
            "pager": {"firstResult": 0, "pageSize": limit},
            "orderBy": "created.date",
            "orderDir": "DESC",
        }
        if unread_only:
            body["read"] = False
        data = await self._async_request("POST", CLOUD_ADMIN_NOTIF_QUERY_PATH, json_body=body)
        items = data.get("items") if isinstance(data, dict) else None
        return [x for x in items if isinstance(x, dict)] if isinstance(items, list) else []

    # ── Write Endpoints ──────────────────────────────────────────────────────

    async def async_create_cloud_recipe(self, recipe: dict[str, Any]) -> dict[str, Any]:
        """Create a new CloudRecipe in Mahlkönig Sync."""
        payload = dict(recipe)
        if self.company_id is not None and "companyId" not in payload:
            payload["companyId"] = int(self.company_id)
        data = await self._async_request("POST", CLOUD_ADMIN_RECIPES_CREATE_PATH, json_body=payload)
        return data if isinstance(data, dict) else {}

    async def async_update_cloud_recipe(self, recipe: dict[str, Any]) -> dict[str, Any]:
        """Update (merge) an existing CloudRecipe in Mahlkönig Sync."""
        payload = dict(recipe)
        if self.company_id is not None and "companyId" not in payload:
            payload["companyId"] = int(self.company_id)
        data = await self._async_request("POST", CLOUD_ADMIN_RECIPES_MERGE_PATH, json_body=payload)
        return data if isinstance(data, dict) else {}

    async def async_assign_recipe_slots(self, slots: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Assign one or more CloudRecipeSlots to the grinder."""
        data = await self._async_request("POST", CLOUD_ADMIN_RECIPE_SLOTS_PUT_PATH, json_body=slots)
        return [x for x in data if isinstance(x, dict)] if isinstance(data, list) else []

    async def async_update_recipe_threshold(self, threshold: dict[str, Any]) -> dict[str, Any]:
        """Update company RecipeThreshold values."""
        payload = dict(threshold)
        if self.company_id is not None and "companyId" not in payload:
            payload["companyId"] = int(self.company_id)
        data = await self._async_request(
            "POST", CLOUD_ADMIN_RECIPE_THRESHOLD_PUT_PATH, json_body=payload
        )
        return data if isinstance(data, dict) else {}

    async def async_mark_notifications_read(self, notification_ids: list[int]) -> Any:
        """Mark the given notification IDs as read."""
        return await self._async_request(
            "POST",
            CLOUD_ADMIN_NOTIF_MARK_READ_PATH,
            json_body={"notificationIds": notification_ids},
        )
