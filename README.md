# Mahlkönig E64 WS for Home Assistant
![Python](https://img.shields.io/badge/Python-3776AB)

[![Open your Home Assistant instance and open a repository inside the Home Assistant Community Store.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=ressl&repository=mahlkoenig-e64-ws&category=integration)
[![GitHub Release](https://badgen.net/github/tag/ressl/mahlkoenig-e64-ws?color=E09F3E&label=release)](https://github.com/ressl/mahlkoenig-e64-ws/releases)
[![HACS Custom](https://badgen.net/badge/HACS/Custom/41BDF5)](https://hacs.xyz/)
[![Home Assistant](https://badgen.net/badge/Home%20Assistant/2025.8%2B/18BCF2)](https://www.home-assistant.io/)
[![Validate](https://github.com/ressl/mahlkoenig-e64-ws/actions/workflows/validate.yml/badge.svg)](https://github.com/ressl/mahlkoenig-e64-ws/actions/workflows/validate.yml)
[![License: MIT](https://badgen.net/badge/License/MIT/purple)](LICENSE)

Connect a **Mahlkönig E64 WS** grinder to Home Assistant to follow grind
events, see the current settings and build a coffee dashboard. The integration
works with stock firmware. You can combine three connection paths.

- **Local monitoring:** use the grinder’s LAN connection for live status, scale readings and local history.
- **Grind-by-Sync:** connect a compatible espresso machine or scale to the local workflow.
- **Sync Cloud:** add account-based features if you use the vendor service.

[Install with HACS](#hacs-recommended) · [Compare connections](#connection-options) · [Dashboard examples](#dashboards--automation-blueprints) · [MARO integration](https://github.com/ressl/maro-model-1)

[Agent guide](https://github.com/ressl/mahlkoenig-e64-ws/blob/main/AGENTS.md) · [Documentation index](https://ressl.github.io/mahlkoenig-e64-ws/llms.txt)

**Versioned** · [Changelog](CHANGELOG.md) · [Releases](https://github.com/ressl/mahlkoenig-e64-ws/releases) · [Checks](https://github.com/ressl/mahlkoenig-e64-ws/actions/workflows/project.yml)

## Read the grinder dashboard

Open the [dashboard preview](docs/images/grinder-cockpit-and-gbs.png). Follow one dose from the grinder overview to the history card and compare the result with a previous grind. The screenshot can be reviewed without a device or cloud login.

![Mahlkönig E64 WS Overview Cockpit and Closed-Loop MARO Grind-by-Sync](docs/images/grinder-cockpit-and-gbs.png)

> **Community Project:** Created and maintained by **Robert Ressl** ([ressl.ch](https://ressl.ch)). Unofficial integration, not affiliated with or supported by Mahlkönig or the Hemro Group. All core features work strictly with unmodified stock firmware.

---

## Connection options

| Capability | 1. Sync Cloud | 2. Local Grind-by-Sync (M2M) | 3. Local On-Grinder HTTPS / WSS + SQLite |
| :--- | :---: | :---: | :---: |
| **100 % Local LAN (Zero Cloud)** | ❌ | ✅ | ✅ |
| **Zeroconf / mDNS Auto-Discovery (`_https._tcp.local.`)** | — | — | ✅ |
| **TLS Certificate Pinning (TOFU) & Fixable Repairs** | Standard HTTPS | LAN HTTP (Xenia M2M) | ✅ |
| **Persistent Live WSS Stream (`ddValueDum` in 0.1 µm, Live Scale, AGSA, State)** | Last grind | — | ✅ (0.5 s active / 5 s idle) |
| **Automatic Motorized Burr Adjustment (Closed-Loop MARO / Generic Scale GbS)** | — | ✅ | GbS Prediction (µm) |
| **Dose, Deviation, Grind Time, Today & Lifetime Counters (`total_grinds`, kg)** | ✅ | — | ✅ (Local SQLite `HsgSqlite.db`) |
| **Burr Health (%), Motor Temp, Active Alerts, Hardware Faults & Wi-Fi RSSI** | ✅ | — | ✅ (250 h wear est., exact alerts, NTC1, RSSI) |
| **Recipes & Portafilters** | Cloud recipes and Sync slot indices | — | Local Slots 1–6 + Taught-In Portafilters |
| **Reboot, ESP Reset & Custom Splash Screen Upload** | — | — | ✅ |
| **Native `event.<device>_grind_event` Automation Entity** | ✅ | ✅ | ✅ (Instant local `grind_completed`) |

---

## Highlights

### 1. Local On-Grinder HTTPS / REST + Persistent WSS Stream + SQLite DB (100 % Local Parity)
- **Zeroconf / mDNS Discovery:** Automatically discovers your E64 WS on the LAN (`_https._tcp.local.`, `grindername=HemroHsg-*`) and guides you straight through TLS certificate verification & Owner login.
- **Strict TLS Certificate Pinning (TOFU) & Fixable Inline Repairs:** Never transmits your Owner password or session cookie over unverified TLS (`ssl=False`). Inspects and pins live certificates on `:443` and `:9997` before sending credentials, and monitors certificate expiry daily (30-day warning).
- **Persistent Real-Time WSS Stream (`wss://<grinder-ip>:9997`):** Keeps a single authenticated WebSocket session open with adaptive polling (**0.5 s** while grinding/portafilter present, configurable **5 s** idle) streaming live burr distance (`ddValueDum` in 0.1 µm), live scale weight (g), grinder state, local GbS state, AGSA motor status, motor NTC1 temperature, cooling fan RPM, overshoot compensation, ESP status, and hardware fault diagnostics.
- **In-Memory Local SQLite Sync (`POST /rest_api/download_database`):** Parses the grinder's checkpointed `HsgSqlite.db` completely in RAM (zero temp files, non-blocking executor) right after every completed grind and periodically — delivering **100 % local** dose weight & deviation, grind time, grind history sparkline & table, today & lifetime counters (`total_grinds`, `successful_grinds`, `total_coffee_ground` kg), local burr usage & health estimate (verified 250 h = 900,000 s formula), local on-grinder recipes (Slots 1–6 + GbS target µm), taught-in portafilters, exact raised/cleared active alerts, GbS grind-size prediction (`EffectiveGrindSizePrediction`), and last load-cell calibration date.
- **Full Stock Local REST Controls:** Local hardware/firmware metadata (`/includeVersionInfo.php`), live Wi-Fi RSSI (dBm via `/rest_api/scan_wifi` matched privately against the grinder's connected network), clean local reboot (`/rest_api/reboot`), stock ESP co-processor reset (`GrinderAction/EspReset`), CSV machine logs export (`/rest_api/download_machine_logs`), and custom display splash-screen upload (`/upload_splash_screen.php`).
- **Optional Opt-In Developer-Mode Control (`enable_local_dev_control`, default OFF):** Strictly opt-in for grinders running a `development` RootFS — exposes direct motorized burr distance control (`number.<device>_target_burr_distance` with **hard 50–1200 µm safety limits**), emergency stop (`StopAgsa`), scale tare (`StartTara`), and `send_dev_wss_action`.

### 2. Local Grind-by-Sync („Xenia“ M2M Server) + MARO Model 1 & Generic Scale Auto-Sync
- Implements the complete local Xenia HTTP protocol polled by the E64 WS every 2 s (`/api/v2/machine`, `/api/v2/mako` incl. `PU_SENS_FLOW_METER_FLOWRATE`, `/api/v2/brewratio`, `/api/v2/scripts/execute`).
- Makes measured extraction time and cup weight available to the E64 WS. The grinder decides whether to adjust the grind setting.
- [MARO Model 1 Auto-Sync](#maro-model-1-auto-sync) uses the shot duration and cup weight from MARO Home. The grinder can stay entirely local.
- For a fully local setup, pair a scale with the [generic scale blueprint](blueprints/automation/mahlkoenig_e64_ws/generic_scale_or_machine_gbs_sync.yaml) or enter the measured time and weight on the Grind-by-Sync card.
- Dedicated HA entities for emulated machine status (`select.gbs_machine_status`), separate sensor & target brew-group temperatures (`number.gbs_machine_temp` / `number.gbs_machine_target_temp`), water tank, and Repair warning if the GbS port cannot be bound.

### 3. Mahlkönig Sync Cloud (`sync.mahlkoenig.com`)
- **Zero-DevTools Auto-Discovery:** Automatically discovers your Store ID and E64 WS (supports both Home/Consumer and Commercial Sync accounts with automatic `device-service` fallback).
- **Complete Telemetry & Cloud Writes:** Seamless Local-first + Cloud fusion (deduplicated by `eventUuid`), paired Sync Scale metrics (yield, shot time, brew ratio, all 4 shot-quality metrics), device settings, firmware update entity, and Cloud Recipe + slot management services.

### 4. Native `EventEntity`, Persisted Controls & Bundled Lovelace Cards
- **`event.<device>_grind_event`:** Native Home Assistant Event entity firing `grind_completed` (from Local DB/WSS **and** Cloud, deduplicated), `gbs_grind`, `gbs_brew_started`, and `gbs_shot_reported`.
- **4 Zero-Dependency Lovelace Custom Cards with Visual `<ha-form>` Editors:** Auto-registered at `/mahlkoenig_e64_ws/mahlkoenig-e64-ws-cards.js` — all 4 cards now work **100 % locally without Cloud** (including local SQLite dial-in history sparkline, local slots 1–6, and taught-in portafilters).

![Mahlkönig E64 WS Dial-In History Sparkline and Cloud Recipes](docs/images/dialin-history-and-recipes.png)

---

## Installation & Setup

### HACS (Recommended)
1. Click the **Open in HACS** badge above (or **HACS → ⋮ → Custom repositories** → `https://github.com/ressl/mahlkoenig-e64-ws`, category **Integration**).
2. Download **Mahlkönig E64 WS** and **restart Home Assistant**.
3. Wait for automatic **Zeroconf discovery** in **Settings → Devices & Services**, or click below:

[![Open your Home Assistant instance and start setting up a new integration.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=mahlkoenig_e64_ws)

### Setting up Grind-by-Sync

1. In Home Assistant, enable **Local Grind-by-Sync**. Enter the **grinder's** IP address or hostname when prompted. If you use local WSS, both connections share its address. A DHCP reservation keeps the grinder's IP stable.
2. Leave the listening address at `0.0.0.0` for all IPv4 interfaces or select a local Home Assistant interface. The grinder contacts port 80 by default.
3. On the E64 WS, open **Connectivity → Machine To Machine → Enable Xenia → Configuration → Edit Host** and enter **Home Assistant's** LAN IP address.
4. Check that **GbS grinder connected** turns on. The listener checks the source IP of each connection. Port forwarding must preserve that address. Forwarded HTTP headers are ignored. Keep the listener on your local network.
5. Grind with a GbS recipe, then **press the rotary dial on the E64 WS** to start the synced shot. See the [Xenia manual, p. 17](https://downloads.mahlkoenig.de/Service/Mahlkoenig_Xenia_Brew_by_Sync_Instruction_Manual_EN.pdf#page=9). With an independent espresso machine, start extraction on that machine too.

**Arm locally** starts the timer in Home Assistant. On [stock firmware V01.16](https://github.com/ressl/mahlkoenig-e64-ws/issues/2#issuecomment-7748823102), the grinder still expects its own dial press. Both starts turn on **GbS shot running**. While the timer runs, the **Grind-by-Sync phase** sensor exposes `start_source` as `grinder` for a request from the E64 WS or `home_assistant` for local arming. A reported result confirms that Home Assistant has the measurement. Check the grinder to see whether it applied an adjustment.

**Upgrading from v1.2.5 or earlier** — If no grinder address is saved, Grind-by-Sync pauses until you enter it under **Settings → System → Repairs** or **Reconfigure → Local Grind-by-Sync**. Other configured connections keep working.

### MARO Model 1 Auto-Sync

Use **Hybrid** in [MARO Model 1](https://github.com/ressl/maro-model-1) for local brew detection and MARO Home shot data. **Cloud only** also works, with no local end-of-brew signal. Neither mode requires a Mahlkönig Sync Cloud account.

Enable **MARO Model 1 Auto-Sync** on the E64 WS and start a Grind-by-Sync shot. A confirmed end of brewing brings the next check forward. An unknown, offline or fault state leaves the normal timer alone. Only a new shot with a valid duration and yield completes the automatic transfer.

The switch shows your preference. The Grind-by-Sync card shows whether MARO can supply a shot. Automations can also read `maro_sync_status` on the grinder's **Grind-by-Sync phase** sensor.

| Card status | `maro_sync_status` | What to do |
| --- | --- | --- |
| Hybrid ready / Cloud ready | `ready_hybrid` / `ready_cloud` | Wait for MARO Home to process the shot. |
| Cloud paused | `maro_cloud_paused` | In the MARO machine cockpit, choose **Enable cloud** when you want to resume. Your saved login stays in place. |
| Cloud unavailable | `maro_cloud_unavailable` | Check the MARO Home connection and account. Sync resumes after a successful MARO refresh. You can still enter the result manually. |
| Local only | `maro_local_only` | Connect MARO Home with **Reconfigure** or use a local scale. |
| MARO not installed / MARO not loaded | `maro_not_installed` / `maro_not_loaded` | Check the MARO integration under **Settings → Devices & services**. |
| Disabled | `disabled` | Enable Grind-by-Sync and the Auto-Sync switch if you want automatic transfers. |

**Firmware 2.2 and 2.2.1** both omit cup weight (`yield_g`) from local data. The live status stream in 2.2.1 needs no extra E64 configuration. Use [MARO Model 1 v2.8.1](https://github.com/ressl/maro-model-1/releases/tag/v2.8.1) or later for reliable handling of unknown machine states.

For local automation, use the [generic scale blueprint](blueprints/automation/mahlkoenig_e64_ws/generic_scale_or_machine_gbs_sync.yaml) with the MARO brewing sensor, last brew duration and a separate scale's final weight in grams. Select the grinder's GbS Shot Running sensor and disable built-in Auto-Sync to avoid reporting a shot twice.

### Reconfiguring & Privacy
- Open **Settings → Devices & Services → Mahlkönig E64 WS → ⋮ → Reconfigure** at any time to enable, update, or disable Sync Cloud, Local Grind-by-Sync, or Local On-Grinder HTTPS/WSS without losing Recorder history.
- **Privacy-Preserving Diagnostics:** **⋮ → Download diagnostics** exports only a strict technical allowlist (zero credentials, emails, SSIDs, BSSIDs, tokens, IDs, names, serial numbers, MACs, IPs, or raw DB/cloud payloads).

---

## Dashboards & Automation Blueprints

- **Dashboards ([`dashboards/`](https://github.com/ressl/mahlkoenig-e64-ws/tree/main/dashboards)):**
  - [`dashboards/mahlkoenig_e64_ws_dashboard.yaml`](dashboards/mahlkoenig_e64_ws_dashboard.yaml) — 3-view dedicated Mahlkönig E64 WS Dashboard
  - [`dashboards/coffee_bar_maro_e64_dashboard.yaml`](dashboards/coffee_bar_maro_e64_dashboard.yaml) — 4-view Combined Espresso Bar Dashboard (**MARO Model 1 + Mahlkönig E64 WS**)
- **Blueprints ([`blueprints/automation/mahlkoenig_e64_ws/`](https://github.com/ressl/mahlkoenig-e64-ws/tree/main/blueprints/automation/mahlkoenig_e64_ws)):**
  - [`maro_model_1_gbs_sync.yaml`](blueprints/automation/mahlkoenig_e64_ws/maro_model_1_gbs_sync.yaml) — Forward MARO Model 1 shots to E64 WS GbS with optional push notifications
  - [`generic_scale_or_machine_gbs_sync.yaml`](blueprints/automation/mahlkoenig_e64_ws/generic_scale_or_machine_gbs_sync.yaml) — Bridge any HA espresso machine or Bluetooth smart scale to E64 WS GbS (100 % local)
  - [`burr_health_and_error_alert.yaml`](blueprints/automation/mahlkoenig_e64_ws/burr_health_and_error_alert.yaml) — Push alerts for burr replacement threshold or active grinder errors (local or Cloud)

---

## Services, events and dashboard cards

### Lovelace Custom Cards
- `custom:mahlkoenig-e64-ws-overview-card` — Micrometer burr dial, live scale/dose, GbS prediction, local/cloud burr health bar, Wi-Fi RSSI, motor temp & 3-path connection pills
- `custom:mahlkoenig-e64-ws-gbs-card` — Interactive Grind-by-Sync control, MARO Auto-Sync status, GbS predicted µm, manual Time/Yield entry, Arm/Abort & recent GbS log
- `custom:mahlkoenig-e64-ws-history-card` — Burr micrometer trend sparkline (µm) & recent grinds table (Local SQLite DB + Sync Cloud)
- `custom:mahlkoenig-e64-ws-recipes-card` — Local on-grinder recipes (Slots 1–6), taught-in portafilters & Mahlkönig Sync Cloud recipes

With multiple grinders, set `entry_id` in each card's editor or YAML to select a
specific Home Assistant config entry. The GbS controls target the grinder named
on the card. They stay disabled while its listener is unavailable.

### Services
| Service | Purpose |
| :--- | :--- |
| `mahlkoenig_e64_ws.report_shot` | Publish measured duration (s) and yield (g) for the grinder to read |
| `mahlkoenig_e64_ws.abort_shot` | Abort active GbS shot (`MA_EXTRACTION_STATUS=2`, skips burr adjustment) |
| `mahlkoenig_e64_ws.arm_shot` | Start the local GbS timer in Home Assistant. Use the E64 WS dial for a synced shot. |
| `mahlkoenig_e64_ws.set_gbs_machine_state` | Mirror espresso machine status (`on`/`off`/`eco`/`testing`/`fault`), temps, tank level & flowrate |
| `mahlkoenig_e64_ws.query_local_wss` | Run a read-only local WSS query (`RequestDriverState`, `RequestDriverConfig`, `RequestNachineInfo`) |
| `mahlkoenig_e64_ws.get_local_database_summary` | Download & parse local `HsgSqlite.db` over LAN (totals, recipes, portafilters, alerts, service events) |
| `mahlkoenig_e64_ws.get_local_machine_logs` | Download & parse local CSV grind & service logs ZIP over LAN |
| `mahlkoenig_e64_ws.reboot` | Cleanly reboot the E64 WS locally via `POST /rest_api/reboot` |
| `mahlkoenig_e64_ws.reset_esp` | Reset the E64 WS ESP Wi-Fi co-processor via stock WSS `GrinderAction/EspReset` |
| `mahlkoenig_e64_ws.upload_splash_screen` | Upload a custom PNG/JPEG splash logo (max 480×360 px) to the grinder display |
| `mahlkoenig_e64_ws.send_dev_wss_action` | Opt-in developer-RootFS WSS `GrinderAction` (with 50–1200 µm hard safety limits) |
| `mahlkoenig_e64_ws.create_cloud_recipe` | Create a new Cloud Recipe in Mahlkönig Sync |
| `mahlkoenig_e64_ws.update_cloud_recipe` | Update an existing Cloud Recipe |
| `mahlkoenig_e64_ws.assign_recipe_slot` | Request a cloud assignment. The service passes the supplied value (1–12) through unchanged. |
| `mahlkoenig_e64_ws.update_recipe_thresholds` | Update shot-quality tolerance thresholds |
| `mahlkoenig_e64_ws.mark_notifications_read` | Mark unread Sync Cloud notifications as read |
| `mahlkoenig_e64_ws.force_refresh` | Trigger an immediate refresh across all enabled paths |

**Reading slots.** The recipes card shows both numbers. For example, **Slot 1 (Sync 0)** means display position 1 and raw Sync index 0, as [observed on an E64 WS](https://github.com/ressl/mahlkoenig-e64-ws/issues/2#issuecomment-7748823102). The `get_recipes` WebSocket response keeps the raw Sync index. Local recipe numbers come directly from the grinder. Only the local **Selected** badge identifies the selected recipe.

**Writing slots.** The display conversion applies only to reads. The numbering expected by `put-many` is unverified. The integration sends the configured grinder's device ID, the supplied slot value and the recipe, adding the store ID when known. Check the grinder display before relying on a change. A successful cloud response alone cannot confirm local selection.

### Events
- **Native Entity:** `event.<device>_grind_event` (`grind_completed`, `gbs_grind`, `gbs_brew_started`, `gbs_shot_reported`)
- **Bus Events:** `mahlkoenig_e64_ws_new_grind`, `mahlkoenig_e64_ws_gbs_grind`, `mahlkoenig_e64_ws_gbs_brew_start`, `mahlkoenig_e64_ws_gbs_shot_reported`

---

## Development & Testing

CI runs the locked test suite with Python 3.13 and 3.14. All three connection
paths use fixtures, so the tests require no grinder or Sync Cloud account.

```bash
uv sync --dev --locked
uv run ruff check custom_components tests
uv run pytest tests/ -v --cov=custom_components/mahlkoenig_e64_ws
node --check custom_components/mahlkoenig_e64_ws/frontend/mahlkoenig-e64-ws-cards.js
```

The browser tests use Node.js 20+ and headless Chrome. Set `CHROME_BIN` to a
Chromium executable if Chrome is not installed in its standard location.

```bash
cd tests/frontend
npm ci --ignore-scripts
npm test
```

---

## Author and licence

Created and maintained by **Robert Ressl** ([ressl.ch](https://ressl.ch) · [@ressl](https://github.com/ressl)).

Licensed under the [MIT License](LICENSE).

## Disclaimer

This is an unofficial community integration and is not affiliated with, endorsed by, or supported by Mahlkönig or the Hemro Group.

## Support the project

If this helped you, [star the repository](https://github.com/ressl/mahlkoenig-e64-ws) to help others find it.
You can also support ongoing work through [GitHub Sponsors](https://github.com/sponsors/ressl)
or [Buy Me a Coffee](https://buymeacoffee.com/ressl). Both are optional.
