"""WebSocket API commands powering the Mahlkönig E64 WS Lovelace custom cards."""

from __future__ import annotations

from typing import Any

from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback
import voluptuous as vol

from .analytics import mg_to_g, ms_to_s, summarize_grind_record
from .const import DOMAIN
from .coordinator import MahlkoenigE64WsCoordinator


def _get_coordinator(
    hass: HomeAssistant, entry_id: str | None
) -> MahlkoenigE64WsCoordinator | None:
    coordinators: dict[str, MahlkoenigE64WsCoordinator] = hass.data.get(DOMAIN, {}).get(
        "coordinators", {}
    )
    if not coordinators:
        return None
    if entry_id:
        return coordinators.get(entry_id)
    return next(iter(coordinators.values()))


def async_register_websocket_commands(hass: HomeAssistant) -> None:
    """Register domain WebSocket API commands once."""
    domain_data = hass.data.setdefault(DOMAIN, {})
    if domain_data.get("ws_registered"):
        return
    websocket_api.async_register_command(hass, ws_get_overview)
    websocket_api.async_register_command(hass, ws_get_grind_history)
    websocket_api.async_register_command(hass, ws_get_recipes)
    websocket_api.async_register_command(hass, ws_gbs_report_shot)
    domain_data["ws_registered"] = True


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/get_overview",
        vol.Optional("entry_id"): str,
    }
)
@callback
def ws_get_overview(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Return unified overview across Sync Cloud, Local GbS, and Local WSS."""
    coord = _get_coordinator(hass, msg.get("entry_id"))
    if coord is None or coord.data is None:
        connection.send_error(msg["id"], "not_found", "No Mahlkönig E64 WS instance found")
        return

    d = coord.data
    g = d.latest_grind
    connection.send_result(
        msg["id"],
        {
            "entry_id": coord.config_entry.entry_id,
            "device_name": d.device_name,
            "model": d.model,
            "paths": {
                "cloud_enabled": d.cloud_enabled,
                "cloud_connected": d.cloud_connected,
                "gbs_enabled": d.gbs_enabled,
                "gbs_server_running": d.gbs_server_running,
                "gbs_server_error": d.gbs_server_error,
                "gbs_port": d.gbs_port,
                "gbs_connected": bool(d.gbs.get("connected", False)),
                "local_wss_enabled": d.local_wss_enabled,
                "local_wss_connected": d.local_wss.connected,
                "local_wss_live_um": d.local_wss.live_dd_um,
            },
            "latest_grind": {
                "timestamp": g.timestamp.isoformat() if g and g.timestamp else None,
                "dose_g": g.dose_g if g else None,
                "dose_target_g": g.dose_target_g if g else None,
                "dose_deviation_g": g.dose_deviation_g if g else None,
                "grind_setting_um": (
                    d.local_wss.live_dd_um
                    if d.local_wss.connected and d.local_wss.live_dd_um is not None
                    else (g.grind_setting_um if g else None)
                ),
                "grind_setting_target_um": g.grind_setting_target_um if g else None,
                "grind_time_s": g.grind_time_s if g else None,
                "yield_g": g.yield_g if g else None,
                "shot_time_s": g.shot_time_s if g else None,
                "brew_ratio": g.brew_ratio if g else None,
                "shot_quality": g.shot_quality_overall if g else None,
                "recipe_mode": g.recipe_mode if g else None,
                "recipe_index": g.recipe_index if g else None,
            },
            "health": {
                "disc_health": d.device_status.get("discHealth"),
                "disc_usage_hours": (
                    round(d.device_status["discUsageTime"] / 3600.0, 1)
                    if isinstance(d.device_status.get("discUsageTime"), (int, float))
                    else None
                ),
                "motor_temperature": d.device_status.get("motorTemperature"),
                "standby_active": d.device_status.get("standbyActive"),
                "active_errors": d.active_error_count,
                "last_error": d.last_error_text,
                "burr_warning_threshold": coord.burr_health_threshold,
            },
            "stats": {
                "grinds_today": d.grinds_today,
                "coffee_ground_today_g": d.coffee_ground_today_g,
                "total_grinds": d.quick_stats.get("totalGrinds"),
                "total_shots": d.quick_stats.get("totalShots"),
                "shots_on_target": d.quick_stats.get("shotsOnTarget"),
            },
            "gbs": d.gbs,
            "maro_auto_sync": coord.maro_auto_sync,
            "last_maro_shot": d.last_maro_shot,
        },
    )


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/get_grind_history",
        vol.Optional("entry_id"): str,
        vol.Optional("limit", default=20): vol.All(vol.Coerce(int), vol.Range(min=1, max=50)),
    }
)
@callback
def ws_get_grind_history(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Return recent normalized grinds + paired Sync Scale brews for charts and tables."""
    coord = _get_coordinator(hass, msg.get("entry_id"))
    if coord is None or coord.data is None:
        connection.send_error(msg["id"], "not_found", "No Mahlkönig E64 WS instance found")
        return

    limit = int(msg["limit"])
    d = coord.data

    brew_by_uuid: dict[str, dict[str, Any]] = {}
    for sh in d.shot_history:
        g = sh.get("grind") if isinstance(sh.get("grind"), dict) else None
        b = sh.get("brew") if isinstance(sh.get("brew"), dict) else None
        if g and b and g.get("eventUuid"):
            brew_by_uuid[str(g["eventUuid"])] = b

    records: list[dict[str, Any]] = []
    source_grinds = d.recent_grinds or [
        sh["grind"] for sh in d.shot_history if isinstance(sh.get("grind"), dict)
    ]
    for raw_grind in source_grinds[:limit]:
        uuid = str(raw_grind.get("eventUuid") or "")
        summary = summarize_grind_record(raw_grind, brew_by_uuid.get(uuid))
        if summary is None:
            continue
        records.append(
            {
                "event_uuid": summary.event_uuid,
                "timestamp": summary.timestamp.isoformat() if summary.timestamp else None,
                "dose_g": summary.dose_g,
                "dose_target_g": summary.dose_target_g,
                "dose_deviation_g": summary.dose_deviation_g,
                "grind_setting_um": summary.grind_setting_um,
                "grind_setting_target_um": summary.grind_setting_target_um,
                "grind_time_s": summary.grind_time_s,
                "recipe_index": summary.recipe_index,
                "recipe_mode": summary.recipe_mode,
                "yield_g": summary.yield_g,
                "shot_time_s": summary.shot_time_s,
                "brew_ratio": summary.brew_ratio,
                "shot_quality": summary.shot_quality_overall,
                "successful": summary.successful,
            }
        )

    connection.send_result(msg["id"], {"items": records})


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/get_recipes",
        vol.Optional("entry_id"): str,
    }
)
@callback
def ws_get_recipes(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Return Cloud Recipes and current E64 WS slot assignments."""
    coord = _get_coordinator(hass, msg.get("entry_id"))
    if coord is None or coord.data is None:
        connection.send_error(msg["id"], "not_found", "No Mahlkönig E64 WS instance found")
        return

    d = coord.data
    recipes = [
        {
            "cloud_recipe_id": r.get("cloudRecipeId"),
            "name": r.get("name"),
            "bean": r.get("bean"),
            "mode": r.get("mode"),
            "type": r.get("type"),
            "grind_weight_g": mg_to_g(r.get("grindWeight"), 1),
            "grind_time_s": ms_to_s(r.get("grindTime"), 1),
            "coarseness_um": r.get("coarseness"),
            "brew_weight_g": mg_to_g(r.get("brewWeight"), 1),
            "brew_time_s": ms_to_s(r.get("brewTime"), 1),
            "brew_temperature_c": r.get("brewTemperature"),
            "brew_ratio": r.get("brewRatio"),
            "status": r.get("status"),
        }
        for r in d.cloud_recipes
    ]
    slots = [
        {
            "slot": s.get("slot"),
            "cloud_recipe_id": (
                s.get("recipe", {}).get("cloudRecipeId")
                if isinstance(s.get("recipe"), dict)
                else None
            ),
            "recipe_name": (
                s.get("recipe", {}).get("name") if isinstance(s.get("recipe"), dict) else None
            ),
        }
        for s in d.recipe_slots
    ]
    connection.send_result(
        msg["id"],
        {
            "recipes": recipes,
            "slots": slots,
            "threshold": d.recipe_threshold,
        },
    )


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/gbs_report_shot",
        vol.Optional("entry_id"): str,
        vol.Required("duration_s"): vol.All(vol.Coerce(float), vol.Range(min=0.0, max=600.0)),
        vol.Required("weight_g"): vol.All(vol.Coerce(float), vol.Range(min=0.0, max=500.0)),
        vol.Optional("aborted", default=False): bool,
    }
)
@callback
def ws_gbs_report_shot(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Report a shot directly from the Lovelace GbS control card."""
    coord = _get_coordinator(hass, msg.get("entry_id"))
    if coord is None or not coord.gbs_enabled:
        connection.send_error(msg["id"], "unavailable", "Local Grind-by-Sync is not enabled")
        return

    record = coord.report_gbs_shot(
        duration_s=float(msg["duration_s"]),
        weight_g=float(msg["weight_g"]),
        aborted=bool(msg["aborted"]),
        source="dashboard",
    )
    connection.send_result(
        msg["id"],
        {
            "duration_s": round(record.duration_ms / 1000.0, 1),
            "weight_g": record.weight_g,
            "in_grinder_range": record.in_grinder_range,
            "aborted": record.aborted,
        },
    )
