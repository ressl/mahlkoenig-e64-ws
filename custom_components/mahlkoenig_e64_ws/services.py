"""Home Assistant services for Mahlkönig E64 WS (Sync Cloud, Local GbS & Local WSS)."""

from __future__ import annotations

import base64
import logging
from pathlib import Path
from typing import Any

from homeassistant.core import HomeAssistant, ServiceCall, ServiceResponse, SupportsResponse
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.service import async_register_admin_service
import voluptuous as vol

from .const import (
    DEV_BURR_MAX_UM,
    DEV_BURR_MIN_UM,
    DOMAIN,
    LOCAL_DEV_GRINDER_ACTIONS,
    LOCAL_DEV_READ_COMMANDS,
    LOCAL_READ_ONLY_COMMANDS,
    LOCAL_SPLASH_MAX_BYTES,
)
from .coordinator import MahlkoenigE64WsCoordinator
from .gbs_server import MachineStatus
from .local_db import LocalDatabaseError, parse_machine_logs_zip
from .local_wss import LocalWssError
from .sync_api import MahlkoenigApiError

_LOGGER = logging.getLogger(__name__)
_SENSITIVE_WSS_KEY_FRAGMENTS = (
    "pass",
    "pwd",
    "secret",
    "token",
    "ssid",
    "login",
    "pin",
    "hash",
    "cookie",
    "auth",
    "key",
    "psk",
)
_MAX_SPLASH_B64_CHARS = (LOCAL_SPLASH_MAX_BYTES * 4 // 3) + 1024


def _scrub_sensitive_wss_response(obj: Any) -> Any:
    """Recursively redact sensitive keys from raw WSS query responses (e.g. dev config dumps)."""
    if isinstance(obj, dict):
        cleaned: dict[str, Any] = {}
        for k, v in obj.items():
            low = str(k).lower()
            if any(frag in low for frag in _SENSITIVE_WSS_KEY_FRAGMENTS):
                cleaned[k] = "<redacted>"
            else:
                cleaned[k] = _scrub_sensitive_wss_response(v)
        return cleaned
    if isinstance(obj, list):
        return [_scrub_sensitive_wss_response(item) for item in obj]
    return obj

SERVICE_FORCE_REFRESH = "force_refresh"
SERVICE_REPORT_SHOT = "report_shot"
SERVICE_ABORT_SHOT = "abort_shot"
SERVICE_ARM_SHOT = "arm_shot"
SERVICE_SET_GBS_MACHINE_STATE = "set_gbs_machine_state"
SERVICE_CREATE_CLOUD_RECIPE = "create_cloud_recipe"
SERVICE_UPDATE_CLOUD_RECIPE = "update_cloud_recipe"
SERVICE_ASSIGN_RECIPE_SLOT = "assign_recipe_slot"
SERVICE_UPDATE_RECIPE_THRESHOLDS = "update_recipe_thresholds"
SERVICE_MARK_NOTIFICATIONS_READ = "mark_notifications_read"
SERVICE_QUERY_LOCAL_WSS = "query_local_wss"
SERVICE_GET_LOCAL_DATABASE_SUMMARY = "get_local_database_summary"
SERVICE_GET_LOCAL_MACHINE_LOGS = "get_local_machine_logs"
SERVICE_REBOOT = "reboot"
SERVICE_RESET_ESP = "reset_esp"
SERVICE_UPLOAD_SPLASH_SCREEN = "upload_splash_screen"
SERVICE_SEND_DEV_WSS_ACTION = "send_dev_wss_action"

ALL_SERVICES = (
    SERVICE_FORCE_REFRESH,
    SERVICE_REPORT_SHOT,
    SERVICE_ABORT_SHOT,
    SERVICE_ARM_SHOT,
    SERVICE_SET_GBS_MACHINE_STATE,
    SERVICE_CREATE_CLOUD_RECIPE,
    SERVICE_UPDATE_CLOUD_RECIPE,
    SERVICE_ASSIGN_RECIPE_SLOT,
    SERVICE_UPDATE_RECIPE_THRESHOLDS,
    SERVICE_MARK_NOTIFICATIONS_READ,
    SERVICE_QUERY_LOCAL_WSS,
    SERVICE_GET_LOCAL_DATABASE_SUMMARY,
    SERVICE_GET_LOCAL_MACHINE_LOGS,
    SERVICE_REBOOT,
    SERVICE_RESET_ESP,
    SERVICE_UPLOAD_SPLASH_SCREEN,
    SERVICE_SEND_DEV_WSS_ACTION,
)

_MACHINE_STATUS_MAP: dict[str, MachineStatus] = {
    "off": MachineStatus.OFF,
    "on": MachineStatus.ON,
    "eco": MachineStatus.ECO,
    "testing": MachineStatus.TESTING,
    "fault": MachineStatus.FAULT,
}


def _resolve_coordinator(hass: HomeAssistant, entry_id: str | None) -> MahlkoenigE64WsCoordinator:
    coordinators: dict[str, MahlkoenigE64WsCoordinator] = hass.data.get(DOMAIN, {}).get(
        "coordinators", {}
    )
    if not coordinators:
        raise HomeAssistantError("No Mahlkönig E64 WS integration instance is configured")
    if entry_id:
        coord = coordinators.get(entry_id)
        if coord is None:
            raise HomeAssistantError(f"Unknown Mahlkönig E64 WS config entry_id '{entry_id}'")
        return coord
    return next(iter(coordinators.values()))


def _build_recipe_payload(data: dict[str, Any], *, is_update: bool) -> dict[str, Any]:
    payload: dict[str, Any] = {}
    if is_update and "cloud_recipe_id" in data:
        payload["cloudRecipeId"] = int(data["cloud_recipe_id"])
    for src, dst in (
        ("name", "name"),
        ("bean", "bean"),
        ("model", "model"),
        ("mode", "mode"),
        ("recipe_type", "type"),
        ("icon", "icon"),
        ("status", "status"),
    ):
        if src in data and data[src] is not None:
            payload[dst] = str(data[src])
    if "coarseness_um" in data and data["coarseness_um"] is not None:
        payload["coarseness"] = int(data["coarseness_um"])
    if "grind_weight_g" in data and data["grind_weight_g"] is not None:
        payload["grindWeight"] = int(round(float(data["grind_weight_g"]) * 1000))
    if "grind_time_s" in data and data["grind_time_s"] is not None:
        payload["grindTime"] = int(round(float(data["grind_time_s"]) * 1000))
    if "brew_weight_g" in data and data["brew_weight_g"] is not None:
        payload["brewWeight"] = int(round(float(data["brew_weight_g"]) * 1000))
    if "brew_time_s" in data and data["brew_time_s"] is not None:
        payload["brewTime"] = int(round(float(data["brew_time_s"]) * 1000))
    if "brew_temperature_c" in data and data["brew_temperature_c"] is not None:
        payload["brewTemperature"] = int(round(float(data["brew_temperature_c"])))
    if "brew_ratio" in data and data["brew_ratio"] is not None:
        payload["brewRatio"] = round(float(data["brew_ratio"]), 2)
    return payload


def async_register_services(hass: HomeAssistant) -> None:
    """Register all Mahlkönig E64 WS domain services (idempotent)."""
    if hass.services.has_service(DOMAIN, SERVICE_FORCE_REFRESH):
        return

    async def handle_force_refresh(call: ServiceCall) -> None:
        coord = _resolve_coordinator(hass, call.data.get("entry_id"))
        await coord.async_force_refresh(include_slow=bool(call.data.get("include_slow", True)))

    async def handle_report_shot(call: ServiceCall) -> ServiceResponse:
        coord = _resolve_coordinator(hass, call.data.get("entry_id"))
        if not coord.gbs_enabled:
            raise HomeAssistantError("Local Grind-by-Sync (GbS) server is not enabled")
        record = coord.report_gbs_shot(
            duration_s=float(call.data["duration_s"]),
            weight_g=float(call.data["weight_g"]),
            aborted=bool(call.data.get("aborted", False)),
            source=str(call.data.get("source") or "service"),
        )
        return {
            "duration_s": round(record.duration_ms / 1000.0, 1),
            "weight_g": record.weight_g,
            "aborted": record.aborted,
            "in_grinder_range": record.in_grinder_range,
            "source": record.source,
            "grinder_connected": coord.gbs_machine.is_connected(),
        }

    async def handle_abort_shot(call: ServiceCall) -> None:
        coord = _resolve_coordinator(hass, call.data.get("entry_id"))
        if not coord.gbs_enabled:
            raise HomeAssistantError("Local Grind-by-Sync (GbS) server is not enabled")
        coord.abort_gbs_shot(source="service_abort")

    async def handle_arm_shot(call: ServiceCall) -> None:
        coord = _resolve_coordinator(hass, call.data.get("entry_id"))
        if not coord.gbs_enabled:
            raise HomeAssistantError("Local Grind-by-Sync (GbS) server is not enabled")
        coord.arm_gbs_shot()

    async def handle_set_gbs_machine_state(call: ServiceCall) -> None:
        coord = _resolve_coordinator(hass, call.data.get("entry_id"))
        if not coord.gbs_enabled:
            raise HomeAssistantError("Local Grind-by-Sync (GbS) server is not enabled")
        if "status" in call.data:
            coord.gbs_machine.base_status = _MACHINE_STATUS_MAP[str(call.data["status"]).lower()]
        if "tank_full" in call.data:
            coord.gbs_machine.set_tank_full(bool(call.data["tank_full"]))
        if "bg_sens_temp" in call.data or "bg_set_temp" in call.data:
            sens = float(call.data.get("bg_sens_temp", coord.gbs_machine.bg_sens_temp))
            target = (
                float(call.data["bg_set_temp"]) if "bg_set_temp" in call.data else None
            )
            coord.gbs_machine.set_machine_temp(sens, target)
        if "flowrate_ml_s" in call.data:
            coord.gbs_machine.set_flowrate(float(call.data["flowrate_ml_s"]))
        coord._sync_gbs_into_data()

    async def handle_create_cloud_recipe(call: ServiceCall) -> ServiceResponse:
        coord = _resolve_coordinator(hass, call.data.get("entry_id"))
        if not coord.cloud_enabled or not coord.sync_api:
            raise HomeAssistantError("Mahlkönig Sync Cloud is not enabled")
        payload = _build_recipe_payload(dict(call.data), is_update=False)
        if "model" not in payload and coord.data:
            payload["model"] = coord.data.model
        try:
            created = await coord.sync_api.async_create_cloud_recipe(payload)
        except MahlkoenigApiError as err:
            raise HomeAssistantError(f"Could not create Cloud Recipe: {err}") from err
        await coord.async_force_refresh(include_slow=True)
        return {"recipe": created}

    async def handle_update_cloud_recipe(call: ServiceCall) -> ServiceResponse:
        coord = _resolve_coordinator(hass, call.data.get("entry_id"))
        if not coord.cloud_enabled or not coord.sync_api:
            raise HomeAssistantError("Mahlkönig Sync Cloud is not enabled")
        payload = _build_recipe_payload(dict(call.data), is_update=True)
        try:
            updated = await coord.sync_api.async_update_cloud_recipe(payload)
        except MahlkoenigApiError as err:
            raise HomeAssistantError(f"Could not update Cloud Recipe: {err}") from err
        await coord.async_force_refresh(include_slow=True)
        return {"recipe": updated}

    async def handle_assign_recipe_slot(call: ServiceCall) -> ServiceResponse:
        coord = _resolve_coordinator(hass, call.data.get("entry_id"))
        if not coord.cloud_enabled or not coord.sync_api:
            raise HomeAssistantError("Mahlkönig Sync Cloud is not enabled")
        if not coord.data or not coord.data.device_id:
            raise HomeAssistantError("No grinder deviceId available in Sync Cloud")
        recipe_id = int(call.data["cloud_recipe_id"])
        slot_num = int(call.data["slot"])
        recipe_obj: dict[str, Any] = {"cloudRecipeId": recipe_id}
        for r in coord.data.cloud_recipes:
            if r.get("cloudRecipeId") == recipe_id:
                recipe_obj = dict(r)
                break
        slot_entry: dict[str, Any] = {
            "deviceId": coord.data.device_id,
            "slot": slot_num,
            "recipe": recipe_obj,
        }
        if coord.sync_api.store_id is not None:
            slot_entry["storeId"] = int(coord.sync_api.store_id)
        try:
            saved = await coord.sync_api.async_assign_recipe_slots([slot_entry])
        except MahlkoenigApiError as err:
            raise HomeAssistantError(f"Could not assign recipe slot: {err}") from err
        await coord.async_force_refresh(include_slow=True)
        return {"slots": saved}

    async def handle_update_recipe_thresholds(call: ServiceCall) -> ServiceResponse:
        coord = _resolve_coordinator(hass, call.data.get("entry_id"))
        if not coord.cloud_enabled or not coord.sync_api:
            raise HomeAssistantError("Mahlkönig Sync Cloud is not enabled")
        payload: dict[str, Any] = {}
        if "brew_time" in call.data:
            payload["brewTime"] = [int(x) for x in call.data["brew_time"]]
        if "grind_time" in call.data:
            payload["grindTime"] = [int(x) for x in call.data["grind_time"]]
        if "grind_weight" in call.data:
            payload["grindWeight"] = [int(x) for x in call.data["grind_weight"]]
        try:
            updated = await coord.sync_api.async_update_recipe_threshold(payload)
        except MahlkoenigApiError as err:
            raise HomeAssistantError(f"Could not update recipe thresholds: {err}") from err
        await coord.async_force_refresh(include_slow=True)
        return {"threshold": updated}

    async def handle_mark_notifications_read(call: ServiceCall) -> None:
        coord = _resolve_coordinator(hass, call.data.get("entry_id"))
        if not coord.cloud_enabled or not coord.sync_api:
            raise HomeAssistantError("Mahlkönig Sync Cloud is not enabled")
        ids = call.data.get("notification_ids")
        if not ids and coord.data:
            ids = [
                int(n["notificationId"])
                for n in coord.data.notifications
                if isinstance(n.get("notificationId"), int)
            ]
        if ids:
            try:
                await coord.sync_api.async_mark_notifications_read([int(i) for i in ids])
            except MahlkoenigApiError as err:
                raise HomeAssistantError(f"Could not mark notifications read: {err}") from err
            await coord.async_force_refresh(include_slow=False)

    async def handle_query_local_wss(call: ServiceCall) -> ServiceResponse:
        coord = _resolve_coordinator(hass, call.data.get("entry_id"))
        if not coord.local_wss_enabled or not coord.local_wss:
            raise HomeAssistantError("Local On-Grinder WSS is not enabled")
        command = str(call.data["command"])
        try:
            result = await coord.local_wss.async_query_command(command)
        except (LocalWssError, ValueError) as err:
            raise HomeAssistantError(f"Local WSS query failed: {err}") from err
        return {"command": command, "response": _scrub_sensitive_wss_response(result)}

    async def handle_get_local_database_summary(call: ServiceCall) -> ServiceResponse:
        coord = _resolve_coordinator(hass, call.data.get("entry_id"))
        if not coord.local_wss_enabled or not coord.local_wss:
            raise HomeAssistantError("Local On-Grinder HTTPS/WSS is not enabled")
        refresh = bool(call.data.get("refresh", True))
        limit = int(call.data.get("limit", 20))
        snap = coord.data.local_db if coord.data else None
        if refresh or snap is None:
            try:
                snap = await coord.async_refresh_local_db(force=True)
            except (LocalWssError, LocalDatabaseError) as err:
                raise HomeAssistantError(f"Could not read local E64 WS database: {err}") from err
        if snap is None:
            raise HomeAssistantError("Local E64 WS database snapshot is unavailable")
        return {
            "totals": {
                "total_grinds": snap.total_grinds,
                "successful_grinds": snap.successful_grinds,
                "total_coffee_ground_g": snap.total_coffee_ground_g,
                "total_grind_time_s": snap.total_grind_time_s,
                "grinds_today": snap.grinds_today,
                "coffee_ground_today_g": snap.coffee_ground_today_g,
            },
            "selected_recipe_index": snap.selected_recipe_index,
            "gbs_predicted_um": snap.gbs_predicted_um,
            "last_gbw_calibration_date": snap.last_gbw_calibration_date,
            "overshoot_weight_g": snap.overshoot_weight_g,
            "portafilter_detection_enabled": snap.portafilter_detection_enabled,
            "agsa_upon_recipe_change": snap.agsa_upon_recipe_change,
            "m2m_active_machine": snap.m2m_active_machine,
            "recipes": snap.recipes,
            "portafilters": snap.portafilters,
            "active_alerts": snap.active_alerts,
            "recent_alerts": snap.alerts[:limit],
            "recent_grinds": snap.recent_grinds[:limit],
            "service_events": snap.service_events[:limit],
            "safe_settings": snap.safe_settings,
        }

    async def handle_get_local_machine_logs(call: ServiceCall) -> ServiceResponse:
        coord = _resolve_coordinator(hass, call.data.get("entry_id"))
        if not coord.local_wss_enabled or not coord.local_wss:
            raise HomeAssistantError("Local On-Grinder HTTPS/WSS is not enabled")
        limit = int(call.data.get("limit", 50))
        try:
            raw_zip = await coord.local_wss.async_download_machine_logs()
            parsed = await hass.async_add_executor_job(
                lambda: parse_machine_logs_zip(raw_zip, limit=limit)
            )
        except (LocalWssError, LocalDatabaseError) as err:
            raise HomeAssistantError(f"Could not download local machine logs: {err}") from err
        return parsed

    async def handle_reboot(call: ServiceCall) -> ServiceResponse:
        coord = _resolve_coordinator(hass, call.data.get("entry_id"))
        if not coord.local_wss_enabled or not coord.local_wss:
            raise HomeAssistantError("Local On-Grinder HTTPS/WSS is not enabled")
        try:
            res = await coord.local_wss.async_reboot()
        except LocalWssError as err:
            raise HomeAssistantError(f"Could not reboot E64 WS: {err}") from err
        return {"result": res}

    async def handle_reset_esp(call: ServiceCall) -> ServiceResponse:
        coord = _resolve_coordinator(hass, call.data.get("entry_id"))
        if not coord.local_wss_enabled or not coord.local_wss:
            raise HomeAssistantError("Local On-Grinder HTTPS/WSS is not enabled")
        try:
            res = await coord.local_wss.async_reset_esp()
        except LocalWssError as err:
            raise HomeAssistantError(f"Could not reset E64 WS ESP co-processor: {err}") from err
        return {"response": res}

    async def handle_upload_splash_screen(call: ServiceCall) -> ServiceResponse:
        coord = _resolve_coordinator(hass, call.data.get("entry_id"))
        if not coord.local_wss_enabled or not coord.local_wss:
            raise HomeAssistantError("Local On-Grinder HTTPS/WSS is not enabled")
        file_path = call.data.get("file_path")
        image_b64 = call.data.get("image_base64")
        if file_path:
            raw_path = str(file_path).strip()

            def _read_allowed_splash(path_str: str) -> bytes:
                if not hass.config.is_allowed_path(path_str):
                    raise PermissionError(
                        f"Path '{path_str}' is not in Home Assistant allowlist_external_dirs"
                    )
                p = Path(path_str)
                st = p.stat()
                if st.st_size <= 0:
                    raise ValueError("Splash screen file is empty")
                if st.st_size > LOCAL_SPLASH_MAX_BYTES:
                    raise ValueError(
                        f"Splash screen file exceeds {LOCAL_SPLASH_MAX_BYTES // (1024 * 1024)} MB limit"
                    )
                return p.read_bytes()

            try:
                image_bytes = await hass.async_add_executor_job(_read_allowed_splash, raw_path)
            except (PermissionError, ValueError, OSError) as err:
                raise HomeAssistantError(f"Could not read splash screen file: {err}") from err
        elif image_b64:
            b64_str = str(image_b64).strip()
            if len(b64_str) > _MAX_SPLASH_B64_CHARS:
                raise HomeAssistantError(
                    f"image_base64 exceeds {LOCAL_SPLASH_MAX_BYTES // (1024 * 1024)} MB limit"
                )
            try:
                image_bytes = base64.b64decode(b64_str, validate=True)
            except ValueError as err:
                raise HomeAssistantError(f"Invalid image_base64 payload: {err}") from err
        else:
            raise HomeAssistantError("Provide either file_path or image_base64")

        try:
            res = await coord.local_wss.async_upload_splash_screen(image_bytes)
        except (LocalWssError, ValueError) as err:
            raise HomeAssistantError(f"Splash screen upload failed: {err}") from err
        return {"result": res}

    async def handle_send_dev_wss_action(call: ServiceCall) -> ServiceResponse:
        coord = _resolve_coordinator(hass, call.data.get("entry_id"))
        if not coord.local_wss_enabled or not coord.local_wss:
            raise HomeAssistantError("Local On-Grinder WSS is not enabled")
        action_type = str(call.data["action_type"])
        extra: dict[str, Any] = dict(call.data.get("data") or {})
        if action_type == "SetAgsaTargetDdValue" and "target_um" in call.data:
            extra["targetDdValue"] = int(round(float(call.data["target_um"]) * 10))
        try:
            res = await coord.local_wss.async_send_dev_grinder_action(action_type, extra)
        except (LocalWssError, ValueError) as err:
            raise HomeAssistantError(f"Developer WSS action '{action_type}' failed: {err}") from err
        return {"action_type": action_type, "response": res}

    hass.services.async_register(
        DOMAIN,
        SERVICE_FORCE_REFRESH,
        handle_force_refresh,
        schema=vol.Schema(
            {
                vol.Optional("entry_id"): str,
                vol.Optional("include_slow", default=True): bool,
            }
        ),
    )
    # Privileged, state-mutating, and raw-diagnostic services require HA admin privileges
    async_register_admin_service(
        hass,
        DOMAIN,
        SERVICE_REPORT_SHOT,
        handle_report_shot,
        schema=vol.Schema(
            {
                vol.Optional("entry_id"): str,
                vol.Required("duration_s"): vol.All(vol.Coerce(float), vol.Range(min=0.0, max=600.0)),
                vol.Required("weight_g"): vol.All(vol.Coerce(float), vol.Range(min=0.0, max=500.0)),
                vol.Optional("aborted", default=False): bool,
                vol.Optional("source", default="service"): str,
            }
        ),
        supports_response=SupportsResponse.OPTIONAL,
    )
    async_register_admin_service(
        hass,
        DOMAIN,
        SERVICE_ABORT_SHOT,
        handle_abort_shot,
        schema=vol.Schema({vol.Optional("entry_id"): str}),
    )
    async_register_admin_service(
        hass,
        DOMAIN,
        SERVICE_ARM_SHOT,
        handle_arm_shot,
        schema=vol.Schema({vol.Optional("entry_id"): str}),
    )
    async_register_admin_service(
        hass,
        DOMAIN,
        SERVICE_SET_GBS_MACHINE_STATE,
        handle_set_gbs_machine_state,
        schema=vol.Schema(
            {
                vol.Optional("entry_id"): str,
                vol.Optional("status"): vol.In(list(_MACHINE_STATUS_MAP)),
                vol.Optional("tank_full"): bool,
                vol.Optional("bg_sens_temp"): vol.All(vol.Coerce(float), vol.Range(min=0.0, max=130.0)),
                vol.Optional("bg_set_temp"): vol.All(vol.Coerce(float), vol.Range(min=60.0, max=110.0)),
                vol.Optional("flowrate_ml_s"): vol.All(vol.Coerce(float), vol.Range(min=0.0, max=50.0)),
            }
        ),
    )
    recipe_fields = {
        vol.Optional("entry_id"): str,
        vol.Optional("name"): str,
        vol.Optional("bean"): str,
        vol.Optional("model"): str,
        vol.Optional("mode"): str,
        vol.Optional("recipe_type"): str,
        vol.Optional("icon"): str,
        vol.Optional("status"): str,
        vol.Optional("grind_weight_g"): vol.All(vol.Coerce(float), vol.Range(min=1.0, max=100.0)),
        vol.Optional("grind_time_s"): vol.All(vol.Coerce(float), vol.Range(min=0.5, max=60.0)),
        vol.Optional("coarseness_um"): vol.All(vol.Coerce(int), vol.Range(min=50, max=2000)),
        vol.Optional("brew_weight_g"): vol.All(vol.Coerce(float), vol.Range(min=5.0, max=500.0)),
        vol.Optional("brew_time_s"): vol.All(vol.Coerce(float), vol.Range(min=5.0, max=120.0)),
        vol.Optional("brew_temperature_c"): vol.All(vol.Coerce(float), vol.Range(min=70.0, max=100.0)),
        vol.Optional("brew_ratio"): vol.All(vol.Coerce(float), vol.Range(min=0.5, max=10.0)),
    }
    async_register_admin_service(
        hass,
        DOMAIN,
        SERVICE_CREATE_CLOUD_RECIPE,
        handle_create_cloud_recipe,
        schema=vol.Schema({**recipe_fields, vol.Required("name"): str}),
        supports_response=SupportsResponse.OPTIONAL,
    )
    async_register_admin_service(
        hass,
        DOMAIN,
        SERVICE_UPDATE_CLOUD_RECIPE,
        handle_update_cloud_recipe,
        schema=vol.Schema({**recipe_fields, vol.Required("cloud_recipe_id"): vol.Coerce(int)}),
        supports_response=SupportsResponse.OPTIONAL,
    )
    async_register_admin_service(
        hass,
        DOMAIN,
        SERVICE_ASSIGN_RECIPE_SLOT,
        handle_assign_recipe_slot,
        schema=vol.Schema(
            {
                vol.Optional("entry_id"): str,
                vol.Required("slot"): vol.All(vol.Coerce(int), vol.Range(min=1, max=12)),
                vol.Required("cloud_recipe_id"): vol.Coerce(int),
            }
        ),
        supports_response=SupportsResponse.OPTIONAL,
    )
    async_register_admin_service(
        hass,
        DOMAIN,
        SERVICE_UPDATE_RECIPE_THRESHOLDS,
        handle_update_recipe_thresholds,
        schema=vol.Schema(
            {
                vol.Optional("entry_id"): str,
                vol.Optional("brew_time"): [vol.Coerce(int)],
                vol.Optional("grind_time"): [vol.Coerce(int)],
                vol.Optional("grind_weight"): [vol.Coerce(int)],
            }
        ),
        supports_response=SupportsResponse.OPTIONAL,
    )
    async_register_admin_service(
        hass,
        DOMAIN,
        SERVICE_MARK_NOTIFICATIONS_READ,
        handle_mark_notifications_read,
        schema=vol.Schema(
            {
                vol.Optional("entry_id"): str,
                vol.Optional("notification_ids"): [vol.Coerce(int)],
            }
        ),
    )
    async_register_admin_service(
        hass,
        DOMAIN,
        SERVICE_QUERY_LOCAL_WSS,
        handle_query_local_wss,
        schema=vol.Schema(
            {
                vol.Optional("entry_id"): str,
                vol.Required("command", default="RequestDriverState"): vol.In(
                    [*LOCAL_READ_ONLY_COMMANDS, *LOCAL_DEV_READ_COMMANDS]
                ),
            }
        ),
        supports_response=SupportsResponse.OPTIONAL,
    )
    async_register_admin_service(
        hass,
        DOMAIN,
        SERVICE_GET_LOCAL_DATABASE_SUMMARY,
        handle_get_local_database_summary,
        schema=vol.Schema(
            {
                vol.Optional("entry_id"): str,
                vol.Optional("refresh", default=True): bool,
                vol.Optional("limit", default=20): vol.All(
                    vol.Coerce(int), vol.Range(min=1, max=100)
                ),
            }
        ),
        supports_response=SupportsResponse.OPTIONAL,
    )
    async_register_admin_service(
        hass,
        DOMAIN,
        SERVICE_GET_LOCAL_MACHINE_LOGS,
        handle_get_local_machine_logs,
        schema=vol.Schema(
            {
                vol.Optional("entry_id"): str,
                vol.Optional("limit", default=50): vol.All(
                    vol.Coerce(int), vol.Range(min=1, max=500)
                ),
            }
        ),
        supports_response=SupportsResponse.OPTIONAL,
    )
    async_register_admin_service(
        hass,
        DOMAIN,
        SERVICE_REBOOT,
        handle_reboot,
        schema=vol.Schema({vol.Optional("entry_id"): str}),
        supports_response=SupportsResponse.OPTIONAL,
    )
    async_register_admin_service(
        hass,
        DOMAIN,
        SERVICE_RESET_ESP,
        handle_reset_esp,
        schema=vol.Schema({vol.Optional("entry_id"): str}),
        supports_response=SupportsResponse.OPTIONAL,
    )
    async_register_admin_service(
        hass,
        DOMAIN,
        SERVICE_UPLOAD_SPLASH_SCREEN,
        handle_upload_splash_screen,
        schema=vol.Schema(
            {
                vol.Optional("entry_id"): str,
                vol.Optional("file_path"): str,
                vol.Optional("image_base64"): str,
                vol.Optional("filename", default="splash.png"): str,
            }
        ),
        supports_response=SupportsResponse.OPTIONAL,
    )
    async_register_admin_service(
        hass,
        DOMAIN,
        SERVICE_SEND_DEV_WSS_ACTION,
        handle_send_dev_wss_action,
        schema=vol.Schema(
            {
                vol.Optional("entry_id"): str,
                vol.Required("action_type"): vol.In(list(LOCAL_DEV_GRINDER_ACTIONS)),
                vol.Optional("target_um"): vol.All(
                    vol.Coerce(float), vol.Range(min=DEV_BURR_MIN_UM, max=DEV_BURR_MAX_UM)
                ),
                vol.Optional("data"): dict,
            }
        ),
        supports_response=SupportsResponse.OPTIONAL,
    )


def async_unregister_services(hass: HomeAssistant) -> None:
    """Remove all Mahlkönig E64 WS domain services when the last entry unloads."""
    for service_name in ALL_SERVICES:
        if hass.services.has_service(DOMAIN, service_name):
            hass.services.async_remove(DOMAIN, service_name)
