"""Home Assistant services for Mahlkönig E64 WS (Sync Cloud, Local GbS & Local WSS)."""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.core import HomeAssistant, ServiceCall, ServiceResponse, SupportsResponse
from homeassistant.exceptions import HomeAssistantError
import voluptuous as vol

from .const import DOMAIN, LOCAL_READ_ONLY_COMMANDS
from .coordinator import MahlkoenigE64WsCoordinator
from .gbs_server import MachineStatus
from .local_wss import LocalWssError
from .sync_api import MahlkoenigApiError

_LOGGER = logging.getLogger(__name__)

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
        return {"command": command, "response": result}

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
    hass.services.async_register(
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
    hass.services.async_register(
        DOMAIN,
        SERVICE_ABORT_SHOT,
        handle_abort_shot,
        schema=vol.Schema({vol.Optional("entry_id"): str}),
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_ARM_SHOT,
        handle_arm_shot,
        schema=vol.Schema({vol.Optional("entry_id"): str}),
    )
    hass.services.async_register(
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
    hass.services.async_register(
        DOMAIN,
        SERVICE_CREATE_CLOUD_RECIPE,
        handle_create_cloud_recipe,
        schema=vol.Schema({**recipe_fields, vol.Required("name"): str}),
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_UPDATE_CLOUD_RECIPE,
        handle_update_cloud_recipe,
        schema=vol.Schema({**recipe_fields, vol.Required("cloud_recipe_id"): vol.Coerce(int)}),
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(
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
    hass.services.async_register(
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
    hass.services.async_register(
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
    hass.services.async_register(
        DOMAIN,
        SERVICE_QUERY_LOCAL_WSS,
        handle_query_local_wss,
        schema=vol.Schema(
            {
                vol.Optional("entry_id"): str,
                vol.Required("command", default="RequestDriverState"): vol.In(
                    list(LOCAL_READ_ONLY_COMMANDS)
                ),
            }
        ),
        supports_response=SupportsResponse.OPTIONAL,
    )


def async_unregister_services(hass: HomeAssistant) -> None:
    """Remove all Mahlkönig E64 WS domain services when the last entry unloads."""
    for service_name in ALL_SERVICES:
        if hass.services.has_service(DOMAIN, service_name):
            hass.services.async_remove(DOMAIN, service_name)
