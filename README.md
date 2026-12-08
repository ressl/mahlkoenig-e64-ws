# Mahlkönig E64 WS for Home Assistant

[![Open your Home Assistant instance and open a repository inside the Home Assistant Community Store.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=ressl&repository=mahlkoenig-e64-ws&category=integration)
[![GitHub Release](https://badgen.net/github/tag/ressl/mahlkoenig-e64-ws?color=E09F3E&label=release)](https://github.com/ressl/mahlkoenig-e64-ws/releases)
[![HACS Custom](https://img.shields.io/badge/HACS-Custom-41BDF5.svg)](https://hacs.xyz/)
[![Home Assistant](https://img.shields.io/badge/Home%20Assistant-2025.8%2B-18BCF2.svg)](https://www.home-assistant.io/)
[![Validate](https://github.com/ressl/mahlkoenig-e64-ws/actions/workflows/validate.yml/badge.svg)](https://github.com/ressl/mahlkoenig-e64-ws/actions/workflows/validate.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-purple.svg)](LICENSE)

Full-featured **Home Assistant Custom Integration (HACS)**, **4 zero-dependency Lovelace Custom Cards with visual `<ha-form>` UI editors**, **Barista Dashboards**, and **Automation Blueprints** for the **Mahlkönig E64 WS** espresso grinder — combining **all three official stock-firmware communication paths** freely in a single unified device.

![Mahlkönig E64 WS Overview Cockpit and Closed-Loop MARO Grind-by-Sync](docs/images/grinder-cockpit-and-gbs.png)

> **Community Project:** Unofficial integration, not affiliated with or supported by Mahlkönig or the Hemro Group. All three paths work strictly with unmodified stock firmware.

---

## Choose Your Paths (Mix & Match Freely)

| Capability | 1. Sync Cloud | 2. Local Grind-by-Sync (M2M) | 3. Local On-Grinder WSS |
| :--- | :---: | :---: | :---: |
| **100 % Local LAN (Zero Cloud)** | ❌ | ✅ | ✅ |
| **TLS Certificate Pinning (TOFU) & Fixable Repairs** | Standard HTTPS | LAN HTTP (Xenia M2M) | ✅ |
| **Live Burr Distance (`ddValueDum` in 0.1 µm), Live Scale & Grinder State** | Last grind | — | ✅ |
| **Automatic Motorized Burr Adjustment (Closed-Loop MARO Model 1 Sync)** | — | ✅ | — |
| **Dose, Deviation, Grind Time, Today & Lifetime Counters** | ✅ | — | — |
| **Burr Health (`discHealth` %), Motor Temp, Active Errors & Firmware Updates** | ✅ | — | Motor NTC1 |
| **Cloud Recipes & Grinder Slot Assignment (Slots 1–12)** | ✅ | — | — |
| **Native `event.<device>_grind_event` Automation Entity** | ✅ | ✅ | — |

---

## Highlights

### 1. Local Grind-by-Sync („Xenia“ M2M Server) + MARO Model 1 Closed-Loop Auto-Sync
- Implements the native local HTTP protocol polled by the E64 WS every 2 s (`/api/v2/machine`, `/api/v2/mako`, `/api/v2/brewratio`, `/api/v2/scripts/execute`).
- Feeds measured extraction time & cup yield directly back to the E64 WS so **the grinder automatically motor-adjusts its burrs** for the next shot.
- **Native [MARO Model 1](https://github.com/ressl/maro-model-1) v2.2+ Synergy:** Listens natively to both `maro_model_1_new_shot` and MARO Firmware 2.2+ local `maro_model_1_status_changed` transitions (checking MARO Cloud promptly once local brewing completes, while cleanly skipping cloud probes on Local-only MARO setups).
- Raises a **Home Assistant Repair warning** automatically if the configured GbS port (default `80`) cannot be bound.

### 2. Local On-Grinder HTTPS / WSS Live Telemetry with TLS Pinning (TOFU)
- Authenticates directly on your LAN using the grinder's regular **Owner** password (`POST /rest_api/login` + `wss://<grinder-ip>:9997`) to stream **real-time burr disc distance (`ddValueDum` in µm)**, **live scale weight (g)**, **live grinder state**, and **motor NTC1 temperature**.
- **Strict TLS Certificate Pinning & Fixable Inline Repairs:** Never transmits your Owner password over unverified TLS (`ssl=False`). During setup, reconfigure, or via a one-click **Home Assistant Repair**, Home Assistant inspects the live grinder certificate without sending credentials, displays Subject, Issuer, validity dates, and SHA-256 fingerprint for confirmation, pins the certificate, and monitors certificate expiry daily (30-day warning).
- Tolerates transient Wi-Fi glitches before marking WSS disconnected and starts cleanly even when the grinder is powered off at boot.

### 3. Mahlkönig Sync Cloud (`sync.mahlkoenig.com`)
- **Zero-DevTools Auto-Discovery:** Automatically discovers your Store ID and E64 WS (supports both Home/Consumer and Commercial Sync accounts with automatic `device-service` fallback).
- **Complete Telemetry & Cloud Writes:** Dose weight & deviation, burr µm & deviation, grind time, paired Sync Scale metrics (yield, shot time, brew ratio, shot quality), midnight-resetting daily counters (`TOTAL_INCREASING`), burr health (`discHealth` %) & usage hours, firmware update entity, and full Cloud Recipe + slot management services.

### 4. Native `EventEntity`, Persisted Controls & Bundled Lovelace Cards
- **`event.<device>_grind_event` (e.g. `event.mahlkonig_e64_ws_grind_event`):** Native Home Assistant Event entity firing `grind_completed`, `gbs_grind`, `gbs_brew_started`, and `gbs_shot_reported` for one-click UI automations.
- **Persisted Runtime Controls:** All `number` thresholds/tuning values (`RestoreNumber`) and `switch` states (`RestoreEntity`) survive Home Assistant restarts.
- **4 Zero-Dependency Lovelace Custom Cards with Visual `<ha-form>` Editors:** Auto-registered at `/mahlkoenig_e64_ws/mahlkoenig-e64-ws-cards.js` (no extra HACS frontend repositories needed) with entity-stamp-driven instant updates.

![Mahlkönig E64 WS Dial-In History Sparkline and Cloud Recipes](docs/images/dialin-history-and-recipes.png)

---

## Installation & Setup

### HACS (Recommended)
1. Click the **Open in HACS** badge above (or **HACS → ⋮ → Custom repositories** → `https://github.com/ressl/mahlkoenig-e64-ws`, category **Integration**).
2. Download **Mahlkönig E64 WS** and **restart Home Assistant**.
3. Start setup via **Settings → Devices & Services → Add Integration → Mahlkönig E64 WS** (or click below):

[![Open your Home Assistant instance and start setting up a new integration.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=mahlkoenig_e64_ws)

### Reconfiguring & Upgrading
- Open **Settings → Devices & Services → Mahlkönig E64 WS → ⋮ → Reconfigure** at any time to enable, update, or disable Sync Cloud, Local Grind-by-Sync, or Local On-Grinder WSS (leave the Owner password blank to keep your saved password) without losing Recorder history.
- **Upgrading from v1.0.x with Local WSS enabled:** Home Assistant automatically raises a fixable **Repair** so you can verify and pin your grinder's TLS certificate in one click before credentials are sent.
- **Privacy-Preserving Diagnostics:** **⋮ → Download diagnostics** exports only a strict technical allowlist (zero credentials, emails, tokens, IDs, names, serial numbers, IPs, or raw payloads).

---

## Dashboards & Automation Blueprints

- **Dashboards ([`dashboards/`](dashboards/)):**
  - [`dashboards/mahlkoenig_e64_ws_dashboard.yaml`](dashboards/mahlkoenig_e64_ws_dashboard.yaml) — 3-view dedicated Mahlkönig E64 WS Dashboard
  - [`dashboards/coffee_bar_maro_e64_dashboard.yaml`](dashboards/coffee_bar_maro_e64_dashboard.yaml) — 4-view Combined Espresso Bar Dashboard (**MARO Model 1 + Mahlkönig E64 WS**)
- **Blueprints ([`blueprints/automation/mahlkoenig_e64_ws/`](blueprints/automation/mahlkoenig_e64_ws/)):**
  - [`maro_model_1_gbs_sync.yaml`](blueprints/automation/mahlkoenig_e64_ws/maro_model_1_gbs_sync.yaml) — Forward MARO Model 1 shots to E64 WS GbS with optional push notifications
  - [`burr_health_and_error_alert.yaml`](blueprints/automation/mahlkoenig_e64_ws/burr_health_and_error_alert.yaml) — Push alerts for burr replacement threshold or active Sync Cloud errors

---

<details>
<summary><strong>Services, Events & Lovelace Card Reference</strong></summary>

### Lovelace Custom Cards
- `custom:mahlkoenig-e64-ws-overview-card` — Micrometer burr dial, live scale/dose, burr health bar, motor temp & 3-path connection pills
- `custom:mahlkoenig-e64-ws-gbs-card` — Interactive Grind-by-Sync control, MARO Auto-Sync status, last MARO shot, manual Time/Yield entry, Arm/Abort & recent GbS log
- `custom:mahlkoenig-e64-ws-history-card` — Burr micrometer trend sparkline (µm) & recent Sync Cloud grinds table
- `custom:mahlkoenig-e64-ws-recipes-card` — Mahlkönig Sync Cloud recipes & assigned grinder slots (Slots 1–12)

### Services
| Service | Purpose |
| :--- | :--- |
| `mahlkoenig_e64_ws.report_shot` | Send measured duration (s) & yield weight (g) to the local GbS server (triggers burr adjustment) |
| `mahlkoenig_e64_ws.abort_shot` | Abort active GbS shot (`MA_EXTRACTION_STATUS=2`, skips burr adjustment) |
| `mahlkoenig_e64_ws.arm_shot` | Manually arm GbS into `ACTIVE SERVING` |
| `mahlkoenig_e64_ws.set_gbs_machine_state` | Mirror espresso machine status (`on`/`off`/`eco`/`testing`/`fault`), temp & tank level |
| `mahlkoenig_e64_ws.create_cloud_recipe` | Create a new Cloud Recipe in Mahlkönig Sync |
| `mahlkoenig_e64_ws.update_cloud_recipe` | Update an existing Cloud Recipe |
| `mahlkoenig_e64_ws.assign_recipe_slot` | Assign a Cloud Recipe to a grinder slot (1–12) |
| `mahlkoenig_e64_ws.update_recipe_thresholds` | Update shot-quality tolerance thresholds |
| `mahlkoenig_e64_ws.mark_notifications_read` | Mark unread Sync Cloud notifications as read |
| `mahlkoenig_e64_ws.query_local_wss` | Run a read-only local WSS query (`RequestDriverState`, `RequestDriverConfig`, `RequestNachineInfo`) |
| `mahlkoenig_e64_ws.force_refresh` | Trigger an immediate refresh across all enabled paths |

### Events
- **Native Entity:** `event.<device>_grind_event` (`grind_completed`, `gbs_grind`, `gbs_brew_started`, `gbs_shot_reported`)
- **Bus Events:** `mahlkoenig_e64_ws_new_grind`, `mahlkoenig_e64_ws_gbs_grind`, `mahlkoenig_e64_ws_gbs_brew_start`, `mahlkoenig_e64_ws_gbs_shot_reported`

</details>

---

## Development & Testing

```bash
uv sync --dev
uv run ruff check custom_components tests
uv run pytest tests/ -v --cov=custom_components/mahlkoenig_e64_ws
node --check custom_components/mahlkoenig_e64_ws/frontend/mahlkoenig-e64-ws-cards.js
```
