/* Mahlkönig E64 WS — Bundled Zero-Dependency Lovelace Custom Cards (v1.0.0)
 * Auto-registered by custom_components/mahlkoenig_e64_ws.
 * Cards:
 *   1. custom:mahlkoenig-e64-ws-overview-card  — Micrometer burr dial, dose, health & 3-path badges
 *   2. custom:mahlkoenig-e64-ws-gbs-card       — Interactive Grind-by-Sync & MARO Auto-Sync control
 *   3. custom:mahlkoenig-e64-ws-history-card   — Grind setting sparkline & recent grinds table
 *   4. custom:mahlkoenig-e64-ws-recipes-card   — Mahlkönig Sync Cloud recipes & grinder slot map
 */

(() => {
  "use strict";

  const DOMAIN = "mahlkoenig_e64_ws";

  const esc = (v) =>
    String(v ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");

  const fmt = (v, digits = 1, suffix = "") => {
    if (v === null || v === undefined || v === "" || Number.isNaN(Number(v))) return "–";
    return `${Number(v).toFixed(digits)}${suffix}`;
  };

  const fmtTime = (iso) => {
    if (!iso) return "–";
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return "–";
    return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  };

  const findEntity = (hass, domain, suffix) => {
    if (!hass || !hass.states) return null;
    const prefix = `${domain}.`;
    for (const [id, st] of Object.entries(hass.states)) {
      if (id.startsWith(prefix) && id.includes(DOMAIN) && id.endsWith(suffix)) {
        return st;
      }
    }
    return null;
  };

  const BASE_STYLES = `
    :host {
      display: block;
      --mk-bg: var(--ha-card-background, var(--card-background-color, #16181d));
      --mk-surface: rgba(255, 255, 255, 0.04);
      --mk-border: rgba(255, 255, 255, 0.09);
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
      background: var(--mk-bg);
      color: var(--mk-text);
      border-radius: var(--ha-card-border-radius, 16px);
      border: 1px solid var(--mk-border);
      padding: 18px;
      overflow: hidden;
      font-family: var(--paper-font-body1_-_font-family, system-ui, sans-serif);
    }
    .hdr {
      display: flex;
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
    .pill.ok { color: #80ed99; border-color: rgba(56,176,0,0.4); background: rgba(56,176,0,0.14); }
    .pill.warn { color: #ffd166; border-color: rgba(244,162,97,0.45); background: rgba(244,162,97,0.15); }
    .pill.err { color: #ff8fa3; border-color: rgba(230,57,70,0.45); background: rgba(230,57,70,0.15); }
    .pill.blue { color: #90e0ef; border-color: rgba(78,168,222,0.45); background: rgba(78,168,222,0.15); }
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
    .btn:hover { background: rgba(255,255,255,0.1); }
    .btn.primary {
      background: var(--mk-accent);
      border-color: var(--mk-accent);
      color: #151515;
    }
    .btn.primary:hover { filter: brightness(1.08); }
    .btn.danger {
      border-color: rgba(230,57,70,0.5);
      color: #ff8fa3;
    }
    .empty {
      padding: 16px;
      text-align: center;
      color: var(--mk-muted);
      font-size: 13px;
    }
  `;

  // ── 1. Overview Hero Card ──────────────────────────────────────────────────
  class MahlkoenigOverviewCard extends HTMLElement {
    constructor() {
      super();
      this.attachShadow({ mode: "open" });
      this._config = {};
      this._overview = null;
      this._lastFetch = 0;
    }

    setConfig(config) {
      this._config = config || {};
      this._render();
    }

    set hass(hass) {
      this._hass = hass;
      const now = Date.now();
      if (!this._overview || now - this._lastFetch > 8000) {
        this._lastFetch = now;
        this._fetch();
      }
      this._render();
    }

    async _fetch() {
      if (!this._hass) return;
      try {
        const msg = { type: `${DOMAIN}/get_overview` };
        if (this._config.entry_id) msg.entry_id = this._config.entry_id;
        this._overview = await this._hass.callWS(msg);
        this._render();
      } catch (_err) {
        // Fallback smoothly to HA state entities
      }
    }

    _buildDialSvg(um) {
      const num = Number(um);
      const hasVal = um !== null && um !== undefined && um !== "" && !Number.isNaN(num);
      const clamped = Math.max(50, Math.min(600, hasVal ? num : 150));
      const ratio = (clamped - 50) / 550;
      const dashTotal = 220;
      const dashOffset = dashTotal * (1 - ratio);
      const label = hasVal ? (Number.isInteger(num) ? `${num}` : num.toFixed(1)) : "–";
      return `
        <svg viewBox="0 0 120 120" width="108" height="108" aria-label="Burr setting micrometer dial">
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
      const o = this._overview;
      const title = this._config.title || o?.device_name || "Mahlkönig E64 WS";
      const paths = o?.paths || {};
      const g = o?.latest_grind || {};
      const h = o?.health || {};
      const s = o?.stats || {};

      const um =
        g.grind_setting_um ??
        findEntity(this._hass, "sensor", "_grind_setting")?.state;
      const dose =
        g.dose_g ?? findEntity(this._hass, "sensor", "_dose_weight")?.state;
      const discHealth =
        h.disc_health ?? findEntity(this._hass, "sensor", "_disc_health")?.state;
      const motorTemp =
        h.motor_temperature ?? findEntity(this._hass, "sensor", "_motor_temperature")?.state;
      const healthPct =
        discHealth !== null && discHealth !== undefined && !Number.isNaN(Number(discHealth))
          ? Math.max(0, Math.min(100, Number(discHealth)))
          : null;
      const healthColor =
        healthPct === null ? "#4ea8de" : healthPct <= (h.burr_warning_threshold ?? 15) ? "#e63946" : healthPct <= 35 ? "#f4a261" : "#38b000";

      const pathBadge = (label, enabled, connected) => {
        if (!enabled) return `<span class="pill">${esc(label)}: off</span>`;
        const cls = connected ? "ok" : "warn";
        return `<span class="pill ${cls}"><span class="dot"></span>${esc(label)}</span>`;
      };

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
              <div class="sub">${esc(o?.model || "E64 WS")} · Last grind ${esc(fmtTime(g.timestamp))}</div>
            </div>
            <div class="pills">
              ${pathBadge("Cloud", paths.cloud_enabled, paths.cloud_connected)}
              ${pathBadge("GbS", paths.gbs_enabled, paths.gbs_connected)}
              ${pathBadge("WSS", paths.local_wss_enabled, paths.local_wss_connected)}
            </div>
          </div>

          <div class="hero">
            <div class="dial-wrap">
              ${this._buildDialSvg(um)}
              <div class="dial-cap">${paths.local_wss_connected ? "Live WSS" : "Last Grind"}</div>
            </div>
            <div class="hero-metrics">
              <div class="tile">
                <div class="k">Dose</div>
                <div class="v">${esc(fmt(dose, 1, " g"))}</div>
                <div class="hint">Target ${esc(fmt(g.dose_target_g, 1, " g"))}</div>
              </div>
              <div class="tile">
                <div class="k">Grind Time</div>
                <div class="v">${esc(fmt(g.grind_time_s, 1, " s"))}</div>
                <div class="hint">${esc(g.recipe_mode || "–")}</div>
              </div>
              <div class="tile">
                <div class="k">Today</div>
                <div class="v">${esc(s.grinds_today ?? 0)}</div>
                <div class="hint">${esc(fmt(s.coffee_ground_today_g ?? 0, 1, " g"))}</div>
              </div>
              <div class="tile">
                <div class="k">Motor Temp</div>
                <div class="v">${esc(fmt(motorTemp, 0, " °C"))}</div>
                <div class="hint">${h.standby_active ? "Standby" : "Active"}</div>
              </div>
            </div>
          </div>

          ${
            healthPct !== null
              ? `<div class="bar-wrap">
                  <div class="bar-hdr">
                    <span>Burr Health (Discs)</span>
                    <span><strong>${healthPct}%</strong> · ${esc(fmt(h.disc_usage_hours, 1, " h"))}</span>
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
  class MahlkoenigGbsCard extends HTMLElement {
    constructor() {
      super();
      this.attachShadow({ mode: "open" });
      this._config = {};
      this._overview = null;
      this._lastFetch = 0;
      this._statusMsg = "";
      this._timeVal = "28.0";
      this._weightVal = "38.0";
    }

    setConfig(config) {
      this._config = config || {};
      this._render();
    }

    set hass(hass) {
      this._hass = hass;
      const now = Date.now();
      if (!this._overview || now - this._lastFetch > 3000) {
        this._lastFetch = now;
        this._fetch();
      }
    }

    async _fetch() {
      if (!this._hass) return;
      try {
        const msg = { type: `${DOMAIN}/get_overview` };
        if (this._config.entry_id) msg.entry_id = this._config.entry_id;
        this._overview = await this._hass.callWS(msg);
        this._render();
      } catch (_err) {
        // Ignore transient WS errors
      }
    }

    async _sendShot(durationS, weightG) {
      if (!this._hass) return;
      try {
        const msg = {
          type: `${DOMAIN}/gbs_report_shot`,
          duration_s: Number(durationS),
          weight_g: Number(weightG),
          aborted: false,
        };
        if (this._config.entry_id) msg.entry_id = this._config.entry_id;
        const res = await this._hass.callWS(msg);
        this._statusMsg = res.in_grinder_range
          ? `Sent ${res.duration_s}s / ${res.weight_g}g — E64 WS adjusting burrs`
          : `Sent ${res.duration_s}s / ${res.weight_g}g (outside 10–80s GbS window)`;
        await this._fetch();
      } catch (err) {
        this._statusMsg = `Error: ${err.message || err}`;
        this._render();
      }
    }

    async _callService(service) {
      if (!this._hass) return;
      const data = {};
      if (this._config.entry_id) data.entry_id = this._config.entry_id;
      await this._hass.callService(DOMAIN, service, data);
      await this._fetch();
    }

    _render() {
      const o = this._overview;
      const paths = o?.paths || {};
      const gbs = o?.gbs || {};
      const phase = gbs.phase || (paths.gbs_enabled ? "idle" : "disabled");
      const maroShot = o?.last_maro_shot;
      const recent = Array.isArray(gbs.recent_shots) ? gbs.recent_shots.slice(0, 5) : [];

      const phaseCls =
        phase === "running"
          ? "warn"
          : phase === "finishing"
          ? "blue"
          : paths.gbs_connected
          ? "ok"
          : "";
      const phaseLabel =
        phase === "running"
          ? "Brewing — Ready for Shot Result"
          : phase === "finishing"
          ? "Sending to E64 WS…"
          : paths.gbs_connected
          ? "Grinder Connected"
          : paths.gbs_server_running
          ? `Listening on :${paths.gbs_port || 80}`
          : "GbS Inactive";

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
            background: rgba(0, 0, 0, 0.28);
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
          .status-msg {
            margin-top: 10px;
            font-size: 12px;
            color: #90e0ef;
          }
          .err-box {
            margin-top: 10px;
            padding: 9px 11px;
            border-radius: 10px;
            background: rgba(230,57,70,0.14);
            border: 1px solid rgba(230,57,70,0.4);
            font-size: 12px;
            color: #ffccd5;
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
              <div class="sub">E64 WS Xenia Bridge · ${esc(gbs.grinder_ip || "Waiting for grinder poll")}</div>
            </div>
            <span class="pill ${phaseCls}"><span class="dot"></span>${esc(phaseLabel)}</span>
          </div>

          ${paths.gbs_server_error ? `<div class="err-box">${esc(paths.gbs_server_error)}</div>` : ""}

          <div class="grid">
            <div class="tile">
              <div class="k">Target Yield</div>
              <div class="v">${esc(fmt(gbs.target_weight_g, 1, " g"))}</div>
              <div class="hint">Filter ${esc(gbs.filter_id || "–")}</div>
            </div>
            <div class="tile">
              <div class="k">Last Sent</div>
              <div class="v">${esc(fmt(gbs.last_reported_time_s, 1, " s"))}</div>
              <div class="hint">${esc(fmt(gbs.last_reported_weight_g, 1, " g"))} (${esc(gbs.last_reported_source || "–")})</div>
            </div>
            <div class="tile">
              <div class="k">MARO Auto-Sync</div>
              <div class="v">${o?.maro_auto_sync ? "ON" : "OFF"}</div>
              <div class="hint">Closed-loop GbS</div>
            </div>
          </div>

          ${
            maroShot
              ? `<div class="maro-box">
                  <div>
                    <strong>Last MARO Model 1 Shot:</strong>
                    ${esc(fmt(maroShot.duration_s, 1, " s"))} · ${esc(fmt(maroShot.yield_g, 1, " g"))}
                    ${maroShot.coffee ? `· ${esc(maroShot.coffee)}` : ""}
                  </div>
                  <button class="btn" id="send-maro">Send MARO Shot</button>
                </div>`
              : ""
          }

          <div class="form-row">
            <div class="field">
              <label for="mk-time">Time (s)</label>
              <input id="mk-time" type="number" step="0.1" min="0" max="600" value="${esc(this._timeVal)}" />
            </div>
            <div class="field">
              <label for="mk-weight">Yield (g)</label>
              <input id="mk-weight" type="number" step="0.1" min="0" max="500" value="${esc(this._weightVal)}" />
            </div>
            <button class="btn primary" id="send-btn">Send to E64 WS</button>
            <button class="btn" id="arm-btn">Arm</button>
            <button class="btn danger" id="abort-btn">Abort</button>
          </div>

          ${this._statusMsg ? `<div class="status-msg">${esc(this._statusMsg)}</div>` : ""}

          ${
            recent.length
              ? `<div class="log">
                  ${recent
                    .map(
                      (r) => `
                    <div class="log-row">
                      <span>${esc(fmtTime(r.reported_at))} · <strong>${esc(fmt(r.duration_s, 1, "s"))}</strong> / ${esc(fmt(r.weight_g, 1, "g"))}</span>
                      <span class="sub">${esc(r.source)} · ${r.aborted ? "aborted" : r.in_grinder_range ? "adjusted" : "out of range"}</span>
                    </div>`
                    )
                    .join("")}
                </div>`
              : ""
          }
        </ha-card>
      `;

      const timeEl = this.shadowRoot.getElementById("mk-time");
      const weightEl = this.shadowRoot.getElementById("mk-weight");
      if (timeEl) timeEl.addEventListener("input", (e) => { this._timeVal = e.target.value; });
      if (weightEl) weightEl.addEventListener("input", (e) => { this._weightVal = e.target.value; });
      this.shadowRoot.getElementById("send-btn")?.addEventListener("click", () => {
        this._sendShot(this._timeVal, this._weightVal);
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
    }

    getCardSize() {
      return 5;
    }
  }

  // ── 3. Grind History & Micrometer Trend Card ───────────────────────────────
  class MahlkoenigHistoryCard extends HTMLElement {
    constructor() {
      super();
      this.attachShadow({ mode: "open" });
      this._config = {};
      this._items = [];
      this._lastFetch = 0;
    }

    setConfig(config) {
      this._config = config || {};
      this._render();
    }

    set hass(hass) {
      this._hass = hass;
      const now = Date.now();
      if (now - this._lastFetch > 15000) {
        this._lastFetch = now;
        this._fetch();
      }
    }

    async _fetch() {
      if (!this._hass) return;
      try {
        const msg = {
          type: `${DOMAIN}/get_grind_history`,
          limit: this._config.limit || 15,
        };
        if (this._config.entry_id) msg.entry_id = this._config.entry_id;
        const res = await this._hass.callWS(msg);
        this._items = Array.isArray(res.items) ? res.items : [];
        this._render();
      } catch (_err) {
        // Ignore
      }
    }

    _sparkline(items) {
      const pts = items
        .slice()
        .reverse()
        .map((x) => x.grind_setting_um)
        .filter((v) => typeof v === "number");
      if (pts.length < 2) return "";
      const min = Math.min(...pts) - 5;
      const max = Math.max(...pts) + 5;
      const span = Math.max(1, max - min);
      const w = 360;
      const h = 68;
      const coords = pts
        .map((v, i) => {
          const x = (i / (pts.length - 1)) * (w - 16) + 8;
          const y = h - 10 - ((v - min) / span) * (h - 20);
          return `${x.toFixed(1)},${y.toFixed(1)}`;
        })
        .join(" ");
      return `
        <svg viewBox="0 0 ${w} ${h}" width="100%" height="${h}" style="margin-bottom:10px;display:block">
          <polyline fill="none" stroke="#e09f3e" stroke-width="2.5" stroke-linejoin="round" stroke-linecap="round" points="${coords}" />
        </svg>
      `;
    }

    _render() {
      const rows = this._items.slice(0, this._config.limit || 12);
      this.shadowRoot.innerHTML = `
        <style>
          ${BASE_STYLES}
          table { width: 100%; border-collapse: collapse; font-size: 12px; }
          th { text-align: left; color: var(--mk-muted); font-weight: 600; padding: 6px 4px; border-bottom: 1px solid var(--mk-border); }
          td { padding: 7px 4px; border-bottom: 1px solid rgba(255,255,255,0.05); }
          .num { text-align: right; font-variant-numeric: tabular-nums; }
        </style>
        <ha-card>
          <div class="hdr">
            <div>
              <div class="title">📈 ${esc(this._config.title || "Grind & Dial-In History")}</div>
              <div class="sub">Burr micrometer trend (µm) & Sync Cloud grinds</div>
            </div>
            <span class="pill">${rows.length} grinds</span>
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
                        <td>${esc(fmtTime(r.timestamp))}</td>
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
              : `<div class="empty">No Sync Cloud grinds recorded yet.</div>`
          }
        </ha-card>
      `;
    }

    getCardSize() {
      return 5;
    }
  }

  // ── 4. Cloud Recipes & Grinder Slots Card ──────────────────────────────────
  class MahlkoenigRecipesCard extends HTMLElement {
    constructor() {
      super();
      this.attachShadow({ mode: "open" });
      this._config = {};
      this._data = { recipes: [], slots: [] };
      this._lastFetch = 0;
    }

    setConfig(config) {
      this._config = config || {};
      this._render();
    }

    set hass(hass) {
      this._hass = hass;
      const now = Date.now();
      if (now - this._lastFetch > 30000) {
        this._lastFetch = now;
        this._fetch();
      }
    }

    async _fetch() {
      if (!this._hass) return;
      try {
        const msg = { type: `${DOMAIN}/get_recipes` };
        if (this._config.entry_id) msg.entry_id = this._config.entry_id;
        this._data = await this._hass.callWS(msg);
        this._render();
      } catch (_err) {
        // Ignore
      }
    }

    _render() {
      const recipes = Array.isArray(this._data.recipes) ? this._data.recipes : [];
      const slots = Array.isArray(this._data.slots) ? this._data.slots : [];
      const slotMap = new Map(slots.map((s) => [s.cloud_recipe_id, s.slot]));

      this.shadowRoot.innerHTML = `
        <style>
          ${BASE_STYLES}
          .rec-list { display: flex; flex-direction: column; gap: 8px; }
          .rec {
            display: flex;
            justify-content: space-between;
            align-items: center;
            gap: 10px;
            padding: 10px 12px;
            border-radius: 11px;
            background: var(--mk-surface);
            border: 1px solid var(--mk-border);
          }
          .rec-name { font-weight: 700; font-size: 13px; }
          .rec-meta { font-size: 11px; color: var(--mk-muted); margin-top: 2px; }
        </style>
        <ha-card>
          <div class="hdr">
            <div>
              <div class="title">☕ ${esc(this._config.title || "Mahlkönig Sync Recipes")}</div>
              <div class="sub">${recipes.length} Cloud Recipes · ${slots.length} Grinder Slots</div>
            </div>
          </div>
          ${
            recipes.length
              ? `<div class="rec-list">
                  ${recipes
                    .slice(0, 12)
                    .map((r) => {
                      const slot = slotMap.get(r.cloud_recipe_id);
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
                            ${slot ? `<span class="pill ok">Slot ${esc(slot)}</span>` : `<span class="pill">${esc(r.mode || "Cloud")}</span>`}
                          </div>
                        </div>`;
                    })
                    .join("")}
                </div>`
              : `<div class="empty">No Cloud Recipes loaded yet.</div>`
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
