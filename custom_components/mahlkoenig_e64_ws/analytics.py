"""Analytics and normalization helpers for Mahlkönig E64 WS telemetry."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from homeassistant.util import dt as dt_util


def nested_get(data: dict[str, Any] | None, path: str, default: Any = None) -> Any:
    """Safely traverse a dotted key path inside nested dictionaries."""
    cur: Any = data
    for part in path.split("."):
        if not isinstance(cur, dict):
            return default
        cur = cur.get(part)
        if cur is None:
            return default
    return cur


def mg_to_g(val: Any, digits: int = 1) -> float | None:
    """Convert milligrams to grams."""
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return None
    return round(float(val) / 1000.0, digits)


def ms_to_s(val: Any, digits: int = 1) -> float | None:
    """Convert milliseconds to seconds."""
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return None
    return round(float(val) / 1000.0, digits)


def parse_timestamp(val: Any) -> datetime | None:
    """Parse an ISO-8601 timestamp string into a timezone-aware datetime."""
    if not isinstance(val, str) or not val.strip():
        return None
    parsed = dt_util.parse_datetime(val.strip())
    if parsed is not None and parsed.tzinfo is None:
        return parsed.replace(tzinfo=dt_util.UTC)
    return parsed


@dataclass(slots=True)
class GrindSummary:
    """Normalized representation of a single grind (with optional paired brew)."""

    event_uuid: str | None = None
    timestamp: datetime | None = None
    dose_g: float | None = None
    dose_target_g: float | None = None
    dose_deviation_g: float | None = None
    grind_setting_um: float | None = None
    grind_setting_target_um: int | None = None
    grind_setting_deviation_um: float | None = None
    grind_time_s: float | None = None
    grind_time_noload_s: float | None = None
    grind_time_target_s: float | None = None
    brew_time_target_s: float | None = None
    brew_weight_target_g: float | None = None
    recipe_index: int | None = None
    recipe_mode: str | None = None
    recipe_type: str | None = None
    filter_type: str | None = None
    trigger_mode: str | None = None
    successful: bool | None = None
    m2m_linked: bool | None = None
    cloud_recipe_id: int | None = None
    source: str | None = None
    # Paired brew / Sync Scale metrics (when available)
    yield_g: float | None = None
    shot_time_s: float | None = None
    brew_ratio: float | None = None
    shot_quality_overall: str | None = None
    shot_quality_brew_time: str | None = None
    shot_quality_grind_weight: str | None = None
    shot_quality_grind_time: str | None = None


def summarize_grind_record(
    grind_event: dict[str, Any] | None,
    brew_event: dict[str, Any] | None = None,
) -> GrindSummary | None:
    """Normalize a raw Sync Cloud GrindEvent (and optional BrewEvent) into a GrindSummary."""
    if not isinstance(grind_event, dict) and not isinstance(brew_event, dict):
        return None

    payload = (grind_event or {}).get("payload")
    if not isinstance(payload, dict):
        payload = {}

    brew_payload = (brew_event or {}).get("payload")
    if not isinstance(brew_payload, dict):
        brew_payload = {}

    shot_quality = (brew_event or {}).get("shotQuality")
    if not isinstance(shot_quality, dict):
        shot_quality = {}

    dose_g = mg_to_g(payload.get("weightActual"), 2)
    dose_target_g = mg_to_g(payload.get("weightRecipe"), 2)
    dose_dev = (
        round(dose_g - dose_target_g, 2)
        if dose_g is not None and dose_target_g is not None
        else None
    )

    raw_ddd = payload.get("dddActual")
    raw_ddd_target = payload.get("dddRecipe")
    ddd = int(raw_ddd) if isinstance(raw_ddd, (int, float)) and not isinstance(raw_ddd, bool) else None
    ddd_target = (
        int(raw_ddd_target)
        if isinstance(raw_ddd_target, (int, float)) and not isinstance(raw_ddd_target, bool)
        else None
    )
    ddd_dev = (ddd - ddd_target) if ddd is not None and ddd_target is not None else None

    yield_g = mg_to_g(brew_payload.get("mass"), 1)
    shot_time_s = ms_to_s(brew_payload.get("duration"), 1)

    brew_ratio: float | None = None
    raw_dose_mg = payload.get("weightActual")
    raw_mass_mg = brew_payload.get("mass")
    if (
        isinstance(raw_dose_mg, (int, float))
        and isinstance(raw_mass_mg, (int, float))
        and raw_dose_mg > 0
    ):
        brew_ratio = round(float(raw_mass_mg) / float(raw_dose_mg), 2)

    raw_ts = (
        (grind_event or {}).get("cloudDate")
        or (grind_event or {}).get("deviceDate")
        or (brew_event or {}).get("cloudDate")
    )

    raw_recipe_idx = payload.get("recipeIndex")
    recipe_idx = int(raw_recipe_idx) if isinstance(raw_recipe_idx, (int, float)) else None
    raw_cloud_recipe_id = payload.get("cloudRecipeId")
    cloud_recipe_id = (
        int(raw_cloud_recipe_id) if isinstance(raw_cloud_recipe_id, (int, float)) else None
    )

    return GrindSummary(
        event_uuid=(grind_event or {}).get("eventUuid"),
        timestamp=parse_timestamp(raw_ts),
        dose_g=round(dose_g, 1) if dose_g is not None else None,
        dose_target_g=round(dose_target_g, 1) if dose_target_g is not None else None,
        dose_deviation_g=dose_dev,
        grind_setting_um=ddd,
        grind_setting_target_um=ddd_target,
        grind_setting_deviation_um=ddd_dev,
        grind_time_s=ms_to_s(payload.get("durationActual"), 1),
        grind_time_noload_s=ms_to_s(payload.get("durationNoLoad"), 1),
        grind_time_target_s=ms_to_s(payload.get("durationRecipe"), 1),
        brew_time_target_s=ms_to_s(payload.get("brewTimeRecipe"), 1),
        brew_weight_target_g=mg_to_g(payload.get("brewWeightRecipe"), 1),
        recipe_index=recipe_idx,
        recipe_mode=payload.get("recipeMode"),
        recipe_type=payload.get("recipeType"),
        filter_type=payload.get("filterType"),
        trigger_mode=payload.get("triggerMode"),
        successful=payload.get("successful") if isinstance(payload.get("successful"), bool) else None,
        m2m_linked=(
            payload.get("recipeM2mLinked")
            if isinstance(payload.get("recipeM2mLinked"), bool)
            else None
        ),
        cloud_recipe_id=cloud_recipe_id,
        source="sync_cloud",
        yield_g=yield_g,
        shot_time_s=shot_time_s,
        brew_ratio=brew_ratio,
        shot_quality_overall=shot_quality.get("overall"),
        shot_quality_brew_time=shot_quality.get("brewTime"),
        shot_quality_grind_weight=shot_quality.get("grindWeight"),
        shot_quality_grind_time=shot_quality.get("grindTime"),
    )


def summarize_local_grind_record(
    local_grind: dict[str, Any] | None,
    *,
    fallback_timestamp: datetime | None = None,
    cloud_brew: dict[str, Any] | None = None,
) -> GrindSummary | None:
    """Normalize a local SQLite `grind_log` record into a GrindSummary."""
    if not isinstance(local_grind, dict):
        return None

    brew_payload = (cloud_brew or {}).get("payload")
    if not isinstance(brew_payload, dict):
        brew_payload = {}
    shot_quality = (cloud_brew or {}).get("shotQuality")
    if not isinstance(shot_quality, dict):
        shot_quality = {}

    ts = parse_timestamp(local_grind.get("timestamp")) or fallback_timestamp
    dose_g = local_grind.get("dose_g")
    yield_g = local_grind.get("yield_g")
    if yield_g is None:
        yield_g = mg_to_g(brew_payload.get("mass"), 1)
    shot_time_s = local_grind.get("shot_time_s")
    if shot_time_s is None:
        shot_time_s = ms_to_s(brew_payload.get("duration"), 1)
    brew_ratio = local_grind.get("brew_ratio")
    if (
        brew_ratio is None
        and isinstance(yield_g, (int, float))
        and isinstance(dose_g, (int, float))
        and dose_g > 0
    ):
        brew_ratio = round(float(yield_g) / float(dose_g), 2)

    return GrindSummary(
        event_uuid=local_grind.get("event_uuid"),
        timestamp=ts,
        dose_g=dose_g,
        dose_target_g=local_grind.get("dose_target_g"),
        dose_deviation_g=local_grind.get("dose_deviation_g"),
        grind_setting_um=local_grind.get("grind_setting_um"),
        grind_setting_target_um=local_grind.get("grind_setting_target_um"),
        grind_setting_deviation_um=local_grind.get("grind_setting_deviation_um"),
        grind_time_s=local_grind.get("grind_time_s"),
        grind_time_noload_s=local_grind.get("grind_time_noload_s"),
        grind_time_target_s=local_grind.get("grind_time_target_s"),
        brew_time_target_s=local_grind.get("brew_time_target_s"),
        brew_weight_target_g=local_grind.get("brew_weight_target_g"),
        recipe_index=local_grind.get("recipe_index"),
        recipe_mode=local_grind.get("recipe_mode"),
        recipe_type=local_grind.get("recipe_type"),
        trigger_mode=local_grind.get("trigger_mode"),
        successful=local_grind.get("successful"),
        m2m_linked=local_grind.get("m2m_linked"),
        cloud_recipe_id=local_grind.get("cloud_recipe_id"),
        source="local_db",
        yield_g=yield_g,
        shot_time_s=shot_time_s,
        brew_ratio=brew_ratio,
        shot_quality_overall=shot_quality.get("overall"),
        shot_quality_brew_time=shot_quality.get("brewTime"),
        shot_quality_grind_weight=shot_quality.get("grindWeight"),
        shot_quality_grind_time=shot_quality.get("grindTime"),
    )


def summarize_wss_driver_state(driver_state: dict[str, Any] | None) -> GrindSummary | None:
    """Build a fallback GrindSummary directly from live WSS RequestDriverState."""
    if not isinstance(driver_state, dict):
        return None
    data = driver_state.get("data") if isinstance(driver_state.get("data"), dict) else driver_state
    raw_res = data.get("grindResultWeightGr")
    raw_tgt = data.get("grindTargetWeightGr")
    raw_ms = data.get("motorRunTimeMs")
    if raw_res is None and raw_ms is None:
        return None

    dose_g = (
        round(float(raw_res), 1)
        if isinstance(raw_res, (int, float)) and not isinstance(raw_res, bool)
        else None
    )
    dose_target_g = (
        round(float(raw_tgt), 1)
        if isinstance(raw_tgt, (int, float)) and not isinstance(raw_tgt, bool)
        else None
    )
    dose_dev = (
        round(float(raw_res) - float(raw_tgt), 2)
        if isinstance(raw_res, (int, float))
        and isinstance(raw_tgt, (int, float))
        and not isinstance(raw_res, bool)
        and not isinstance(raw_tgt, bool)
        else None
    )
    failure = str(data.get("grindFailure") or "").strip()
    successful = (failure in ("", "None")) if failure or "grindFailure" in data else None

    return GrindSummary(
        dose_g=dose_g,
        dose_target_g=dose_target_g,
        dose_deviation_g=dose_dev,
        grind_setting_um=extract_live_dd_um(driver_state),
        grind_time_s=ms_to_s(raw_ms, 1),
        successful=successful,
        source="local_wss",
    )


def extract_cloud_error_summary(errors: list[dict[str, Any]]) -> tuple[int, str | None]:
    """Return (active_error_count, last_error_text) from Sync Cloud error events.

    Handles both `translation.header` (real E64 WS firmware payloads) and `payload.errorType`,
    avoiding generic `ERROR_RAISE` strings, and filters cleared errors when present.
    """
    if not errors:
        return 0, None

    cleared_uuids: set[str] = set()
    for err in errors:
        if not isinstance(err, dict):
            continue
        if str(err.get("name") or "").upper() == "ERROR_CLEAR":
            rel = nested_get(err, "payload.relatedEventUuid") or err.get("relatedEventUuid")
            if rel:
                cleared_uuids.add(str(rel))

    active: list[dict[str, Any]] = []
    for err in errors:
        if not isinstance(err, dict):
            continue
        if err.get("cleared") is True:
            continue
        if str(err.get("name") or "").upper() == "ERROR_CLEAR":
            continue
        uid = str(err.get("eventUuid") or "")
        if uid and uid in cleared_uuids:
            continue
        active.append(err)

    first = active[0] if active else next(
        (
            err
            for err in errors
            if isinstance(err, dict)
            and str(err.get("name") or "").upper() != "ERROR_CLEAR"
        ),
        errors[0],
    )
    trans = first.get("translation") if isinstance(first.get("translation"), dict) else {}
    raw_name = str(first.get("name") or "").strip()
    fallback_name = raw_name if raw_name.upper() not in ("ERROR_RAISE", "ERROR_CLEAR", "") else None
    text = (
        trans.get("header")
        or trans.get("text")
        or trans.get("title")
        or nested_get(first, "payload.errorType")
        or nested_get(first, "payload.code")
        or fallback_name
    )
    return len(active), (str(text).strip() if text else None)


def extract_hardware_faults(driver_state: dict[str, Any] | None) -> list[str]:
    """Extract active hardware/sensor fault names from local WSS RequestDriverState.

    Note: E64 WS does not populate NTC2 (`ntc2Failed: true`, `ntc2TempDegC: -999`),
    so `ntc2Failed` is intentionally excluded from hardware faults.
    """
    if not isinstance(driver_state, dict):
        return []
    data = driver_state.get("data") if isinstance(driver_state.get("data"), dict) else driver_state
    faults: list[str] = []
    flag_map = (
        ("ddSensorFailed", "dd_sensor_failed"),
        ("ntc1Failed", "ntc1_failed"),
        ("overheatNtc1", "overheat_ntc1"),
        ("fan1Failed", "fan1_failed"),
        ("fan2Failed", "fan2_failed"),
        ("espFuseFailed", "esp_fuse_failed"),
        ("espUartFailed", "esp_uart_failed"),
        ("shiftCompensationFailed", "shift_compensation_failed"),
    )
    for key, label in flag_map:
        if data.get(key) is True:
            faults.append(label)
    if data.get("overheatNtc2") is True and data.get("ntc2Failed") is not True:
        faults.append("overheat_ntc2")
    if data.get("espAlive") is False:
        faults.append("esp_not_alive")
    agsa = str(data.get("agsaStatus") or "").strip()
    if agsa and agsa not in ("Normal", "Adjusting", "Calibrating", "Idle", "OK"):
        faults.append(f"agsa_{agsa.lower()}")
    gfail = str(data.get("grindFailure") or "").strip()
    if gfail and gfail.lower() != "none":
        faults.append(f"grind_{gfail.lower()}")
    return faults


def compute_today_grind_stats(grinds: list[dict[str, Any]]) -> tuple[int, float]:
    """Return (grinds_today, coffee_ground_today_g) in the local Home Assistant timezone."""
    today_local = dt_util.now().date()
    count = 0
    total_mg = 0.0
    for item in grinds:
        if not isinstance(item, dict):
            continue
        ts = parse_timestamp(item.get("cloudDate") or item.get("deviceDate"))
        if ts is None:
            continue
        if dt_util.as_local(ts).date() != today_local:
            continue
        count += 1
        weight_mg = nested_get(item, "payload.weightActual")
        if isinstance(weight_mg, (int, float)) and not isinstance(weight_mg, bool):
            total_mg += float(weight_mg)
    return count, round(total_mg / 1000.0, 1)


def extract_device_status(
    device: dict[str, Any] | None,
    latest_status_entity: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Merge DeviceStatus fields from Device.status.status and DeviceStatusEntity.status."""
    status: dict[str, Any] = {}
    for candidate in (
        nested_get(device, "status.status"),
        nested_get(latest_status_entity, "status"),
    ):
        if isinstance(candidate, dict):
            for key, value in candidate.items():
                if value is not None:
                    status[key] = value
    return status


def extract_live_dd_um(driver_state: dict[str, Any] | None) -> float | None:
    """Extract live burr disc distance in µm from a local WSS RequestDriverStateResult.

    The E64 WS reports `ddValueDum` in deci-micrometers (0.1 µm), e.g. 951 -> 95.1 µm
    (matching Sync Cloud `dddActual: 95`).
    """
    if not isinstance(driver_state, dict):
        return None
    data = driver_state.get("data") if isinstance(driver_state.get("data"), dict) else driver_state
    dum = data.get("ddValueDum")
    if isinstance(dum, (int, float)) and not isinstance(dum, bool):
        return round(float(dum) / 10.0, 1)
    for key in ("ddValueUm", "ddValue", "discDistanceUm", "discDistance"):
        val = data.get(key)
        if isinstance(val, (int, float)) and not isinstance(val, bool):
            return round(float(val), 1)
    return None
