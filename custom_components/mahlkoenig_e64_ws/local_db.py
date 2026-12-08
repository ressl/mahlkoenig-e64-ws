"""Local SQLite database and CSV machine-log parsers for Mahlkönig E64 WS.

Parses the official stock-firmware `POST /rest_api/download_database` SQLite snapshot
and `POST /rest_api/download_machine_logs` ZIP archive on LAN (zero Cloud required).
Only explicitly allowlisted non-PII settings are exposed in `safe_settings`.
`Wifi.StaSsid` is read strictly ephemerally in RAM for RSSI scan matching and never exposed.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass, field
from datetime import date, timedelta
import heapq
import io
import json
import sqlite3
from typing import Any
import zipfile
import zlib

from homeassistant.util import dt as dt_util

from .analytics import parse_timestamp
from .const import LOCAL_DISC_LIFETIME_S, RECENT_GRINDS_LIMIT

SQLITE_MAGIC = b"SQLite format 3\x00"
# Strict allowlist for safe_settings exported by services/diagnostics (never a denylist!)
_SAFE_SETTING_EXACT = frozenset(
    {
        "Agsa.AgsaUponRecipeChange",
        "Cloud.ConnectionEnabled",
        "Cloud.TermsAcknowledged",
        "Gbw.LastGbwCalibrationDate",
        "Grinding.OvershootWeight",
        "Grinding.Portafilter.DetectionEnabled",
        "Grinding.SelectedRecipeIndex",
        "System.Language",
        "System.SetupWizard.State",
        "Version",
        "Wifi.Enabled",
        "Wifi.Mode",
        "Wifi.StaDhcp",
        "timezoneId",
        "timezoneIdWasEntered",
    }
)
_SAFE_SETTING_PREFIXES = (
    "Cloud.State.",
    "Grinding.",
    "Gbw.",
    "Agsa.",
)
_MAX_ZIP_UNCOMPRESSED_BYTES = 16 * 1024 * 1024


class LocalDatabaseError(Exception):
    """Raised when the downloaded local E64 WS database or log archive is invalid."""


@dataclass(slots=True)
class LocalDatabaseSnapshot:
    """Structured read-only snapshot parsed from the E64 WS local SQLite database."""

    total_grinds: int = 0
    successful_grinds: int = 0
    total_coffee_ground_g: float = 0.0
    total_grind_time_s: float = 0.0
    disc_usage_s: float = 0.0
    disc_health_pct: float | None = None
    latest_grind_id: int | None = None
    grinds_today: int = 0
    coffee_ground_today_g: float = 0.0
    parsed_local_date: date | None = None
    recent_grinds: list[dict[str, Any]] = field(default_factory=list)
    recipes: list[dict[str, Any]] = field(default_factory=list)
    portafilters: list[dict[str, Any]] = field(default_factory=list)
    alerts: list[dict[str, Any]] = field(default_factory=list)
    active_alerts: list[dict[str, Any]] = field(default_factory=list)
    service_events: list[dict[str, Any]] = field(default_factory=list)
    brew_events: list[dict[str, Any]] = field(default_factory=list)
    selected_recipe_index: int | None = None
    gbs_predicted_um: float | None = None
    last_gbw_calibration_date: str | None = None
    overshoot_weight_g: float | None = None
    portafilter_detection_enabled: bool | None = None
    agsa_upon_recipe_change: bool | None = None
    cloud_connection_enabled: bool | None = None
    m2m_active_machine: str | None = None
    safe_settings: dict[str, Any] = field(default_factory=dict)
    # Ephemeral internal field used ONLY for matching scan_wifi RSSI; never exposed!
    connected_wifi_ssid: str | None = None


def _is_allowlisted_safe_setting(key: str) -> bool:
    """Return True iff `key` is explicitly allowlisted as non-sensitive technical config."""
    if key in _SAFE_SETTING_EXACT:
        return True
    return any(key.startswith(prefix) for prefix in _SAFE_SETTING_PREFIXES)


def _decode_text(raw: Any) -> str | None:
    """Decode SQLite TEXT or BLOB (UTF-8 bytes) columns cleanly without b'...' reprs or NULs."""
    if raw is None:
        return None
    if isinstance(raw, memoryview):
        raw = raw.tobytes()
    if isinstance(raw, (bytes, bytearray)):
        text = raw.decode("utf-8", errors="replace")
    else:
        text = str(raw)
    text = text.replace("\x00", "").strip()
    return text or None


def _decode_setting_value(raw: Any) -> Any:
    if isinstance(raw, memoryview):
        raw = raw.tobytes()
    if isinstance(raw, (bytes, bytearray)):
        raw = raw.decode("utf-8", errors="replace")
    if not isinstance(raw, str):
        return raw
    text = raw.replace("\x00", "").strip()
    if text.lower() == "true":
        return True
    if text.lower() == "false":
        return False
    return text


def _safe_float(val: Any, div: float = 1.0, digits: int = 1) -> float | None:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return None
    return round(float(val) / div, digits)


def _safe_int(val: Any) -> int | None:
    if isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return int(val)
    if isinstance(val, (bytes, bytearray, memoryview, str)):
        text = _decode_text(val)
        if text is None:
            return None
        try:
            return int(text)
        except ValueError:
            return None
    return None


def _table_exists(cur: sqlite3.Cursor, table_name: str) -> bool:
    row = cur.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (table_name,),
    ).fetchone()
    return row is not None


def _parse_gbs_prediction_um(raw: Any) -> float | None:
    if isinstance(raw, (bytes, bytearray)):
        raw = raw.decode("utf-8", errors="replace")
    if isinstance(raw, str) and raw.strip():
        try:
            obj = json.loads(raw)
        except json.JSONDecodeError:
            return None
        if isinstance(obj, dict):
            val = obj.get("grindSizeUm")
            if isinstance(val, (int, float)) and not isinstance(val, bool):
                return round(float(val), 1)
    return None


def _parse_m2m_active_machine(raw: Any) -> str | None:
    if isinstance(raw, (bytes, bytearray)):
        raw = raw.decode("utf-8", errors="replace")
    if isinstance(raw, str) and raw.strip():
        try:
            obj = json.loads(raw)
        except json.JSONDecodeError:
            return None
        if isinstance(obj, dict):
            man = str(obj.get("manufacturer") or "").strip()
            active = str(obj.get("activeCm") or "").strip()
            return man or active or None
    return None


def _parse_recipe_gbs_data(raw: Any) -> dict[str, Any]:
    """Parse recipe_entries.recipe_gbs_data BLOB JSON (`coursenessDeciMym` is 0.1 µm)."""
    if isinstance(raw, (bytes, bytearray)):
        raw = raw.decode("utf-8", errors="replace")
    if not isinstance(raw, str) or not raw.strip():
        return {}
    try:
        obj = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    if not isinstance(obj, dict):
        return {}
    out: dict[str, Any] = {}
    # Note vendor typo: "coursenessDeciMym" (in 0.1 µm)
    dum = obj.get("coursenessDeciMym")
    if isinstance(dum, (int, float)) and not isinstance(dum, bool):
        out["gbs_target_um"] = round(float(dum) / 10.0, 1)
    init_um = obj.get("initializationValueMym")
    if isinstance(init_um, (int, float)) and not isinstance(init_um, bool):
        out["gbs_init_um"] = round(float(init_um), 1)
    if obj.get("gbsMode"):
        out["gbs_mode"] = str(obj["gbsMode"])
    return out


def _open_in_memory_sqlite(db_bytes: bytes) -> sqlite3.Connection:
    """Deserialize SQLite bytes completely in RAM (converting WAL header bytes 18..19)."""
    buf = bytearray(db_bytes)
    # In-memory sqlite3_deserialize refuses WAL header markers (2, 2);
    # rest_api.php runs PRAGMA wal_checkpoint(FULL) before download, so switching
    # bytes 18..19 to legacy journal mode (1, 1) in RAM is safe and zero-disk-I/O.
    if len(buf) >= 20 and buf[18] == 2 and buf[19] == 2:
        buf[18] = 1
        buf[19] = 1
    conn = sqlite3.connect(":memory:")
    try:
        conn.deserialize(bytes(buf))
        # Read TEXT columns as raw bytes so malformed UTF-8 in any cell never crashes sqlite3
        conn.text_factory = bytes
        conn.row_factory = sqlite3.Row
    except Exception:
        conn.close()
        raise
    return conn


def parse_local_database_bytes(
    db_bytes: bytes, *, recent_limit: int = RECENT_GRINDS_LIMIT
) -> LocalDatabaseSnapshot:
    """Parse raw SQLite bytes downloaded from `/rest_api/download_database` in RAM.

    Must be called from an executor thread (performs synchronous sqlite3 parsing).
    """
    if not db_bytes or not db_bytes.startswith(SQLITE_MAGIC):
        raise LocalDatabaseError("Downloaded payload is not a valid SQLite 3 database")

    conn: sqlite3.Connection | None = None
    try:
        conn = _open_in_memory_sqlite(db_bytes)
        cur = conn.cursor()
        snap = LocalDatabaseSnapshot()

        # ── 1. Settings (strictly non-sensitive keys only) ───────────────────
        if _table_exists(cur, "settings"):
            for row in cur.execute("SELECT key, value FROM settings ORDER BY key"):
                key = _decode_text(row["key"])
                if not key:
                    continue
                if key == "Wifi.StaSsid":
                    # Capture strictly internally for scan_wifi RSSI matching; never store in safe_settings!
                    decoded_ssid = _decode_setting_value(row["value"])
                    if isinstance(decoded_ssid, str) and decoded_ssid:
                        snap.connected_wifi_ssid = decoded_ssid
                    continue
                raw_val = row["value"]
                if key == "Gbs.State.EffectiveGrindSizePrediction":
                    snap.gbs_predicted_um = _parse_gbs_prediction_um(raw_val)
                    continue
                if key == "M2m.CoffeeMachinesConfig":
                    snap.m2m_active_machine = _parse_m2m_active_machine(raw_val)
                    continue
                if not _is_allowlisted_safe_setting(key):
                    continue

                decoded = _decode_setting_value(raw_val)
                if key == "Grinding.SelectedRecipeIndex":
                    try:
                        snap.selected_recipe_index = int(str(decoded))
                    except ValueError:
                        pass
                elif key == "Gbw.LastGbwCalibrationDate" and isinstance(decoded, str) and decoded:
                    snap.last_gbw_calibration_date = decoded
                elif key == "Grinding.OvershootWeight":
                    try:
                        snap.overshoot_weight_g = round(float(str(decoded)) / 1_000_000.0, 3)
                    except ValueError:
                        pass
                elif key == "Grinding.Portafilter.DetectionEnabled" and isinstance(decoded, bool):
                    snap.portafilter_detection_enabled = decoded
                elif key == "Agsa.AgsaUponRecipeChange" and isinstance(decoded, bool):
                    snap.agsa_upon_recipe_change = decoded
                elif key == "Cloud.ConnectionEnabled" and isinstance(decoded, bool):
                    snap.cloud_connection_enabled = decoded

                # Retain only flat scalar allowlisted settings
                if isinstance(decoded, (str, int, float, bool)):
                    snap.safe_settings[key] = decoded

        # ── 2. Local On-Grinder Recipes (Slots 1–6+) ─────────────────────────
        if _table_exists(cur, "recipe_entries") and _table_exists(cur, "recipe_data"):
            has_modes = _table_exists(cur, "recipe_modes")
            has_types = _table_exists(cur, "recipe_types")
            has_icons = _table_exists(cur, "recipe_icons")
            mode_join = (
                "LEFT JOIN recipe_modes m ON d.recipe_mode_id = m.recipe_mode_id"
                if has_modes
                else ""
            )
            type_join = (
                "LEFT JOIN recipe_types t ON d.recipe_type_id = t.recipe_type_id"
                if has_types
                else ""
            )
            icon_join = (
                "LEFT JOIN recipe_icons i ON d.recipe_icon_id = i.recipe_icon_id"
                if has_icons
                else ""
            )
            mode_col = "m.recipe_mode_name" if has_modes else "NULL AS recipe_mode_name"
            type_col = "t.recipe_type_name" if has_types else "NULL AS recipe_type_name"
            icon_col = "i.recipe_icon_name" if has_icons else "NULL AS recipe_icon_name"

            for row in cur.execute(
                f"""
                SELECT e.recipe_index, e.recipe_active, e.recipe_cpr_id, e.recipe_gbs_data,
                       d.recipe_data_id, d.recipe_amount, d.recipe_coarseness,
                       d.recipe_brew_time, d.recipe_brew_weight,
                       {mode_col}, {type_col}, {icon_col}
                FROM recipe_entries e
                LEFT JOIN recipe_data d ON e.recipe_data_id = d.recipe_data_id
                {mode_join}
                {type_join}
                {icon_join}
                ORDER BY e.recipe_index ASC
                """
            ):
                mode_name = _decode_text(row["recipe_mode_name"])
                amount_raw = row["recipe_amount"]
                dose_g = (
                    _safe_float(amount_raw, 1000.0, 1)
                    if mode_name == "ByWeight"
                    else None
                )
                time_s = (
                    _safe_float(amount_raw, 1000.0, 1)
                    if mode_name == "ByTime"
                    else None
                )
                cpr_id = _safe_int(row["recipe_cpr_id"])
                gbs_meta = _parse_recipe_gbs_data(row["recipe_gbs_data"])
                snap.recipes.append(
                    {
                        "slot": _safe_int(row["recipe_index"]),
                        "active": bool(row["recipe_active"]),
                        "selected": (
                            snap.selected_recipe_index is not None
                            and _safe_int(row["recipe_index"]) == snap.selected_recipe_index
                        ),
                        "cloud_recipe_id": cpr_id if cpr_id and cpr_id > 0 else None,
                        "mode": mode_name,
                        "type": _decode_text(row["recipe_type_name"]),
                        "icon": _decode_text(row["recipe_icon_name"]),
                        "dose_target_g": dose_g,
                        "grind_time_target_s": time_s,
                        "coarseness_um": _safe_int(row["recipe_coarseness"]),
                        "brew_time_target_s": _safe_float(row["recipe_brew_time"], 1000.0, 1),
                        "brew_weight_target_g": _safe_float(row["recipe_brew_weight"], 1000.0, 1),
                        "gbs_target_um": gbs_meta.get("gbs_target_um"),
                        "gbs_init_um": gbs_meta.get("gbs_init_um"),
                        "gbs_mode": gbs_meta.get("gbs_mode"),
                    }
                )

        # ── 3. Taught-in Portafilters ────────────────────────────────────────
        if _table_exists(cur, "portafilters"):
            for row in cur.execute(
                "SELECT portafilter_id, weight, weight_tolerance, recipe_index "
                "FROM portafilters ORDER BY portafilter_id ASC"
            ):
                snap.portafilters.append(
                    {
                        "portafilter_id": _safe_int(row["portafilter_id"]),
                        "weight_g": _safe_float(row["weight"], 1000.0, 1),
                        "tolerance_g": _safe_float(row["weight_tolerance"], 1000.0, 1),
                        "recipe_index": _safe_int(row["recipe_index"]),
                    }
                )

        # ── 4. Grind Log (Totals, Today & Recent History) ────────────────────
        if _table_exists(cur, "grind_log"):
            agg = cur.execute(
                """
                SELECT COUNT(*) AS cnt,
                       COALESCE(SUM(CASE WHEN grind_successfull = 1 THEN 1 ELSE 0 END), 0) AS ok_cnt,
                       COALESCE(SUM(CASE WHEN grind_weight > 0 THEN grind_weight ELSE 0 END), 0) AS sum_mg,
                       COALESCE(SUM(CASE WHEN grind_duration > 0 THEN grind_duration ELSE 0 END), 0) AS sum_ms,
                       MAX(grind_id) AS max_id
                FROM grind_log
                """
            ).fetchone()
            if agg:
                snap.total_grinds = int(agg["cnt"] or 0)
                snap.successful_grinds = int(agg["ok_cnt"] or 0)
                snap.total_coffee_ground_g = round(float(agg["sum_mg"] or 0) / 1000.0, 1)
                snap.total_grind_time_s = round(float(agg["sum_ms"] or 0) / 1000.0, 1)
                snap.latest_grind_id = _safe_int(agg["max_id"])

            # Local burr usage & health estimate (verified 250 h = 900_000 s from libNgxUi.so)
            disc_reset_dt = None
            if _table_exists(cur, "event_log"):
                if _table_exists(cur, "event_types"):
                    rrow = cur.execute(
                        "SELECT e.event_date_time FROM event_log e "
                        "LEFT JOIN event_types t ON e.event_type_id = t.event_type_id "
                        "WHERE (CAST(t.event_type_name AS TEXT) = 'DiscUsageReset' OR e.event_type_id = 8) "
                        "AND e.event_date_time IS NOT NULL AND CAST(e.event_date_time AS TEXT) != '' "
                        "ORDER BY e.event_id DESC LIMIT 1"
                    ).fetchone()
                else:
                    rrow = cur.execute(
                        "SELECT event_date_time FROM event_log "
                        "WHERE event_type_id = 8 "
                        "AND event_date_time IS NOT NULL AND CAST(event_date_time AS TEXT) != '' "
                        "ORDER BY event_id DESC LIMIT 1"
                    ).fetchone()
                if rrow and rrow["event_date_time"]:
                    disc_reset_dt = parse_timestamp(_decode_text(rrow["event_date_time"]))

            if disc_reset_dt is not None:
                # Find the highest grind_id strictly before disc_reset_dt so untimestamped grinds
                # occurring AFTER the reset are accurately included (and BLOB timestamps work).
                last_pre_reset_id = 0
                for gts_row in cur.execute(
                    "SELECT grind_id, grind_date_time FROM grind_log "
                    "WHERE grind_date_time IS NOT NULL AND CAST(grind_date_time AS TEXT) != '' "
                    "ORDER BY grind_id DESC"
                ):
                    gts = parse_timestamp(_decode_text(gts_row["grind_date_time"]))
                    gid_val = _safe_int(gts_row["grind_id"])
                    if gts is not None and gid_val is not None and gts < disc_reset_dt:
                        last_pre_reset_id = gid_val
                        break
                d_row = cur.execute(
                    "SELECT COALESCE(SUM(CASE WHEN grind_duration > 0 THEN grind_duration ELSE 0 END), 0) "
                    "FROM grind_log WHERE grind_id > ?",
                    (last_pre_reset_id,),
                ).fetchone()
                snap.disc_usage_s = round(float(d_row[0] or 0) / 1000.0, 1) if d_row else 0.0
            else:
                snap.disc_usage_s = snap.total_grind_time_s
            snap.disc_health_pct = max(
                0.0, round(100.0 - (snap.disc_usage_s / LOCAL_DISC_LIFETIME_S) * 100.0, 1)
            )

            # Local brew events keyed by grind_id (when present)
            brew_by_grind_id: dict[int, dict[str, Any]] = {}
            if _table_exists(cur, "brew_events"):
                for brow in cur.execute(
                    """
                    SELECT brew_id, brew_uuid, brew_group, brew_validity,
                           brew_duration, brew_volume, brew_mass, grind_id
                    FROM brew_events
                    ORDER BY brew_id DESC
                    LIMIT ?
                    """,
                    (recent_limit,),
                ):
                    bdict = {
                        "brew_id": _safe_int(brow["brew_id"]),
                        "brew_uuid": _decode_text(brow["brew_uuid"]) or "",
                        "brew_group": _decode_text(brow["brew_group"]) or "",
                        "valid": bool(brow["brew_validity"]),
                        "duration_s": _safe_float(brow["brew_duration"], 1000.0, 1),
                        "volume_ml": _safe_float(brow["brew_volume"], 1000.0, 1),
                        "mass_g": _safe_float(brow["brew_mass"], 1000.0, 1),
                        "grind_id": _safe_int(brow["grind_id"]),
                    }
                    snap.brew_events.append(bdict)
                    gid = bdict["grind_id"]
                    if gid is not None and gid not in brew_by_grind_id:
                        brew_by_grind_id[gid] = bdict

            has_triggers = _table_exists(cur, "grind_trigger_modes")
            has_rdata = _table_exists(cur, "recipe_data")
            has_rmodes = _table_exists(cur, "recipe_modes")
            has_rtypes = _table_exists(cur, "recipe_types")

            trig_join = (
                "LEFT JOIN grind_trigger_modes tm ON g.grind_trigger_id = tm.grind_trigger_id"
                if has_triggers
                else ""
            )
            rdata_join = (
                "LEFT JOIN recipe_data d ON g.recipe_data_id = d.recipe_data_id"
                if has_rdata
                else ""
            )
            rmode_join = (
                "LEFT JOIN recipe_modes rm ON d.recipe_mode_id = rm.recipe_mode_id"
                if (has_rdata and has_rmodes)
                else ""
            )
            rtype_join = (
                "LEFT JOIN recipe_types rt ON d.recipe_type_id = rt.recipe_type_id"
                if (has_rdata and has_rtypes)
                else ""
            )
            trig_col = "tm.grind_trigger_name" if has_triggers else "NULL AS grind_trigger_name"
            rdata_cols = (
                "d.recipe_amount, d.recipe_coarseness, d.recipe_brew_time, d.recipe_brew_weight"
                if has_rdata
                else "NULL AS recipe_amount, NULL AS recipe_coarseness, NULL AS recipe_brew_time, NULL AS recipe_brew_weight"
            )
            rmode_col = (
                "rm.recipe_mode_name"
                if (has_rdata and has_rmodes)
                else "NULL AS recipe_mode_name"
            )
            rtype_col = (
                "rt.recipe_type_name"
                if (has_rdata and has_rtypes)
                else "NULL AS recipe_type_name"
            )

            today_local = dt_util.now().date()
            snap.parsed_local_date = today_local
            today_count = 0
            today_mg = 0.0
            # Pre-filter in SQL with a 1-day UTC margin so huge histories skip old rows
            min_date_prefix = (today_local - timedelta(days=1)).isoformat()

            for trow in cur.execute(
                "SELECT grind_date_time, grind_weight FROM grind_log "
                "WHERE grind_date_time IS NOT NULL AND CAST(grind_date_time AS TEXT) >= ?",
                (min_date_prefix,),
            ):
                ts = parse_timestamp(_decode_text(trow["grind_date_time"]))
                if ts is not None and dt_util.as_local(ts).date() == today_local:
                    today_count += 1
                    w = trow["grind_weight"]
                    if isinstance(w, (int, float)) and not isinstance(w, bool) and w > 0:
                        today_mg += float(w)
            snap.grinds_today = today_count
            snap.coffee_ground_today_g = round(today_mg / 1000.0, 1)

            for row in cur.execute(
                f"""
                SELECT g.grind_id, g.grind_uuid, g.grind_date_time, g.recipe_index,
                       g.recipe_cpr_id, g.grind_ddd, g.grind_duration, g.grind_duration_noload,
                       g.grind_weight, g.grind_successfull, g.recipe_gbs_enabled,
                       {trig_col}, {rdata_cols}, {rmode_col}, {rtype_col}
                FROM grind_log g
                {trig_join}
                {rdata_join}
                {rmode_join}
                {rtype_join}
                ORDER BY g.grind_id DESC
                LIMIT ?
                """,
                (recent_limit,),
            ):
                gid = _safe_int(row["grind_id"])
                mode_name = _decode_text(row["recipe_mode_name"])
                amount_raw = row["recipe_amount"]
                dose_g = _safe_float(row["grind_weight"], 1000.0, 2)
                dose_target_g = (
                    _safe_float(amount_raw, 1000.0, 2) if mode_name == "ByWeight" else None
                )
                grind_time_target_s = (
                    _safe_float(amount_raw, 1000.0, 1) if mode_name == "ByTime" else None
                )
                ddd_um = _safe_float(row["grind_ddd"], 10.0, 1)
                ddd_target = _safe_int(row["recipe_coarseness"])
                cpr_id = _safe_int(row["recipe_cpr_id"])
                raw_dt = _decode_text(row["grind_date_time"])
                linked_brew = brew_by_grind_id.get(gid) if gid is not None else None
                brew_ratio = None
                if linked_brew and linked_brew.get("mass_g") and dose_g and dose_g > 0:
                    brew_ratio = round(float(linked_brew["mass_g"]) / float(dose_g), 2)

                snap.recent_grinds.append(
                    {
                        "source": "local_db",
                        "grind_id": gid,
                        "event_uuid": _decode_text(row["grind_uuid"]),
                        "timestamp": raw_dt,
                        "recipe_index": _safe_int(row["recipe_index"]),
                        "cloud_recipe_id": cpr_id if cpr_id and cpr_id > 0 else None,
                        "recipe_mode": mode_name,
                        "recipe_type": _decode_text(row["recipe_type_name"]),
                        "trigger_mode": _decode_text(row["grind_trigger_name"]),
                        "grind_setting_um": ddd_um,
                        "grind_setting_target_um": ddd_target,
                        "grind_setting_deviation_um": (
                            round(ddd_um - float(ddd_target), 1)
                            if ddd_um is not None and ddd_target is not None
                            else None
                        ),
                        "dose_g": round(dose_g, 1) if dose_g is not None else None,
                        "dose_target_g": (
                            round(dose_target_g, 1) if dose_target_g is not None else None
                        ),
                        "dose_deviation_g": (
                            round(dose_g - dose_target_g, 2)
                            if dose_g is not None and dose_target_g is not None
                            else None
                        ),
                        "grind_time_s": _safe_float(row["grind_duration"], 1000.0, 1),
                        "grind_time_noload_s": _safe_float(
                            row["grind_duration_noload"], 1000.0, 1
                        ),
                        "grind_time_target_s": grind_time_target_s,
                        "brew_time_target_s": _safe_float(row["recipe_brew_time"], 1000.0, 1),
                        "brew_weight_target_g": _safe_float(row["recipe_brew_weight"], 1000.0, 1),
                        "successful": bool(row["grind_successfull"]),
                        "m2m_linked": bool(row["recipe_gbs_enabled"])
                        if row["recipe_gbs_enabled"] is not None
                        else None,
                        "yield_g": linked_brew.get("mass_g") if linked_brew else None,
                        "shot_time_s": linked_brew.get("duration_s") if linked_brew else None,
                        "brew_ratio": brew_ratio,
                    }
                )

        # ── 5. Local Alert Log (exact raised/cleared pairing) ────────────────
        if _table_exists(cur, "alert_log"):
            has_atypes = _table_exists(cur, "alert_types")
            atype_join = (
                "LEFT JOIN alert_types t ON a.alert_type_id = t.alert_type_id"
                if has_atypes
                else ""
            )
            atype_col = "t.alert_type_name" if has_atypes else "CAST(a.alert_type_id AS TEXT) AS alert_type_name"

            all_alert_rows = cur.execute(
                f"""
                SELECT a.alert_id, a.alert_type_id, {atype_col}, a.alert_uuid, a.alert_date_time,
                       a.alert_details, a.alert_active, a.alert_related_id
                FROM alert_log a
                {atype_join}
                ORDER BY a.alert_id DESC
                """
            ).fetchall()

            # An alert_type_id is currently active iff its newest row (MAX(alert_id))
            # has alert_active == 1 (and not superseded by a clear row).
            latest_by_type: dict[int, int] = {}
            active_latest_ids: set[int] = set()
            for arow in all_alert_rows:
                tid = _safe_int(arow["alert_type_id"])
                aid = _safe_int(arow["alert_id"])
                if tid is None or aid is None:
                    continue
                if tid not in latest_by_type:
                    latest_by_type[tid] = aid
                    if (_safe_int(arow["alert_active"]) or 0) == 1:
                        active_latest_ids.add(aid)

            # Build active_alerts across ALL rows (never dropped by the 50-row history cap!)
            for idx, arow in enumerate(all_alert_rows):
                aid = _safe_int(arow["alert_id"])
                is_active = bool(aid is not None and aid in active_latest_ids)
                if idx >= 50 and not is_active:
                    continue
                active_flag = (_safe_int(arow["alert_active"]) or 0) == 1
                entry = {
                    "alert_id": aid,
                    "alert_type": _decode_text(arow["alert_type_name"]) or "Unknown",
                    "timestamp": _decode_text(arow["alert_date_time"]),
                    "details": _decode_text(arow["alert_details"]),
                    "raised": active_flag,
                    "related_id": _safe_int(arow["alert_related_id"]),
                    "active": is_active,
                }
                if idx < 50:
                    snap.alerts.append(entry)
                if is_active:
                    snap.active_alerts.append(entry)

        # ── 6. Local Service / Lifecycle Events ──────────────────────────────
        if _table_exists(cur, "event_log"):
            has_etypes = _table_exists(cur, "event_types")
            etype_join = (
                "LEFT JOIN event_types t ON e.event_type_id = t.event_type_id"
                if has_etypes
                else ""
            )
            etype_col = "t.event_type_name" if has_etypes else "CAST(e.event_type_id AS TEXT) AS event_type_name"
            for erow in cur.execute(
                f"""
                SELECT e.event_id, {etype_col}, e.event_date_time, e.event_details
                FROM event_log e
                {etype_join}
                ORDER BY e.event_id DESC
                LIMIT 25
                """
            ):
                snap.service_events.append(
                    {
                        "event_id": _safe_int(erow["event_id"]),
                        "event_type": _decode_text(erow["event_type_name"]) or "Unknown",
                        "timestamp": _decode_text(erow["event_date_time"]),
                        "details": _decode_text(erow["event_details"]),
                    }
                )

        return snap
    except LocalDatabaseError:
        raise
    except (sqlite3.Error, ValueError, TypeError, OverflowError) as err:
        raise LocalDatabaseError(f"Failed to parse E64 WS SQLite database: {err}") from err
    finally:
        if conn is not None:
            conn.close()


def _select_newest_csv_rows(
    reader: csv.DictReader[str], id_col: str, limit: int
) -> list[dict[str, Any]]:
    """Stream CSV rows keeping the top-`limit` newest rows in O(limit) memory (DESC order).

    Order-agnostic: handles stock E64 WS firmware's native `ORDER BY id DESC` CSVs as well as
    ascending CSVs, always returning rows sorted newest-first by numeric `id_col`.
    Falls back to the first `limit` rows (native DESC order) when no numeric IDs exist.
    """
    heap: list[tuple[int, int, dict[str, Any]]] = []
    fallback_first: list[dict[str, Any]] = []
    for seq, row in enumerate(reader):
        row_dict = dict(row)
        if len(fallback_first) < limit:
            fallback_first.append(row_dict)
        raw_id = row_dict.get(id_col)
        parsed_id = _safe_int(raw_id)
        if parsed_id is None:
            continue
        item = (parsed_id, -seq, row_dict)
        if len(heap) < limit:
            heapq.heappush(heap, item)
        elif parsed_id > heap[0][0]:
            heapq.heapreplace(heap, item)

    if heap:
        heap.sort(key=lambda x: (x[0], x[1]), reverse=True)
        return [row for _, _, row in heap]
    return fallback_first


def parse_machine_logs_zip(zip_bytes: bytes, *, limit: int = 50) -> dict[str, Any]:
    """Parse the ZIP archive from `/rest_api/download_machine_logs` into newest-first lists."""
    if not zip_bytes or not zip_bytes.startswith(b"PK"):
        raise LocalDatabaseError("Downloaded machine logs payload is not a valid ZIP archive")

    limit = max(1, min(500, int(limit)))
    grind_logs: list[dict[str, Any]] = []
    service_logs: list[dict[str, Any]] = []
    files: list[str] = []

    try:
        with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
            total_uncompressed = sum(info.file_size for info in zf.infolist())
            if total_uncompressed > _MAX_ZIP_UNCOMPRESSED_BYTES:
                raise LocalDatabaseError("Machine logs archive exceeds safe size limit")

            for info in zf.infolist():
                if info.is_dir():
                    continue
                name = info.filename
                files.append(name)
                if not name.lower().endswith(".csv"):
                    continue
                raw_text = zf.read(info).decode("utf-8", errors="replace")
                reader = csv.DictReader(io.StringIO(raw_text))
                low = name.lower()
                if "grindlog" in low:
                    grind_logs.extend(_select_newest_csv_rows(reader, "grind_id", limit))
                elif "servicelog" in low:
                    service_logs.extend(_select_newest_csv_rows(reader, "event_id", limit))
    except LocalDatabaseError:
        raise
    except (
        zipfile.BadZipFile,
        csv.Error,
        zlib.error,
        RuntimeError,
        NotImplementedError,
        OSError,
        ValueError,
    ) as err:
        raise LocalDatabaseError(f"Corrupt or unsupported machine logs ZIP archive: {err}") from err

    # If multiple CSV files of the same type existed, keep newest `limit` overall
    if len(grind_logs) > limit:
        grind_logs.sort(key=lambda r: _safe_int(r.get("grind_id")) or -1, reverse=True)
        grind_logs = grind_logs[:limit]
    if len(service_logs) > limit:
        service_logs.sort(key=lambda r: _safe_int(r.get("event_id")) or -1, reverse=True)
        service_logs = service_logs[:limit]

    return {
        "files": files,
        "grind_logs": grind_logs,
        "service_logs": service_logs,
    }
