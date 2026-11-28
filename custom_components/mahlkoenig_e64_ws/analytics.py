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
    grind_setting_um: int | None = None
    grind_setting_target_um: int | None = None
    grind_setting_deviation_um: int | None = None
    grind_time_s: float | None = None
    grind_time_target_s: float | None = None
    brew_time_target_s: float | None = None
    recipe_index: int | None = None
    recipe_mode: str | None = None
    recipe_type: str | None = None
    filter_type: str | None = None
    trigger_mode: str | None = None
    successful: bool | None = None
    m2m_linked: bool | None = None
    cloud_recipe_id: int | None = None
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
        grind_time_target_s=ms_to_s(payload.get("durationRecipe"), 1),
        brew_time_target_s=ms_to_s(payload.get("brewTimeRecipe"), 1),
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
        yield_g=yield_g,
        shot_time_s=shot_time_s,
        brew_ratio=brew_ratio,
        shot_quality_overall=shot_quality.get("overall"),
        shot_quality_brew_time=shot_quality.get("brewTime"),
        shot_quality_grind_weight=shot_quality.get("grindWeight"),
        shot_quality_grind_time=shot_quality.get("grindTime"),
    )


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
