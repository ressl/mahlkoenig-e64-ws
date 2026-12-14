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


def _best_motor_temp(coord: MahlkoenigE64WsCoordinator) -> float | None:
    d = coord.data
    if d is None:
        return None
    raw = d.local_wss.driver_state
    dd = raw.get("data") if isinstance(raw, dict) and isinstance(raw.get("data"), dict) else {}
    ntc1 = dd.get("ntc1TempDegC")
    if (
        d.local_wss.connected
        and isinstance(ntc1, (int, float))
        and not isinstance(ntc1, bool)
        and -20.0 < float(ntc1) < 150.0
    ):
        return round(float(ntc1), 1)
    ct = d.device_status.get("motorTemperature")
    if isinstance(ct, (int, float)) and not isinstance(ct, bool):
        return float(ct)
    return None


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
    """Return unified overview across Sync Cloud, Local GbS, and Local HTTPS/WSS."""
    coord = _get_coordinator(hass, msg.get("entry_id"))
    if coord is None or coord.data is None:
        connection.send_error(msg["id"], "not_found", "No Mahlkönig E64 WS instance found")
        return

    d = coord.data
    # MARO can pause or reconnect between two grinder updates.
    maro_sync_status = coord.get_maro_sync_status()
    g = d.latest_grind
    raw_ws = d.local_wss.driver_state
    dd = (
        raw_ws.get("data")
        if isinstance(raw_ws, dict) and isinstance(raw_ws.get("data"), dict)
        else {}
    )
    ldb = d.local_db

    total_grinds = ldb.total_grinds if ldb is not None else d.quick_stats.get("totalGrinds")
    total_coffee_kg = (
        round(ldb.total_coffee_ground_g / 1000.0, 3) if ldb is not None else None
    )
    total_grind_hours = (
        round(ldb.total_grind_time_s / 3600.0, 2) if ldb is not None else None
    )
    scale_raw = dd.get("grindCurrentWeightGr")
    pf_raw = dd.get("grindStartWeightGr")
    ov_raw = dd.get("overshootWeightGr")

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
                "gbs_requires_host": coord.gbs_requires_host,
                "gbs_server_running": d.gbs_server_running,
                "gbs_server_error": d.gbs_server_error,
                "gbs_port": d.gbs_port,
                "gbs_connected": bool(d.gbs.get("connected", False)),
                "local_wss_enabled": d.local_wss_enabled,
                "local_wss_connected": d.local_wss.connected,
                "local_wss_stream_active": d.local_wss.stream_active,
                "local_wss_live_um": d.local_wss.live_dd_um,
                "local_db_synced": ldb is not None,
            },
            "local_wss": {
                "grind_state": dd.get("grindState") if d.local_wss.connected else None,
                "live_scale_weight_g": (
                    round(float(scale_raw), 1)
                    if d.local_wss.connected
                    and isinstance(scale_raw, (int, float))
                    and not isinstance(scale_raw, bool)
                    else None
                ),
                "portafilter_weight_g": (
                    round(float(pf_raw), 1)
                    if d.local_wss.connected
                    and isinstance(pf_raw, (int, float))
                    and not isinstance(pf_raw, bool)
                    and float(pf_raw) > 0
                    else None
                ),
                "overshoot_weight_g": (
                    round(float(ov_raw), 3)
                    if d.local_wss.connected
                    and isinstance(ov_raw, (int, float))
                    and not isinstance(ov_raw, bool)
                    else (ldb.overshoot_weight_g if ldb is not None else None)
                ),
                "agsa_status": dd.get("agsaStatus") if d.local_wss.connected else None,
                "local_gbs_state": dd.get("gbsState") if d.local_wss.connected else None,
                "grind_failure": dd.get("grindFailure") if d.local_wss.connected else None,
                "gbs_predicted_um": ldb.gbs_predicted_um if ldb is not None else None,
                "wifi_rssi_dbm": d.local_wss.wifi_rssi_dbm,
                "rootfs_type": d.rootfs_type,
                "hardware_faults": d.hardware_faults,
            },
            "latest_grind": {
                "source": g.source if g else None,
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
                "brew_weight_target_g": g.brew_weight_target_g if g else None,
                "yield_g": g.yield_g if g else None,
                "shot_time_s": g.shot_time_s if g else None,
                "brew_ratio": g.brew_ratio if g else None,
                "shot_quality": g.shot_quality_overall if g else None,
                "recipe_mode": g.recipe_mode if g else None,
                "recipe_index": g.recipe_index if g else None,
            },
            "health": {
                "disc_health": (
                    d.device_status.get("discHealth")
                    if isinstance(d.device_status.get("discHealth"), (int, float))
                    and float(d.device_status["discHealth"]) > 0
                    else (
                        ldb.disc_health_pct
                        if ldb is not None and ldb.disc_health_pct is not None
                        else d.device_status.get("discHealth")
                    )
                ),
                "disc_health_source": (
                    "sync_cloud"
                    if isinstance(d.device_status.get("discHealth"), (int, float))
                    and float(d.device_status["discHealth"]) > 0
                    else ("local_db_estimate" if ldb is not None else "sync_cloud")
                ),
                "disc_usage_hours": (
                    round(d.device_status["discUsageTime"] / 3600.0, 2)
                    if isinstance(d.device_status.get("discHealth"), (int, float))
                    and float(d.device_status["discHealth"]) > 0
                    and isinstance(d.device_status.get("discUsageTime"), (int, float))
                    and float(d.device_status["discUsageTime"]) > 0
                    else (
                        round(ldb.disc_usage_s / 3600.0, 2)
                        if ldb is not None and ldb.disc_usage_s > 0
                        else (
                            round(d.device_status["discUsageTime"] / 3600.0, 2)
                            if isinstance(d.device_status.get("discUsageTime"), (int, float))
                            else None
                        )
                    )
                ),
                "motor_temperature": _best_motor_temp(coord),
                "standby_active": d.device_status.get("standbyActive"),
                "active_errors": d.active_error_count,
                "last_error": d.last_error_text,
                "hardware_faults": d.hardware_faults,
                "last_gbw_calibration_date": (
                    ldb.last_gbw_calibration_date
                    if ldb and ldb.last_gbw_calibration_date
                    else d.device_settings.get("Gbw.LastGbwCalibrationDate")
                ),
                "burr_warning_threshold": coord.burr_health_threshold,
            },
            "stats": {
                "grinds_today": d.grinds_today,
                "coffee_ground_today_g": d.coffee_ground_today_g,
                "total_grinds": total_grinds,
                "successful_grinds": ldb.successful_grinds if ldb is not None else None,
                "total_coffee_ground_kg": total_coffee_kg,
                "total_grind_hours": total_grind_hours,
                "total_shots": d.quick_stats.get("totalShots"),
                "shots_on_target": d.quick_stats.get("shotsOnTarget"),
            },
            "gbs": {**d.gbs, "maro_sync_status": maro_sync_status},
            "maro_auto_sync": coord.gbs_enabled and coord.maro_auto_sync,
            "maro_sync_status": maro_sync_status,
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
    """Return recent normalized grinds (Local SQLite DB + Sync Cloud) for charts and tables."""
    coord = _get_coordinator(hass, msg.get("entry_id"))
    if coord is None or coord.data is None:
        connection.send_error(msg["id"], "not_found", "No Mahlkönig E64 WS instance found")
        return

    limit = int(msg["limit"])
    d = coord.data

    brew_by_uuid: dict[str, dict[str, Any]] = {}
    cloud_ts_by_uuid: dict[str, str] = {}
    for gitem in d.recent_grinds:
        uid = str(gitem.get("eventUuid") or "")
        ts = gitem.get("cloudDate") or gitem.get("deviceDate")
        if uid and isinstance(ts, str) and ts.strip():
            cloud_ts_by_uuid[uid] = ts
    for sh in d.shot_history:
        g = sh.get("grind") if isinstance(sh.get("grind"), dict) else None
        b = sh.get("brew") if isinstance(sh.get("brew"), dict) else None
        if g and g.get("eventUuid"):
            uid = str(g["eventUuid"])
            if b:
                brew_by_uuid[uid] = b
            ts = g.get("cloudDate") or g.get("deviceDate")
            if isinstance(ts, str) and ts.strip() and uid not in cloud_ts_by_uuid:
                cloud_ts_by_uuid[uid] = ts

    records: list[dict[str, Any]] = []
    source = "sync_cloud"

    if d.local_db is not None and d.local_db.recent_grinds:
        source = "local_db+cloud" if d.cloud_connected else "local_db"
        for rec in d.local_db.recent_grinds[:limit]:
            uid = str(rec.get("event_uuid") or "")
            brew = brew_by_uuid.get(uid)
            brew_payload = (brew or {}).get("payload") if isinstance(brew, dict) else {}
            if not isinstance(brew_payload, dict):
                brew_payload = {}
            sq = (brew or {}).get("shotQuality") if isinstance(brew, dict) else {}
            if not isinstance(sq, dict):
                sq = {}
            yield_g = rec.get("yield_g")
            if yield_g is None:
                yield_g = mg_to_g(brew_payload.get("mass"), 1)
            shot_time_s = rec.get("shot_time_s")
            if shot_time_s is None:
                shot_time_s = ms_to_s(brew_payload.get("duration"), 1)
            dose_g = rec.get("dose_g")
            brew_ratio = rec.get("brew_ratio")
            if (
                brew_ratio is None
                and isinstance(yield_g, (int, float))
                and isinstance(dose_g, (int, float))
                and dose_g > 0
            ):
                brew_ratio = round(float(yield_g) / float(dose_g), 2)

            records.append(
                {
                    "grind_id": rec.get("grind_id"),
                    "event_uuid": uid or None,
                    "timestamp": rec.get("timestamp") or cloud_ts_by_uuid.get(uid),
                    "dose_g": dose_g,
                    "dose_target_g": rec.get("dose_target_g"),
                    "dose_deviation_g": rec.get("dose_deviation_g"),
                    "grind_setting_um": rec.get("grind_setting_um"),
                    "grind_setting_target_um": rec.get("grind_setting_target_um"),
                    "grind_time_s": rec.get("grind_time_s"),
                    "recipe_index": rec.get("recipe_index"),
                    "recipe_mode": rec.get("recipe_mode"),
                    "trigger_mode": rec.get("trigger_mode"),
                    "yield_g": yield_g,
                    "shot_time_s": shot_time_s,
                    "brew_ratio": brew_ratio,
                    "shot_quality": sq.get("overall"),
                    "successful": rec.get("successful"),
                }
            )
    else:
        source_grinds = d.recent_grinds or [
            sh["grind"] for sh in d.shot_history if isinstance(sh.get("grind"), dict)
        ]
        for raw_grind in source_grinds[:limit]:
            uid = str(raw_grind.get("eventUuid") or "")
            summary = summarize_grind_record(raw_grind, brew_by_uuid.get(uid))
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
                    "trigger_mode": summary.trigger_mode,
                    "yield_g": summary.yield_g,
                    "shot_time_s": summary.shot_time_s,
                    "brew_ratio": summary.brew_ratio,
                    "shot_quality": summary.shot_quality_overall,
                    "successful": summary.successful,
                }
            )

    connection.send_result(msg["id"], {"source": source, "items": records})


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
    """Return Cloud Recipes, Local On-Grinder Recipes, Portafilters, and slot assignments."""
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
    ldb = d.local_db
    connection.send_result(
        msg["id"],
        {
            "recipes": recipes,
            "slots": slots,
            "threshold": d.recipe_threshold,
            "local_recipes": ldb.recipes if ldb is not None else [],
            "selected_local_slot": ldb.selected_recipe_index if ldb is not None else None,
            "portafilters": ldb.portafilters if ldb is not None else [],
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
