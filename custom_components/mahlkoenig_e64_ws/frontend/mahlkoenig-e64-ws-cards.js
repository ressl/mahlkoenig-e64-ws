/* Mahlkönig E64 WS — Bundled Zero-Dependency Lovelace Custom Cards (v1.2.7)
 * Auto-registered by custom_components/mahlkoenig_e64_ws.
 * Cards (each with visual Home Assistant <ha-form> config editor & live preview):
 *   1. custom:mahlkoenig-e64-ws-overview-card  — Micrometer burr dial, dose, health & 3-path badges
 *   2. custom:mahlkoenig-e64-ws-gbs-card       — Interactive Grind-by-Sync & MARO Auto-Sync control
 *   3. custom:mahlkoenig-e64-ws-history-card   — Grind setting sparkline & local/cloud grinds table
 *   4. custom:mahlkoenig-e64-ws-recipes-card   — Local on-grinder recipes, portafilters & Cloud recipes
 */

(() => {
  "use strict";

  const DOMAIN = "mahlkoenig_e64_ws";
  const VERSION = "1.2.7";

  const TRACKED_TRANSLATION_KEYS = new Set([
    "grind_setting",
    "grind_setting_live",
    "live_scale_weight",
    "live_grinder_state",
    "portafilter_weight",
    "gbs_predicted_grind_size",
    "agsa_status",
    "dose_weight",
    "last_grind",
    "disc_health",
    "motor_temperature",
    "grinds_today",
    "total_grinds",
    "total_coffee_ground",
    "active_errors",
    "hardware_fault",
    "gbs_phase",
    "gbs_last_reported_time",
    "gbs_grinder_connected",
    "gbs_shot_running",
    "local_wss_connected",
    "local_wss_stream_active",
    "cloud_connected",
    "maro_auto_sync",
    "local_recipes_count",
    "cloud_recipes_count",
  ]);

  const esc = (v) =>
    String(v ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");

  const fmt = (v, digits = 1, suffix = "") => {
    if (v === null || v === undefined || v === "" || !Number.isFinite(Number(v))) return "–";
    return `${Number(v).toFixed(digits)}${suffix}`;
  };

  const fmtTime = (iso) => {
    if (!iso) return "–";
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return "–";
    return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  };

  const TRACKED_ENTITY_ID =
    /^(?:sensor|binary_sensor|switch)\.(?:[a-z0-9_]+_)?(?:mahlkonig|mahlkoenig)_e64_ws_(?:grind_setting|grind_setting_live_wss|live_scale_weight|grinder_state_live_wss|dose_weight|last_grind|burr_health|motor_temperature|grinds_today|grind_by_sync_phase|gbs_grinder_connected|gbs_shot_running|local_wss_connected|sync_cloud_connected|maro_model_1_auto_sync|cloud_recipes)$/;

  const findEntityByKey = (hass, entryId, translationKey, fallbackSuffix) => {
    if (!hass?.states || !entryId) return null;
    for (const [id, meta] of Object.entries(hass.entities || {})) {
      if (meta?.platform !== DOMAIN || meta.config_entry_id !== entryId) continue;
      if (meta.translation_key === translationKey || (!meta.translation_key && id.endsWith(fallbackSuffix))) {
        return hass.states[id] || null;
      }
    }
    return null;
  };

  const BASE_STYLES = `
    :host {
      display: block;
      --mk-bg: var(--ha-card-background, var(--card-background-color, #16181d));
      --mk-surface: color-mix(in srgb, var(--mk-text) 4%, transparent);
      --mk-border: color-mix(in srgb, var(--mk-text) 15%, transparent);
      --mk-text: var(--primary-text-color, #f1f3f5);
      --mk-muted: var(--secondary-text-color, #9aa4b2);
      --mk-accent: #e09f3e;
      --mk-accent-soft: rgba(224, 159, 62, 0.16);
      --mk-ok: #38b000;
      --mk-warn: #f4a261;
      --mk-err: #e63946;
      --mk-blue: #4ea8de;
    }
    ha-card {
      display: block;
      background: var(--mk-bg);
      color: var(--mk-text);
      border-radius: var(--ha-card-border-radius, 16px);
      border: 1px solid var(--mk-border);
      padding: 18px;
      overflow: hidden;
      overflow-wrap: anywhere;
      font-family: var(--paper-font-body1_-_font-family, system-ui, sans-serif);
    }
    .hdr {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 10px;
      margin-bottom: 14px;
    }
    .title {
      font-size: 16px;
      font-weight: 700;
      letter-spacing: 0.2px;
      display: flex;
      align-items: center;
      gap: 8px;
    }
    .sub {
      font-size: 12px;
      color: var(--mk-muted);
    }
    .pills {
      display: flex;
      flex-wrap: wrap;
      gap: 6px;
    }
    .pill {
      font-size: 11px;
      font-weight: 600;
      padding: 3px 9px;
      border-radius: 999px;
      border: 1px solid var(--mk-border);
      background: var(--mk-surface);
      color: var(--mk-muted);
      display: inline-flex;
      align-items: center;
      gap: 5px;
    }
    .pill.ok { color: color-mix(in srgb, var(--mk-text) 62%, #38b000); border-color: rgba(56,176,0,0.4); background: rgba(56,176,0,0.14); }
    .pill.warn { color: color-mix(in srgb, var(--mk-text) 62%, #f4a261); border-color: rgba(244,162,97,0.45); background: rgba(244,162,97,0.15); }
    .pill.err { color: color-mix(in srgb, var(--mk-text) 62%, #e63946); border-color: rgba(230,57,70,0.45); background: rgba(230,57,70,0.15); }
    .pill.blue { color: color-mix(in srgb, var(--mk-text) 62%, #4ea8de); border-color: rgba(78,168,222,0.45); background: rgba(78,168,222,0.15); }
    .dot {
      width: 7px;
      height: 7px;
      border-radius: 50%;
      background: currentColor;
      display: inline-block;
    }
    .grid {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(115px, 1fr));
      gap: 10px;
    }
    .tile {
      background: var(--mk-surface);
      border: 1px solid var(--mk-border);
      border-radius: 12px;
      padding: 11px 12px;
    }
    .tile .k {
      font-size: 11px;
      color: var(--mk-muted);
      margin-bottom: 4px;
      text-transform: uppercase;
      letter-spacing: 0.4px;
    }
    .tile .v {
      font-size: 20px;
      font-weight: 700;
      line-height: 1.15;
    }
    .tile .hint {
      font-size: 11px;
      color: var(--mk-muted);
      margin-top: 3px;
    }
    .btn {
      cursor: pointer;
      border: 1px solid var(--mk-border);
      background: var(--mk-surface);
      color: var(--mk-text);
      padding: 8px 13px;
      border-radius: 10px;
      font-size: 12px;
      font-weight: 600;
      transition: background 0.15s ease, border-color 0.15s ease;
    }
    .btn:disabled { cursor: not-allowed; opacity: 0.55; }
    .btn:focus-visible, input:focus-visible {
      outline: 3px solid var(--primary-color, var(--mk-accent));
      outline-offset: 3px;
    }
    .btn:enabled:hover { background: rgba(255,255,255,0.1); }
    .btn.primary {
      background: var(--mk-accent);
      border-color: var(--mk-accent);
      color: #151515;
    }
    .btn.primary:hover { filter: brightness(1.08); }
    .btn.danger {
      border-color: rgba(230,57,70,0.5);
      color: color-mix(in srgb, var(--mk-text) 62%, #e63946);
    }
    .empty {
      padding: 16px;
      text-align: center;
      color: var(--mk-muted);
      font-size: 13px;
    }
  `;

  // ── Shared Visual <ha-form> Card Config Editor ─────────────────────────────
  class MahlkoenigCardEditor extends HTMLElement {
    constructor() {
      super();
      this.attachShadow({ mode: "open" });
      this._config = {};
      this._hass = null;
      this._form = null;
    }

    connectedCallback() {
      this._ensureForm();
      if (!customElements.get("ha-form")) {
        try {
          customElements.get("hui-button-card")?.getConfigElement?.();
        } catch (_err) {
          // Best-effort preload of HA's lazy ha-form chunk
        }
      }
    }

    setConfig(config) {
      this._config = { ...(config || {}) };
      this._ensureForm();
      this._syncForm();
    }

    set hass(hass) {
      this._hass = hass;
      if (this._form) this._form.hass = hass;
    }

    _schemaForCard() {
      const cardType = String(this._config.type || "");
      const schema = [
        { name: "title", selector: { text: {} } },
        { name: "entry_id", selector: { text: {} } },
      ];
      if (cardType.includes("history")) {
        schema.push({
          name: "limit",
          selector: { number: { min: 5, max: 30, mode: "box" } },
        });
      }
      return schema;
    }

    _computeLabel(schema) {
      const labels = {
        title: "Card title (optional)",
        entry_id: "Config Entry ID (optional, for multiple grinders)",
        limit: "Number of recent grinds to display (5–30)",
      };
      return labels[schema.name] || schema.name;
    }

    _ensureForm() {
      if (this._form || !this.shadowRoot) return;
      this.shadowRoot.innerHTML = `
        <style>
          .wrap { padding: 4px 0; }
          .hint { font-size: 12px; color: var(--secondary-text-color, #9aa4b2); margin-top: 8px; }
        </style>
        <div class="wrap">
          <ha-form></ha-form>
          <div class="hint">Mahlkönig E64 WS Lovelace Cards v${VERSION} — leave optional fields blank for automatic detection.</div>
        </div>
      `;
      const form = this.shadowRoot.querySelector("ha-form");
      if (!form) return;
      this._form = form;
      form.computeLabel = (s) => this._computeLabel(s);
      form.addEventListener("value-changed", (ev) => {
        const next = { ...this._config, ...(ev.detail?.value || {}) };
        if (!next.title) delete next.title;
        if (!next.entry_id) delete next.entry_id;
        this._config = next;
        this.dispatchEvent(
          new CustomEvent("config-changed", {
            detail: { config: next },
            bubbles: true,
            composed: true,
          })
        );
      });
    }

    _syncForm() {
      if (!this._form) return;
      this._form.hass = this._hass;
      this._form.schema = this._schemaForCard();
      this._form.data = {
        title: this._config.title || "",
        entry_id: this._config.entry_id || "",
        ...(this._config.limit !== undefined ? { limit: this._config.limit } : {}),
      };
    }
  }

  if (!customElements.get("mahlkoenig-e64-ws-card-editor")) {
    customElements.define("mahlkoenig-e64-ws-card-editor", MahlkoenigCardEditor);
  }

  // ── Shared Entity-Stamp-Driven Base Class ──────────────────────────────────
  class MahlkoenigBaseCard extends HTMLElement {
    constructor(minRefreshMs = 60000, command = "get_overview") {
      super();
      this.attachShadow({ mode: "open" });
      this._config = {};
      this._hass = null;
      this._lastEntityStamp = "";
      this._trackedEntityIds = null;
      this._trackedEntitiesRef = null;
      this._lastFetch = 0;
      this._fetchTimer = null;
      this._minRefreshMs = minRefreshMs;
      this._command = command;
      this._requestId = 0;
      this._data = {};
      this._unavailable = false;
    }

    disconnectedCallback() {
      if (this._fetchTimer) {
        clearTimeout(this._fetchTimer);
        this._fetchTimer = null;
      }
    }

    _scheduleFetch(immediate = false) {
      if (immediate) {
        if (this._fetchTimer) {
          clearTimeout(this._fetchTimer);
          this._fetchTimer = null;
        }
        this._lastFetch = Date.now();
        this._fetch();
        return;
      }
      if (this._fetchTimer) return;
      this._fetchTimer = setTimeout(() => {
        this._fetchTimer = null;
        this._lastFetch = Date.now();
        this._fetch();
      }, 250);
    }

    static getConfigElement() {
      return document.createElement("mahlkoenig-e64-ws-card-editor");
    }

    setConfig(config) {
      const prevEntry = this._config.entry_id;
      const prevLimit = this._config.limit;
      this._config = config || {};
      const changedEntry = this._config.entry_id !== prevEntry;
      if (changedEntry) {
        this._data = {};
        this._unavailable = false;
        this._statusMsg = "";
      }
      this._render();
      if (this._hass && (changedEntry || this._config.limit !== prevLimit)) {
        this._scheduleFetch(true);
      }
    }

    _tracksEntity(id, meta) {
      if (!meta) return TRACKED_ENTITY_ID.test(id);
      return meta.platform === DOMAIN &&
        (!meta.translation_key || TRACKED_TRANSLATION_KEYS.has(meta.translation_key));
    }

    _getEntityStamp(hass) {
      if (!hass?.states) return "";
      const entitiesMap = hass.entities;
      let keys;
      if (entitiesMap && Object.keys(entitiesMap).length) {
        if (this._trackedEntitiesRef !== entitiesMap || !this._trackedEntityIds) {
          this._trackedEntitiesRef = entitiesMap;
          this._trackedEntityIds = Object.keys(entitiesMap).filter((id) =>
            this._tracksEntity(id, entitiesMap[id])
          );
        }
        keys = this._trackedEntityIds;
      } else {
        keys = Object.keys(hass.states).filter((id) => this._tracksEntity(id));
      }
      return keys.map((k) => `${k}:${hass.states[k]?.state}:${hass.states[k]?.last_updated}`).join("|");
    }

    set hass(hass) {
      const first = !this._hass;
      this._hass = hass;
      const stamp = this._getEntityStamp(hass);
      const now = Date.now();
      if (
        first ||
        stamp !== this._lastEntityStamp ||
        now - this._lastFetch > this._minRefreshMs
      ) {
        this._lastEntityStamp = stamp;
        this._scheduleFetch(first);
      } else {
        this._onHassTick();
      }
    }

    _onHassTick() {
      // Optional lightweight re-render hook
    }

    async _fetch() {
      if (!this._hass) return;
      const requestId = ++this._requestId;
      const msg = { type: `${DOMAIN}/${this._command}` };
      if (this._config.entry_id) msg.entry_id = this._config.entry_id;
      if (this._command === "get_grind_history") msg.limit = this._config.limit || 12;
      try {
        const data = await this._hass.callWS(msg);
        // A slower response for a previous grinder must not replace this one.
        if (requestId !== this._requestId) return;
        this._data = data;
        this._unavailable = false;
      } catch (_err) {
        if (requestId !== this._requestId) return;
        this._data = {};
        this._unavailable = true;
      }
      this._render();
    }
  }

  // ── 1. Overview Hero Card ──────────────────────────────────────────────────
  class MahlkoenigOverviewCard extends MahlkoenigBaseCard {
    static getStubConfig() {
      return { title: "Mahlkönig E64 WS" };
    }

    _buildDialSvg(um) {
      const num = Number(um);
      const hasVal = um !== null && um !== undefined && um !== "" && !Number.isNaN(num);
      const clamped = Math.max(0, Math.min(350, hasVal ? num : 100));
      const ratio = clamped / 350;
      const dashTotal = 220;
      const dashOffset = dashTotal * (1 - ratio);
      const label = hasVal ? (Number.isInteger(num) ? `${num}` : num.toFixed(1)) : "–";
      return `
        <svg viewBox="0 0 120 120" width="110" height="110" aria-label="Burr setting micrometer dial">
          <circle cx="60" cy="60" r="46" fill="none" stroke="rgba(255,255,255,0.08)" stroke-width="9"
                  stroke-dasharray="220 300" stroke-linecap="round" transform="rotate(140 60 60)"/>
          <circle cx="60" cy="60" r="46" fill="none" stroke="#e09f3e" stroke-width="9"
                  stroke-dasharray="220 300" stroke-dashoffset="${dashOffset.toFixed(1)}"
                  stroke-linecap="round" transform="rotate(140 60 60)"/>
          <text x="60" y="57" text-anchor="middle" fill="currentColor" font-size="23" font-weight="800">${esc(label)}</text>
          <text x="60" y="75" text-anchor="middle" fill="#9aa4b2" font-size="11" font-weight="600">µm</text>
        </svg>
      `;
    }

    _render() {
      const o = this._data;
      const title = this._config.title || o.device_name || "Mahlkönig E64 WS";
      const paths = o.paths || {};
      const lw = o.local_wss || {};
      const g = o.latest_grind || {};
      const h = o.health || {};
      const s = o.stats || {};
      const state = (key, suffix) => findEntityByKey(this._hass, o.entry_id, key, suffix)?.state;
      const um = g.grind_setting_um ?? state("grind_setting", "_grind_setting");
      const dose = g.dose_g ?? state("dose_weight", "_dose_weight");
      const discHealth = h.disc_health ?? state("disc_health", "_burr_health");
      const motorTemp = h.motor_temperature ?? state("motor_temperature", "_motor_temperature");
      const liveScale = lw.live_scale_weight_g ?? state("live_scale_weight", "_live_scale_weight");
      const liveState = lw.grind_state ?? state("live_grinder_state", "_grinder_state_live_wss");
      const faults = Array.isArray(h.hardware_faults) ? h.hardware_faults : [];
      const healthPct =
        discHealth !== null && discHealth !== undefined && !Number.isNaN(Number(discHealth))
          ? Math.max(0, Math.min(100, Number(discHealth)))
          : null;
      const healthColor =
        healthPct === null
          ? "#4ea8de"
          : healthPct <= (h.burr_warning_threshold ?? 15)
          ? "#e63946"
          : healthPct <= 35
          ? "#f4a261"
          : "#38b000";

      const pathBadge = (label, enabled, connected) => {
        if (!enabled) return `<span class="pill">${esc(label)}: off</span>`;
        const cls = connected ? "ok" : "warn";
        return `<span class="pill ${cls}"><span class="dot"></span>${esc(label)}</span>`;
      };

      const wssLabel = paths.local_wss_stream_active
        ? "WSS Live"
        : paths.local_db_synced
        ? "LAN DB"
        : "WSS";
      const dialCap = paths.local_wss_connected && paths.local_wss_live_um != null
        ? lw.gbs_predicted_um != null
          ? `Live · Pred ${fmt(lw.gbs_predicted_um, 1, " µm")}`
          : "Live WSS"
        : this._unavailable ? "Grinder unavailable" : "Last Grind";
      const totalHint =
        s.total_grinds != null
          ? `${s.total_grinds} total${s.total_coffee_ground_kg != null ? ` · ${fmt(s.total_coffee_ground_kg, 2, " kg")}` : ""}`
          : fmt(s.coffee_ground_today_g, 1, " g");

      this.shadowRoot.innerHTML = `
        <style>
          ${BASE_STYLES}
          .hero {
            display: flex;
            align-items: center;
            gap: 16px;
            margin-bottom: 14px;
            flex-wrap: wrap;
          }
          .dial-wrap { flex: 0 0 auto; display: flex; flex-direction: column; align-items: center; }
          .dial-cap { font-size: 11px; color: var(--mk-muted); margin-top: -6px; }
          .hero-metrics { flex: 1 1 220px; display: grid; grid-template-columns: repeat(2, minmax(105px, 1fr)); gap: 10px; }
          .bar-wrap { margin-top: 12px; }
          .bar-hdr { display: flex; justify-content: space-between; font-size: 12px; color: var(--mk-muted); margin-bottom: 5px; }
          .bar-track { height: 7px; border-radius: 99px; background: rgba(255,255,255,0.08); overflow: hidden; }
          .bar-fill { height: 100%; border-radius: 99px; transition: width 0.3s ease; }
        </style>
        <ha-card>
          <div class="hdr">
            <div>
              <div class="title">⚙️ ${esc(title)}</div>
              <div class="sub">${esc(o?.model || "E64 WS")}${liveState && liveState !== "unknown" ? ` · ${esc(liveState)}` : ""} · Last grind ${esc(fmtTime(g.timestamp))}</div>
            </div>
            <div class="pills">
              ${pathBadge("Cloud", paths.cloud_enabled, paths.cloud_connected)}
              ${pathBadge("GbS", paths.gbs_enabled, paths.gbs_connected)}
              ${pathBadge(wssLabel, paths.local_wss_enabled, paths.local_wss_connected)}
              ${faults.length ? `<span class="pill err"><span class="dot"></span>Fault (${faults.length})</span>` : ""}
              ${h.active_errors > 0 ? `<span class="pill warn"><span class="dot"></span>Alert (${h.active_errors})</span>` : ""}
            </div>
          </div>

          <div class="hero">
            <div class="dial-wrap">
              ${this._buildDialSvg(um)}
              <div class="dial-cap">${esc(dialCap)}</div>
            </div>
            <div class="hero-metrics">
              <div class="tile">
                <div class="k">Dose</div>
                <div class="v">${esc(fmt(dose, 1, " g"))}</div>
                <div class="hint">${liveScale != null && liveScale !== "unknown" && paths.local_wss_connected ? `Scale ${esc(fmt(liveScale, 1, " g"))}` : `Target ${esc(fmt(g.dose_target_g, 1, " g"))}`}</div>
              </div>
              <div class="tile">
                <div class="k">Grind Time</div>
                <div class="v">${esc(fmt(g.grind_time_s, 1, " s"))}</div>
                <div class="hint">${esc(g.recipe_mode || lw.agsa_status || "–")}</div>
              </div>
              <div class="tile">
                <div class="k">Today</div>
                <div class="v">${esc(s.grinds_today ?? "–")}</div>
                <div class="hint">${esc(totalHint)}</div>
              </div>
              <div class="tile">
                <div class="k">Motor Temp</div>
                <div class="v">${esc(fmt(motorTemp, 1, " °C"))}</div>
                <div class="hint">${h.standby_active ? "Standby" : lw.agsa_status ? `AGSA ${esc(lw.agsa_status)}` : h.standby_active === false ? "Active" : "–"}</div>
              </div>
            </div>
          </div>

          ${
            healthPct !== null
              ? `<div class="bar-wrap">
                  <div class="bar-hdr">
                    <span>Burr Health (${h.disc_health_source === "local_db_estimate" ? "Local Estimate" : "Discs"})</span>
                    <span><strong>${healthPct}%</strong> · ${esc(fmt(h.disc_usage_hours, 2, " h"))}${lw.wifi_rssi_dbm != null ? ` · Wi-Fi ${esc(lw.wifi_rssi_dbm)} dBm` : ""}</span>
                  </div>
                  <div class="bar-track">
                    <div class="bar-fill" style="width:${healthPct}%;background:${healthColor}"></div>
                  </div>
                </div>`
              : ""
          }
        </ha-card>
      `;
    }

    getCardSize() {
      return 4;
    }
  }

  // ── 2. Interactive Local Grind-by-Sync + MARO Auto-Sync Card ───────────────
  const MARO_SYNC_MESSAGES = {
    en: {
      ready_hybrid: ["Hybrid ready"],
      ready_cloud: ["Cloud ready"],
      maro_local_only: [
        "Local only",
        "MARO firmware 2.2 and 2.2.1 do not report shot weight locally. " +
          "Set up Hybrid mode in MARO Model 1 → Reconfigure, or use the local scale blueprint.",
      ],
      maro_cloud_paused: ["Cloud paused", "To resume Auto-Sync, select “Enable cloud” in the MARO machine cockpit."],
      maro_cloud_unavailable: ["Cloud unavailable", "Check the MARO Home connection and account. Auto-Sync resumes after a successful sync."],
      maro_not_loaded: ["MARO not loaded"],
      maro_not_installed: ["MARO not installed"],
      disabled: ["Disabled"],
    },
    de: {
      ready_hybrid: ["Hybrid bereit"],
      ready_cloud: ["Cloud bereit"],
      maro_local_only: [
        "Nur lokal",
        "Mit Firmware 2.2 und 2.2.1 meldet die MARO lokal kein Bezugsgewicht. " +
          "Richte den Hybridmodus unter MARO Model 1 → Neu konfigurieren ein oder nutze die Vorlage für eine lokale Waage.",
      ],
      maro_cloud_paused: ["Cloud pausiert", "Wähle im MARO-Maschinen-Cockpit „Cloud aktivieren“, um Auto-Sync fortzusetzen."],
      maro_cloud_unavailable: ["Cloud nicht erreichbar", "Prüfe die Verbindung zu MARO Home und dein Konto. Nach erfolgreicher Synchronisation läuft Auto-Sync weiter."],
      maro_not_loaded: ["MARO nicht geladen"],
      maro_not_installed: ["MARO nicht installiert"],
      disabled: ["Deaktiviert"],
    },
  };

  class MahlkoenigGbsCard extends MahlkoenigBaseCard {
    constructor() {
      super(15000);
      this._busy = false;
      this._statusMsg = "";
      this._timeVal = "28.0";
      this._weightVal = "38.0";
    }

    static getStubConfig() {
      return { title: "Grind-by-Sync (Local M2M)" };
    }

    _tracksEntity(id, meta) {
      if (meta?.platform === "maro_model_1") {
        return meta.translation_key === "cloud_available" ||
          (!meta.translation_key && id.endsWith("_cloud_available"));
      }
      return super._tracksEntity(id, meta) ||
        (!meta && /^binary_sensor\.(?:[a-z0-9_]+_)?maro_model_1_cloud_available$/.test(id));
    }

    _renderLiveStatus() {
      const o = this._data;
      const status = o.maro_sync_status || o.gbs?.maro_sync_status;
      const language = (this._hass?.language || this._hass?.locale?.language)?.split("-")[0];
      const de = language === "de";
      const { paths = {}, gbs = {} } = o;
      const phase = paths.gbs_enabled ? gbs.phase : "disabled";
      const badge = this.shadowRoot.getElementById("gbs-phase");
      let label;
      if (phase === "running") {
        badge.className = "pill warn";
        if (gbs.start_source === "grinder") {
          label = de ? "Start von der Mühle" : "Grinder requested shot";
        } else if (gbs.start_source === "home_assistant") {
          label = de ? "In Home Assistant vorbereitet" : "Armed in Home Assistant";
        } else {
          label = de ? "GbS-Timer läuft" : "GbS timer running";
        }
      } else if (phase === "finishing") {
        badge.className = "pill blue";
        label = de ? "Ergebnis zum Abruf bereit" : "Result ready for pickup";
      } else {
        badge.className = paths.gbs_connected ? "pill ok" : "pill";
        label = paths.gbs_connected
          ? "Grinder Connected"
          : paths.gbs_server_running
          ? `Listening on :${paths.gbs_port || 80}`
          : this._unavailable ? "Grinder unavailable" : "GbS Inactive";
      }
      this.shadowRoot.getElementById("phase-label").textContent = label;
      this.shadowRoot.getElementById("arm-btn").textContent = de ? "Lokal vorbereiten" : "Arm locally";
      this.shadowRoot.getElementById("arm-help").textContent = de
        ? "Drücke für Grind-by-Sync den Drehknopf an der E64 WS. „Lokal vorbereiten“ startet den Timer in Home Assistant."
        : "Press the E64 WS dial to start a synced shot. “Arm locally” starts the timer in Home Assistant.";

      const messages = MARO_SYNC_MESSAGES[language] || MARO_SYNC_MESSAGES.en;
      const [hint, help] = Object.hasOwn(messages, status) ? messages[status] : ["–"];
      this.shadowRoot.getElementById("maro-switch").textContent = o.maro_auto_sync ? "ON" : "OFF";
      this.shadowRoot.getElementById("maro-hint").textContent = hint;
      const notice = this.shadowRoot.getElementById("maro-help");
      notice.hidden = !o.maro_auto_sync || !help;
      notice.textContent = notice.hidden ? "" : help;
    }

    async _runAction(action) {
      const entryId = this._data.entry_id;
      if (this._busy || !entryId || !this._data.paths?.gbs_enabled || !this._data.paths.gbs_server_running) return;
      this._busy = true;
      try {
        const message = await action(entryId);
        if (this._data.entry_id !== entryId) return;
        this._statusMsg = message;
        await this._fetch();
      } catch (err) {
        if (this._data.entry_id !== entryId) return;
        this._statusMsg = err?.message || "Could not send the request.";
        this._render();
      } finally {
        this._busy = false;
      }
    }

    async _sendShot(durationS, weightG) {
      if (!Number.isFinite(durationS) || durationS < 0 || durationS > 600 ||
          !Number.isFinite(weightG) || weightG < 0 || weightG > 500) {
        this._statusMsg = "Enter a time from 0 to 600 s and a yield from 0 to 500 g.";
        this._render();
        return;
      }
      await this._runAction(async (entry_id) => {
        const res = await this._hass.callWS({
          type: `${DOMAIN}/gbs_report_shot`,
          entry_id,
          duration_s: durationS,
          weight_g: weightG,
          aborted: false,
        });
        const result = `Reported ${res.duration_s} s / ${res.weight_g} g`;
        return res.in_grinder_range ? result : `${result} (outside the GbS time range)`;
      });
    }

    async _callService(service) {
      await this._runAction(async (entry_id) => {
        await this._hass.callService(DOMAIN, service, { entry_id });
        return service === "arm_shot" ? "" : "Shot aborted.";
      });
    }

    _render() {
      const o = this._data;
      const canSend = Boolean(o.entry_id && o.paths?.gbs_enabled && o.paths.gbs_server_running);
      const activeId = this.shadowRoot.activeElement?.id;
      if (this._displayedEntry === o.entry_id && canSend &&
          (activeId === "mk-time" || activeId === "mk-weight")) {
        this._deferredRender = true;
        this._renderLiveStatus();
        return;
      }
      this._deferredRender = false;
      if (this._displayedEntry && this._displayedEntry !== o.entry_id) {
        this._timeVal = "28.0";
        this._weightVal = "38.0";
        this._statusMsg = "";
      }
      this._displayedEntry = o.entry_id;
      const disabled = canSend ? "" : "disabled";
      const paths = o?.paths || {};
      const gbs = o?.gbs || {};
      const maroShot = o?.last_maro_shot;
      const prediction = o.local_wss?.gbs_predicted_um;
      const recent = Array.isArray(gbs.recent_shots) ? gbs.recent_shots.slice(0, 5) : [];

      this.shadowRoot.innerHTML = `
        <style>
          ${BASE_STYLES}
          .form-row {
            display: flex;
            flex-wrap: wrap;
            gap: 8px;
            align-items: flex-end;
            margin-top: 12px;
          }
          .field {
            flex: 1 1 95px;
            display: flex;
            flex-direction: column;
            gap: 4px;
          }
          .field label {
            font-size: 11px;
            color: var(--mk-muted);
            text-transform: uppercase;
          }
          .field input {
            background: var(--mk-surface);
            border: 1px solid var(--mk-border);
            color: var(--mk-text);
            border-radius: 9px;
            padding: 8px 10px;
            font-size: 14px;
            font-weight: 600;
            width: 100%;
            box-sizing: border-box;
          }
          .maro-box {
            margin-top: 12px;
            padding: 10px 12px;
            border-radius: 11px;
            background: rgba(78,168,222,0.1);
            border: 1px solid rgba(78,168,222,0.28);
            display: flex;
            justify-content: space-between;
            align-items: center;
            gap: 10px;
            flex-wrap: wrap;
            font-size: 12px;
          }
          #arm-help { margin-top: 8px; line-height: 1.4; }
          .status-msg {
            margin-top: 10px;
            font-size: 12px;
            color: var(--mk-text);
          }
          .err-box {
            margin-top: 10px;
            padding: 9px 11px;
            border-radius: 10px;
            background: rgba(230,57,70,0.14);
            border: 1px solid rgba(230,57,70,0.4);
            font-size: 12px;
            color: var(--mk-text);
          }
          .warn-box {
            margin-top: 10px;
            padding: 9px 11px;
            border-radius: 10px;
            background: rgba(244,162,97,0.14);
            border: 1px solid rgba(244,162,97,0.42);
            font-size: 12px;
            line-height: 1.4;
          }
          .log { margin-top: 12px; display: flex; flex-direction: column; gap: 5px; }
          .log-row {
            display: flex;
            justify-content: space-between;
            font-size: 12px;
            padding: 6px 9px;
            border-radius: 8px;
            background: var(--mk-surface);
          }
        </style>
        <ha-card>
          <div class="hdr">
            <div>
              <div class="title">🔄 ${esc(this._config.title || "Grind-by-Sync (Local M2M)")}</div>
              <div class="sub">${esc(o.device_name || "E64 WS")} · ${esc(gbs.grinder_ip || (canSend ? "Waiting for grinder poll" : "Xenia Bridge"))}</div>
            </div>
            <span id="gbs-phase" aria-live="polite"><span class="dot"></span><span id="phase-label"></span></span>
          </div>

          ${paths.gbs_server_error ? `<div class="err-box" role="alert">${esc(paths.gbs_server_error)}</div>` : ""}
          ${paths.gbs_requires_host ? `<div class="warn-box" role="status">Enter the grinder IP address or hostname in Settings → System → Repairs to resume Grind-by-Sync.</div>` : ""}

          <div class="grid">
            <div class="tile">
              <div class="k">Target Yield</div>
              <div class="v">${esc(fmt(gbs.target_weight_g, 1, " g"))}</div>
              <div class="hint">Filter ${esc(gbs.filter_id || "–")}</div>
              ${prediction != null ? `<div class="hint">Predicted grind ${esc(fmt(prediction, 1, " µm"))}</div>` : ""}
            </div>
            <div class="tile">
              <div class="k">Last Reported</div>
              <div class="v">${esc(fmt(gbs.last_reported_time_s, 1, " s"))}</div>
              <div class="hint">${esc(fmt(gbs.last_reported_weight_g, 1, " g"))} (${esc(gbs.last_reported_source || "–")})</div>
            </div>
            <div class="tile">
              <div class="k">MARO Auto-Sync</div>
              <div class="v" id="maro-switch"></div>
              <div class="hint" id="maro-hint"></div>
            </div>
          </div>

          <div id="maro-help" class="warn-box" role="status" hidden></div>

          ${
            maroShot
              ? `<div class="maro-box">
                  <div>
                    <strong>Last MARO Model 1 Shot:</strong>
                    ${esc(fmt(maroShot.duration_s, 1, " s"))} · ${esc(fmt(maroShot.yield_g, 1, " g"))}
                    ${maroShot.coffee ? `· ${esc(maroShot.coffee)}` : ""}
                  </div>
                  <button class="btn" id="send-maro" ${disabled}>Send MARO Shot</button>
                </div>`
              : ""
          }

          <form class="form-row">
            <div class="field">
              <label for="mk-time">Time (s)</label>
              <input id="mk-time" type="number" step="0.1" min="0" max="600" required ${disabled} value="${esc(this._timeVal)}" />
            </div>
            <div class="field">
              <label for="mk-weight">Yield (g)</label>
              <input id="mk-weight" type="number" step="0.1" min="0" max="500" required ${disabled} value="${esc(this._weightVal)}" />
            </div>
            <button type="submit" class="btn primary" id="send-btn" ${disabled}>Send to E64 WS</button>
            <button type="button" class="btn" id="arm-btn" aria-describedby="arm-help" ${disabled}></button>
            <button type="button" class="btn danger" id="abort-btn" ${disabled}>Abort</button>
          </form>

          <div id="arm-help" class="sub" ${canSend ? "" : "hidden"}></div>
          <div class="status-msg" role="status">${esc(this._statusMsg)}</div>

          ${
            recent.length
              ? `<div class="log">
                  ${recent
                    .map(
                      (r) => `
                    <div class="log-row">
                      <span>${esc(fmtTime(r.reported_at))} · <strong>${esc(fmt(r.duration_s, 1, "s"))}</strong> / ${esc(fmt(r.weight_g, 1, "g"))}</span>
                      <span class="sub">${esc(r.source)} · ${r.aborted ? "aborted" : r.in_grinder_range ? "in range" : "out of range"}</span>
                    </div>`
                    )
                    .join("")}
                </div>`
              : ""
          }
        </ha-card>
      `;

      this._renderLiveStatus();
      const timeEl = this.shadowRoot.getElementById("mk-time");
      const weightEl = this.shadowRoot.getElementById("mk-weight");
      const form = this.shadowRoot.querySelector("form");
      timeEl.addEventListener("input", () => { this._timeVal = timeEl.value; });
      weightEl.addEventListener("input", () => { this._weightVal = weightEl.value; });
      form.addEventListener("focusout", (event) => {
        // Keep the clicked button in the DOM until its click handler runs.
        if (this._deferredRender && !this.shadowRoot.contains(event.relatedTarget)) {
          queueMicrotask(() => { if (this._deferredRender) this._render(); });
        }
      });
      form.addEventListener("submit", (event) => {
        event.preventDefault();
        this.shadowRoot.getElementById("send-btn").focus();
        this._sendShot(timeEl.valueAsNumber, weightEl.valueAsNumber);
      });
      this.shadowRoot.getElementById("arm-btn")?.addEventListener("click", () => {
        this._callService("arm_shot");
      });
      this.shadowRoot.getElementById("abort-btn")?.addEventListener("click", () => {
        this._callService("abort_shot");
      });
      this.shadowRoot.getElementById("send-maro")?.addEventListener("click", () => {
        if (maroShot) this._sendShot(maroShot.duration_s, maroShot.yield_g);
      });
      if (activeId && canSend) {
        this.shadowRoot.getElementById(activeId)?.focus({ preventScroll: true });
      }
    }

    getCardSize() {
      return 5;
    }
  }

  // ── 3. Grind History & Micrometer Trend Card ───────────────────────────────
  class MahlkoenigHistoryCard extends MahlkoenigBaseCard {
    constructor() {
      super(60000, "get_grind_history");
    }

    static getStubConfig() {
      return { title: "Grind & Dial-In History", limit: 12 };
    }

    _sparkline(items) {
      const pts = items
        .slice()
        .reverse()
        .map((x) => x.grind_setting_um)
        .filter((v) => typeof v === "number");
      if (pts.length < 2) return "";
      const rawMin = Math.min(...pts);
      const rawMax = Math.max(...pts);
      const min = Math.floor((rawMin - 4) / 2) * 2;
      const max = Math.ceil((rawMax + 4) / 2) * 2;
      const mid = Math.round((min + max) / 2);
      const span = Math.max(2, max - min);
      const w = 560;
      const h = 96;
      const left = 44;
      const right = 12;
      const top = 12;
      const bottom = 12;
      const plotW = w - left - right;
      const plotH = h - top - bottom;
      const xy = pts.map((v, i) => ({
        x: left + (i / (pts.length - 1)) * plotW,
        y: top + plotH - ((v - min) / span) * plotH,
        v,
      }));
      const coords = xy.map((p) => `${p.x.toFixed(1)},${p.y.toFixed(1)}`).join(" ");
      const areaCoords = `${left},${(top + plotH).toFixed(1)} ${coords} ${(left + plotW).toFixed(1)},${(top + plotH).toFixed(1)}`;
      return `
        <svg viewBox="0 0 ${w} ${h}" width="100%" style="margin-bottom:10px;display:block;height:auto">
          <defs>
            <linearGradient id="mkGrad" x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%" stop-color="#e09f3e" stop-opacity="0.28"/>
              <stop offset="100%" stop-color="#e09f3e" stop-opacity="0.01"/>
            </linearGradient>
          </defs>
          <line x1="${left}" y1="${top}" x2="${w - right}" y2="${top}" stroke="rgba(255,255,255,0.08)" stroke-dasharray="3 3"/>
          <line x1="${left}" y1="${(top + plotH / 2).toFixed(1)}" x2="${w - right}" y2="${(top + plotH / 2).toFixed(1)}" stroke="rgba(255,255,255,0.06)" stroke-dasharray="3 3"/>
          <line x1="${left}" y1="${top + plotH}" x2="${w - right}" y2="${top + plotH}" stroke="rgba(255,255,255,0.08)"/>
          <text x="${left - 6}" y="${top + 4}" text-anchor="end" fill="#9aa4b2" font-size="10">${max}µm</text>
          <text x="${left - 6}" y="${(top + plotH / 2 + 3).toFixed(1)}" text-anchor="end" fill="#9aa4b2" font-size="10">${mid}µm</text>
          <text x="${left - 6}" y="${top + plotH + 3}" text-anchor="end" fill="#9aa4b2" font-size="10">${min}µm</text>
          <polygon fill="url(#mkGrad)" points="${areaCoords}" />
          <polyline fill="none" stroke="#e09f3e" stroke-width="2.6" stroke-linejoin="round" stroke-linecap="round" points="${coords}" />
          ${xy.map((p) => `<circle cx="${p.x.toFixed(1)}" cy="${p.y.toFixed(1)}" r="3.4" fill="#e09f3e" stroke="#16181d" stroke-width="1.2"/>`).join("")}
        </svg>
      `;
    }

    _render() {
      const rows = (this._data.items || []).slice(0, this._config.limit || 12);
      const sourceLabel =
        this._data.source === "local_db"
          ? "Local SQLite DB (100% LAN)"
          : this._data.source === "local_db+cloud"
          ? "Local SQLite DB + Sync Cloud"
          : this._data.source ? "Sync Cloud grinds" : "Grind history";
      this.shadowRoot.innerHTML = `
        <style>
          ${BASE_STYLES}
          table { width: 100%; color: inherit; border-collapse: collapse; font-size: 12px; }
          th { text-align: left; color: var(--mk-muted); font-weight: 600; padding: 6px 4px; border-bottom: 1px solid var(--mk-border); }
          td { padding: 7px 4px; border-bottom: 1px solid rgba(255,255,255,0.05); }
          .num { text-align: right; font-variant-numeric: tabular-nums; }
        </style>
        <ha-card>
          <div class="hdr">
            <div>
              <div class="title">📈 ${esc(this._config.title || "Grind & Dial-In History")}</div>
              <div class="sub">Burr micrometer trend (µm) · ${esc(sourceLabel)}</div>
            </div>
            <span class="pill">${rows.length} ${rows.length === 1 ? "grind" : "grinds"}</span>
          </div>
          ${this._sparkline(rows)}
          ${
            rows.length
              ? `<table>
                  <thead>
                    <tr>
                      <th>Time</th>
                      <th class="num">Burr</th>
                      <th class="num">Dose</th>
                      <th class="num">Grind</th>
                      <th class="num">Yield / Shot</th>
                    </tr>
                  </thead>
                  <tbody>
                    ${rows
                      .map(
                        (r) => `
                      <tr>
                        <td>${esc(r.timestamp ? fmtTime(r.timestamp) : r.grind_id ? `#${r.grind_id}` : "–")}</td>
                        <td class="num"><strong>${esc(r.grind_setting_um ?? "–")} µm</strong></td>
                        <td class="num">${esc(fmt(r.dose_g, 1, " g"))}</td>
                        <td class="num">${esc(fmt(r.grind_time_s, 1, " s"))}</td>
                        <td class="num">${
                          r.yield_g != null
                            ? `${esc(fmt(r.yield_g, 1, "g"))} · ${esc(fmt(r.shot_time_s, 1, "s"))}`
                            : "–"
                        }</td>
                      </tr>`
                      )
                      .join("")}
                  </tbody>
                </table>`
              : `<div class="empty">${this._unavailable ? "Grinder unavailable." : "No grinds recorded yet."}</div>`
          }
        </ha-card>
      `;
    }

    getCardSize() {
      return 5;
    }
  }

  // ── 4. Cloud Recipes & Grinder Slots Card ──────────────────────────────────
  class MahlkoenigRecipesCard extends MahlkoenigBaseCard {
    constructor() {
      super(120000, "get_recipes");
    }

    static getStubConfig() {
      return { title: "Mahlkönig Sync Recipes" };
    }

    _render() {
      const recipes = Array.isArray(this._data.recipes) ? this._data.recipes : [];
      const slots = Array.isArray(this._data.slots) ? this._data.slots : [];
      const localRecipes = Array.isArray(this._data.local_recipes) ? this._data.local_recipes : [];
      const portafilters = Array.isArray(this._data.portafilters) ? this._data.portafilters : [];
      // Only Sync reads are zero-based. Keep local slots and the raw API values intact.
      const slotMap = new Map();
      for (const { cloud_recipe_id: id, slot } of slots) {
        if (id == null || id === "") continue;
        const index = typeof slot === "string" && /^\d+$/.test(slot) ? Number(slot) : slot;
        if (!Number.isSafeInteger(index) || index < 0) continue;
        const key = String(id);
        if (!slotMap.has(key)) slotMap.set(key, new Set());
        slotMap.get(key).add(index);
      }
      const activeLocalCount = localRecipes.filter((r) => r.active).length;

      const subParts = [];
      if (localRecipes.length) subParts.push(`${activeLocalCount}/${localRecipes.length} Local Slots`);
      if (portafilters.length) subParts.push(`${portafilters.length} ${portafilters.length === 1 ? "Portafilter" : "Portafilters"}`);
      if (recipes.length || !localRecipes.length) subParts.push(`${recipes.length} Cloud ${recipes.length === 1 ? "Recipe" : "Recipes"}`);

      this.shadowRoot.innerHTML = `
        <style>
          ${BASE_STYLES}
          .sec-lbl { font-size: 11px; color: var(--mk-muted); text-transform: uppercase; letter-spacing: 0.4px; margin: 10px 0 6px; }
          .rec-list { display: flex; flex-direction: column; gap: 8px; }
          .rec {
            display: flex;
            flex-wrap: wrap;
            justify-content: space-between;
            align-items: center;
            gap: 10px;
            padding: 10px 12px;
            border-radius: 11px;
            background: var(--mk-surface);
            border: 1px solid var(--mk-border);
          }
          .rec > :first-child { flex: 1 1 9rem; min-width: 0; }
          .rec > :last-child { display: flex; flex-wrap: wrap; gap: 4px; }
          .rec.inactive { opacity: 0.55; }
          .rec-name { font-weight: 700; font-size: 13px; }
          .rec-meta { font-size: 11px; color: var(--mk-muted); margin-top: 2px; }
          .pf-row { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 6px; }
        </style>
        <ha-card>
          <div class="hdr">
            <div>
              <div class="title">☕ ${esc(this._config.title || "Mahlkönig E64 WS Recipes")}</div>
              <div class="sub">${esc(subParts.join(" · "))}</div>
            </div>
          </div>
          ${
            localRecipes.length
              ? `<div class="sec-lbl">On-Grinder Slots (Local LAN)</div>
                 <div class="rec-list">
                  ${localRecipes
                    .map((r) => {
                      const target =
                        r.dose_target_g != null
                          ? `Dose ${fmt(r.dose_target_g, 1, "g")}`
                          : r.grind_time_target_s != null
                          ? `Time ${fmt(r.grind_time_target_s, 1, "s")}`
                          : r.mode || "Manual";
                      const badge = r.selected
                        ? `<span class="pill ok">Selected</span>`
                        : r.active
                        ? `<span class="pill blue">${esc(r.mode || "Active")}</span>`
                        : `<span class="pill">Off</span>`;
                      return `
                        <div class="rec ${r.active ? "" : "inactive"}">
                          <div>
                            <div class="rec-name">Slot ${esc(r.slot)} · ${esc(r.type || "Recipe")}</div>
                            <div class="rec-meta">
                              ${esc(target)} · Burr ${esc(r.coarseness_um ?? "–")} µm${r.gbs_target_um != null ? ` (GbS ${esc(r.gbs_target_um)} µm)` : ""} ·
                              Brew ${esc(fmt(r.brew_weight_target_g, 0, "g"))} / ${esc(fmt(r.brew_time_target_s, 0, "s"))}
                            </div>
                          </div>
                          <div>${badge}</div>
                        </div>`;
                    })
                    .join("")}
                 </div>`
              : ""
          }
          ${
            portafilters.length
              ? `<div class="sec-lbl">Taught-In Portafilters</div>
                 <div class="pf-row">
                  ${portafilters
                    .map(
                      (pf) =>
                        `<span class="pill">PF #${esc(pf.portafilter_id)}: <strong>${esc(fmt(pf.weight_g, 1, " g"))}</strong> ±${esc(fmt(pf.tolerance_g, 1, "g"))}${pf.recipe_index ? ` → Slot ${esc(pf.recipe_index)}` : ""}</span>`
                    )
                    .join("")}
                 </div>`
              : ""
          }
          ${
            recipes.length
              ? `${localRecipes.length ? `<div class="sec-lbl">Sync Cloud Recipes</div>` : ""}
                 <div class="rec-list">
                  ${recipes
                    .slice(0, 12)
                    .map((r) => {
                      const indices = slotMap.get(String(r.cloud_recipe_id));
                      return `
                        <div class="rec">
                          <div>
                            <div class="rec-name">${esc(r.name || "Recipe")} ${r.bean ? `· ${esc(r.bean)}` : ""}</div>
                            <div class="rec-meta">
                              Dose ${esc(fmt(r.grind_weight_g, 1, "g"))} ·
                              Burr ${esc(r.coarseness_um ?? "–")} µm ·
                              Target ${esc(fmt(r.brew_weight_g, 1, "g"))} / ${esc(fmt(r.brew_time_s, 1, "s"))}
                            </div>
                          </div>
                          <div>
                            ${indices
                              ? [...indices].sort((a, b) => a - b).map((i) =>
                                  `<span class="pill ok">Slot ${i + 1} (Sync ${i})</span>`
                                ).join(" ")
                              : `<span class="pill">${esc(r.mode || "Cloud")}</span>`}
                          </div>
                        </div>`;
                    })
                    .join("")}
                </div>`
              : localRecipes.length
              ? ""
              : `<div class="empty">${this._unavailable ? "Grinder unavailable." : "No local or Cloud recipes loaded yet."}</div>`
          }
        </ha-card>
      `;
    }

    getCardSize() {
      return 4;
    }
  }

  const defineOnce = (tag, cls, meta) => {
    if (!customElements.get(tag)) customElements.define(tag, cls);
    window.customCards = window.customCards || [];
    if (!window.customCards.some((c) => c.type === tag)) {
      window.customCards.push({ type: tag, preview: true, ...meta });
    }
  };

  defineOnce("mahlkoenig-e64-ws-overview-card", MahlkoenigOverviewCard, {
    name: "Mahlkönig E64 WS Overview",
    description: "Micrometer burr dial, dose, burr health & 3-path connection badges",
  });
  defineOnce("mahlkoenig-e64-ws-gbs-card", MahlkoenigGbsCard, {
    name: "Mahlkönig E64 WS Grind-by-Sync",
    description: "Interactive local Grind-by-Sync (Xenia M2M) & MARO Model 1 Auto-Sync control",
  });
  defineOnce("mahlkoenig-e64-ws-history-card", MahlkoenigHistoryCard, {
    name: "Mahlkönig E64 WS Grind History",
    description: "Burr micrometer sparkline & recent Sync Cloud grinds table",
  });
  defineOnce("mahlkoenig-e64-ws-recipes-card", MahlkoenigRecipesCard, {
    name: "Mahlkönig E64 WS Cloud Recipes",
    description: "Mahlkönig Sync Cloud recipes & grinder slot assignments",
  });
})();
