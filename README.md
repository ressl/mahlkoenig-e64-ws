# Mahlkönig E64 WS for Home Assistant

[![Open your Home Assistant instance and open a repository inside the Home Assistant Community Store.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=ressl&repository=mahlkoenig-e64-ws&category=integration)
[![HACS Custom](https://img.shields.io/badge/HACS-Custom-41BDF5.svg)](https://hacs.xyz/)
[![Home Assistant](https://img.shields.io/badge/Home%20Assistant-2024.12%2B-18BCF2.svg)](https://www.home-assistant.io/)
[![Validate](https://github.com/ressl/mahlkoenig-e64-ws/actions/workflows/validate.yml/badge.svg)](https://github.com/ressl/mahlkoenig-e64-ws/actions/workflows/validate.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-purple.svg)](LICENSE)

Vollständige Home Assistant Custom Integration (HACS) + gebündelte Zero-Dependency Lovelace Cards + Dashboards + Blueprints für die **Mahlkönig E64 WS** Espressomühle — unterstützt **alle drei offiziellen Stock-Firmware-Wege** frei kombinierbar in einer Integration:

1. **Mahlkönig Sync Cloud (`sync.mahlkoenig.com`)**
   - **Auto-Discovery** von Store & Mühle (kein manuelles `storeId`-Suchen im Browser!)
   - **Telemetrie & Diagnose:** Dosisgewicht (g), Abweichung zur Ziel-Dosis, Mahlgrad (µm), Mahldauer (s), letzter Mahlzeitpunkt, Mahlungen & Kaffeemenge heute, Gesamtzähler, **Mahlscheiben-Zustand (`discHealth` % & Laufzeit)**, **Motortemperatur**, Standby, Firmware-Update-Check, aktive Fehler & Benachrichtigungen — plus Sync-Scale-Daten (Ertrag g, Bezugszeit s, Brew-Ratio, Shot-Quality).
   - **Schreiben in der Cloud:** Cloud-Rezepte anlegen/bearbeiten (`create_cloud_recipe`, `update_cloud_recipe`), Rezept-Slots auf der Mühle zuweisen (`assign_recipe_slot`), Qualitäts-Schwellenwerte ändern (`update_recipe_thresholds`), Benachrichtigungen als gelesen markieren.
2. **Lokales Grind-by-Sync („Xenia“-M2M-HTTP-Server im WLAN)** — **inkl. Closed-Loop MARO Model 1 Auto-Sync!**
   - Implementiert das native lokale HTTP-Protokoll der E64 WS (`/api/v2/machine`, `/api/v2/mako`, `/api/v2/brewratio`, `/api/v2/scripts/execute`).
   - Übergibt Bezugszeit & Getränkegewicht lokal an die E64 WS — **die Mühle verstellt ihre Mahlscheiben danach automatisch motorisch!**
   - **Direkte MARO Model 1 Kopplung:** Lauscht optional nativ auf `maro_model_1_new_shot` (aus [ressl/maro-model-1](https://github.com/ressl/maro-model-1)) und füttert jeden MARO-Shot automatisch zurück in die E64 WS!
3. **Lokale On-Grinder HTTPS / WSS Live-Telemetrie (`wss://<E64-IP>:9997`)** *(optional)*
   - Authentifiziert sich regulär über das auf der Mühle gesetzte **Owner-Passwort** (`POST /rest_api/login`) und liest den **Echtzeit-Mahlscheibenabstand (`ddValueDum` in µm)** direkt über LAN ohne Cloud-Verzögerung aus.

> Nicht verbunden mit Mahlkönig oder der Hemro Group. Alle drei Wege arbeiten ausschließlich mit unveränderter Stock-Firmware und dokumentierten/regulären Schnittstellen.

---

## Installation über HACS

[![Open your Home Assistant instance and open a repository inside the Home Assistant Community Store.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=ressl&repository=mahlkoenig-e64-ws&category=integration)

1. Klicke auf den **Open in HACS**-Button oben (oder manuell: **HACS → ⋮ → Benutzerdefinierte Repositories** → `https://github.com/ressl/mahlkoenig-e64-ws`, Kategorie **Integration**).
2. **Mahlkönig E64 WS** herunterladen und Home Assistant neu starten.
3. Integration einrichten (Button unten oder **Einstellungen → Geräte & Dienste → Integration hinzufügen → Mahlkönig E64 WS**):

[![Open your Home Assistant instance and start setting up a new integration.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=mahlkoenig_e64_ws)

4. Gewünschte Verbindungswege anhaken (1, 2 oder alle 3!) und dem Assistenten folgen.

---

## Einrichtung der 3 Verbindungswege

### Weg 1: Mahlkönig Sync Cloud
1. **Sync Cloud** im Setup aktivieren.
2. E-Mail & Passwort deines Mahlkönig-Sync-Kontos eingeben.
3. **Store ID** leer lassen — Store und E64 WS werden automatisch erkannt (bei mehreren Geräten erscheint ein Auswahlmenü).

### Weg 2: Lokales Grind-by-Sync („Xenia“-M2M) + MARO Model 1 Auto-Sync
1. **Lokales Grind-by-Sync** im Setup aktivieren (Standard-Port `80`, MARO Auto-Sync `EIN`).
   - *Hinweis:* Die E64 WS fragt im Xenia-Modus fest Port `80` ab. Läuft Port 80 auf deinem HA-Host bereits (z. B. Nginx/Traefik), wähle in den Optionen einen freien Port (z. B. `8088`) und leite `/api/v2/*` im Reverse Proxy dorthin weiter.
2. An der **Mahlkönig E64 WS** (im selben 2,4-GHz-WLAN):
   - Hauptmenü → **Connectivity → Machine To Machine → Enable Xenia**
   - **Configuration → Edit Host** → lokale IP-Adresse deines Home Assistant eingeben (z. B. `192.168.1.10`).
3. Nach wenigen Sekunden wechselt `binary_sensor.*_gbs_grinder_connected` auf **Verbunden** (die Mühle pollt alle 2 s).
4. **Rezept für GbS aktivieren:** Im Rezept auf der Mühle **Enable GbS** einschalten sowie Ziel-Bezugszeit, Ziel-Ertrag und Start-Mahlgrad festlegen (blaues Kettensymbol).
5. **Closed-Loop mit MARO Model 1:**
   - Mit GbS-Rezept mahlen → sobald die E64 WS *„Press grinder rotary knob to start brewing.“* zeigt, Drehknopf drücken und Shot auf der **MARO Model 1** starten.
   - Nach Ende des Bezugs feuert `maro-model-1` das Event `maro_model_1_new_shot` → `mahlkoenig_e64_ws` meldet Bezugszeit & Gewicht automatisch an die E64 WS → **die E64 WS passt den Mahlgrad motorisch an!**
   - Alternativ kannst du Zeit & Gewicht jederzeit in der Lovelace-Card `custom:mahlkoenig-e64-ws-gbs-card` oder über den Service `mahlkoenig_e64_ws.report_shot` senden.

### Weg 3: Lokale On-Grinder HTTPS / WSS Live-Telemetrie
1. Auf der E64 WS ein reguläres **Owner-Passwort** setzen.
2. Im Setup **Lokales On-Grinder Live-WSS** aktivieren, lokale IP der Mühle (Port `9997`, Rolle `Owner`) und Passwort eintragen.
3. TLS-Zertifikatsprüfung für das werksseitige selbstsignierte Zertifikat der Mühle deaktiviert lassen.

---

## Gebündelte Lovelace Custom Cards & Dashboards

Alle 4 Custom Cards werden beim Start automatisch unter `/mahlkoenig_e64_ws/mahlkoenig-e64-ws-cards.js` registriert (kein manuelles HACS-Frontend-Installieren nötig):

- `custom:mahlkoenig-e64-ws-overview-card` — Mikrometer-Mahlgrad-Anzeige, Dosis vs. Ziel, Mahlscheiben-Zustand, Motortemperatur & Verbindungs-Badges für alle 3 Wege
- `custom:mahlkoenig-e64-ws-gbs-card` — Interaktive Grind-by-Sync-Steuerung, MARO Auto-Sync-Status, letzter MARO-Shot, manuelle Eingabe (Zeit/Gewicht), Arm/Abort & GbS-Protokoll
- `custom:mahlkoenig-e64-ws-history-card` — Mahlgrad-Sparkline (µm) & Tabelle der letzten Mahlungen inkl. Sync-Scale-Ertrag
- `custom:mahlkoenig-e64-ws-recipes-card` — Übersicht aller Mahlkönig Sync Cloud-Rezepte & Slot-Belegung

Fertige Dashboards & Blueprints findest du in:
- `dashboards/mahlkoenig_e64_ws_dashboard.yaml` (reines Mühlen-Dashboard)
- `dashboards/coffee_bar_maro_e64_dashboard.yaml` (**kombiniertes Espresso-Bar-Dashboard für MARO Model 1 + Mahlkönig E64 WS**)
- `blueprints/automation/mahlkoenig_e64_ws/maro_model_1_gbs_sync.yaml`
- `blueprints/automation/mahlkoenig_e64_ws/burr_health_and_error_alert.yaml`

---

## Dienste (Services)

| Service | Funktion |
|---|---|
| `mahlkoenig_e64_ws.report_shot` | Bezugszeit (s) & Gewicht (g) an den lokalen GbS-Server senden (löst Mahlgrad-Nachregelung aus) |
| `mahlkoenig_e64_ws.abort_shot` | Aktiven GbS-Bezug abbrechen (`MA_EXTRACTION_STATUS=2`) |
| `mahlkoenig_e64_ws.arm_shot` | GbS-Zustand manuell auf `ACTIVE SERVING` setzen |
| `mahlkoenig_e64_ws.set_gbs_machine_state` | Status (`on`/`off`/`eco`/`fault`), Temperatur & Wassertank an E64 WS spiegeln |
| `mahlkoenig_e64_ws.create_cloud_recipe` | Neues Cloud-Rezept in Mahlkönig Sync anlegen |
| `mahlkoenig_e64_ws.update_cloud_recipe` | Bestehendes Cloud-Rezept bearbeiten |
| `mahlkoenig_e64_ws.assign_recipe_slot` | Cloud-Rezept einem Slot (1–12) auf der E64 WS zuweisen |
| `mahlkoenig_e64_ws.update_recipe_thresholds` | Qualitäts-Toleranzen (`brew_time`, `grind_time`, `grind_weight`) aktualisieren |
| `mahlkoenig_e64_ws.mark_notifications_read` | Ungelesene Sync-Meldungen als gelesen markieren |
| `mahlkoenig_e64_ws.query_local_wss` | Read-only Live-Abfrage direkt auf der Mühle (`RequestDriverState`, `RequestDriverConfig`, `RequestNachineInfo`) |
| `mahlkoenig_e64_ws.force_refresh` | Sofortiges Update über alle aktiven Wege auslösen |
