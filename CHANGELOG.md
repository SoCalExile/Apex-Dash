# Changelog

## 2026-12-26 (`v0.4-playtest`) — Aircraft VWS Betty Overhaul, Stackable Voice FX, Timbre Slider & Breach Alerts

### Curated 9-Voice Aircraft & AI Betty Roster (Zip Reduced 17.62 MB → 12.31 MB)
- **5 New Real-World Aircraft VWS Packs + Aegis (Deep AI):** Added **Aegis (Deep AI)** (50 Hz full-body baritone + sci-fi dual-chime), **Viper (F-16)**, **Rita (Su-27)**, **Typhoon (RAF)**, **GPWS (Heavy)** (with `"WHOOP-WHOOP!"` rising klaxon), and **Warthog (A-10)** alongside **Hornet (F/A-18)** *(new default)*, **Dry AI**, and **WSO** — all 32 clips each at 16 kHz mono.
- **Trimmed Legacy Bloat:** Removed 10 older generic voice packs (`Amy`, `Kristin`, `Cheetah`, `Zira`, `Alba`, `Erika`, `Maria`, `Anna`, `Sheila`, `Dispatch` — saved configs fall back cleanly to **Hornet**) and removed `locales/au.json` (5 clean languages: `en`, `de`, `fr`, `es`, `el`).

### Real-Time Stackable Voice FX & Timbre Slider (0 Zip Bloat)
- **6 Stackable Voice FX Layers (`CONFIG → BETTY` on Edge & Kindle):** Independently layer **`DEEP`**, **`BASS`** (time-synced `0.5×` full-octave-down WSOLA vocal doubler), **`ROBOT`**, **`COMMS`**, **`AI SHIMMER`**, and **`REVERB`** in any combination, with **`CLEAR`** and instant **`TEST`** preview (cached in system temp).
- **`TIMBRE` Slider (`-12` to `+4` semitones):** Smoothly dial any voice's pitch and vocal-tract timbre from bright soprano down a full octave to natural Aegis baritone depth without changing speech speed, with a **`0`** reset button.

### Anti-Boarding Breach Alerts
- **`BREACH` Detection (`gamelog.py`, `qrf.py`, Edge & Kindle):** Fires a red **`BREACH`** alert in the 2× Combat Log and Discord QRF Recent Combat whenever a locked ship door is forced open or your parked ship takes hull damage.

## 2026-12-26 (`v0.3-playtest`) — Hornet (F/A-18) Betty, Hot Grid, SC 5.0 Ship Kill Feed & Cockpit Polish

### Betty Audio & Landing Polish
- **Hornet (F/A-18) Voice Pack (13th Betty Voice):** 32-clip copyright-free F/A-18-style avionics pack with 300–3400 Hz military cockpit intercom EQ, authentic Hornet double-callouts, and a synthesized 800/1000 Hz `"deedle-deedle"` master-caution tone on critical warnings.
- **`"Quantum interdiction detected"` (`interdiction.wav`) across all 13 voices:** Fires once per fresh `< 15 s` interdiction notice in `Game.log`, included in `ALL ON`, `COMBAT`, and `ESSENTIALS` presets.
- **Quiet Gear-Down Landings & Seated Door-Open Alert:** Suppresses `pull_up`, `terrain`, `sink_rate`, and `proximity` alerts while landing gear is `DEPLOYED` / `DEPLOYING`, and makes `door_open` fire once per open event whenever seated (parked or flying, zero repeat spam).

### Combat Log, Hot Grid, Interdiction & QRF
- **SC 5.0 `<Vehicle Destroyed>` Parser + `playerGEID` Tracking (`gamelog.py`):** Captures real 5.0 ship kills, ship losses (matched to your `playerGEID`), killer handles, and reasons (`Combat` / `Collision` / `SelfDestruct`), feeding straight into the Dash Combat Log and Discord QRF (`Last Attacker`, `Recent Combat`, and frozen `Death Location`).
- **Hot Grid Alert & Major-Alerts 2× Combat Log:** Flags nearby PvP `Combat` ship kills (last 5 min) with an auto-hiding **`🔥 HOT GRID · N`** top-bar pill and header. Combat Log is pared down to major alerts only (kills, deaths, ship losses, Hot Grid, and `SNARE` interdictions) at **2× font size** (`24–26 px`).
- **Quantum Interdiction QRF Flag & Auto-SCM Toggle:** Flags **`⚠️ QUANTUM INTERDICTED / DAMPENED`** in Discord QRF alerts and adds an OFF-by-default **Auto-SCM (Interdiction)** toggle (`v_toggle_qdrive_engagement` → `v_master_mode_set_scm`).

### Cockpit Controls, NAV & Session Tracker
- **SC 5.0 API Utility Buttons & `LOCK DOORS`:** Replaced **LOAD BAY** with **LOCK DOORS** (live amber `LOCKED` LED feedback from `doors.lock_state` + smart `v_unlock_all_doors` / `v_lock_all_doors`), switched **DOORS**, **GEAR**, and **LIGHTS** to official 5.0 `TriggerGameAction` calls with keybind fallback, and fixed **Auto-Lock Doors** to close all doors first (`v_close_all_doors` → 2.5 s → `v_lock_all_doors`).
- **Cleaner Top Bar & `REP / BP` Session Popup:** Removed redundant operator-mode and `SCM / NAV` top-bar pills, shortened the live status badge to **`LIVE`**, and added a compact **`REP`** modal tracking session aUEC delta, contracts completed, `[BP]` blueprint drops, and rep events.
- **Mission Objective NAV Pin & Body-Picker Fix:** Auto-plots planetary `ZonePos` mission markers (`★ MISSION`) on NAV, fixed `_body_from_state` to select the deepest planet/moon (`Daymar`, `Nyx I`), fixed lazy `_Win` init in `nav_autoping_loop`, gated auto-Mining to real mining ships only, and prevented `launcher.pyw` from spawning duplicate companion-app processes.

## 2026-12-24 (Update 2) — Tactical NAV, Auto-Actions, SC 5.0 Combat Parsing & Keybind Fixes

- **Tactical NAV Upgrade:** Added optional **AUTO-PING** (`OFF · 30s · 60s`, SC-focused only), zoomable local tactical radar (**`5KM · 25KM · 100KM · PLANET`**) with range rings, live heading cone, **`N-UP / HDG-UP`** rotation (cropping and rotating PlanetFab terrain PNGs when loaded), 120-point **Breadcrumb Trail** (`CLR TRK`), and **Tap-to-Target** directly on POI dots.
- **Per-Rule Auto-Actions (CONFIG → AUTOMATION & DEMO, all OFF by default):** Added **Auto-Decoy** (IR/CS incoming missiles only), **Auto-Noise** (EM incoming missiles only — never fires on shields down), and **Auto-Lock Doors** on pilot seat entry (`v_lock_all_doors`).
- **SC 5.0 Combat Log & QRF Polish:** Triggered **Death Location** freezing directly from live 5.0 telemetry (`Health → 0%` / `Hull → 0%`), added Star Citizen 5.0 `Game.log` **Injury**, **Incapacitation**, and monitored-space **Stanton Crime / Press-Charges** HUD notification parsing, and cleaned up QRF embeds to hide blank/unknown attackers (no false `unknown (PvP)`).
- **Modifier Keybind Fix (`keysender.py`):** Added 35 ms post-modifier-down and 25 ms pre-modifier-up delays so `BURST -/+` (`lalt+h` / `ralt+h`) and other modifier combos register reliably in Star Citizen.

## 2026-12-24 — Star Citizen 5.0 Suite, Standalone NAV, Combat Log, QRF & Add-Ons

### Navigation & Mapping
- **Standalone Dash NAV (`/showlocation`):** Strictly read-only Windows clipboard watcher that works alongside VerseGuide Desktop without overwriting or clearing your clipboard, with spherical lat/lon dead-reckoning between pings, great-circle steering cues, amber compass pips, and custom POI CRUD (`nav_pois.json`).
- **PING LOC & CHAT (`F12`) Fixes:** Switched chat commands (`keysender.py`) from `KEYEVENTF_UNICODE` to hardware scancodes (`KEYEVENTF_SCANCODE`) with reliable frame-safe holds/waits, and added a 1-tap **CHAT (`F12`)** toggle beside **PING LOC**.
- **SCAR Grid Codes:** Live Star Citizen Area Reference (`to_scar` / `from_scar`) readouts and SCAR-to-POI pasting on Edge and Kindle.
- **PlanetFab Terrain Maps & Nearby POIs:** Support for dropping PlanetFab `--projection equirectangular` PNGs into `maps/` behind the 2D NAV map, plus live StarMap POI lookup (`Longitude360` aligned) showing nearby POIs with 1-tap target/save.

### Combat Log & Discord QRF / MAYDAY
- **Read-Only `Game.log` Combat Watcher (`gamelog.py`):** Tails `Game.log` (LIVE/PTU/EPTU) unbuffered with open-handle live EOF sizing (`os.fstat`) to avoid Windows NTFS lag, parsing `<Actor Death>` and `<Vehicle Destruction>` (soft-death and destroyed), PvP vs. NPC tags, cleaned weapon names, and session stats (`PVP · NPC · D · SHIPS`), plus live 5.0 telemetry combat events (`MISSILE LOCK`, `SHIELD HIT`, `HULL HIT`, `INJURY`).
- **Flight & FPS Combat Log Panels:** Dedicated **COMBAT LOG** cards on Edge and Kindle with manual **SYNC** (`POST /api/combat/refresh`) and enlarged **CLR** buttons.
- **Discord QRF / MAYDAY Panic Button (`qrf.py`):** Red-and-white diagonal-striped **1.5 s hold-to-send** button (with live progress fill; releasing early cancels) placed above the Combat Log on Flight and FPS and hidden until configured. Sends pilot name, ship/on-foot status, hull/shields or vitals, location/SCAR/nearest POI, **Last Attacker**, **Recent Combat** (last 10 events from the last 10 minutes), and a **frozen Death Location** snapshot captured at the moment of death.
- **Cloudflare Worker Org Relay (`qrf-worker/`):** Zero-dependency Cloudflare Worker with 1-click **Connect Discord** OAuth2 and live Discord server + role verification on every alert for instant automatic revocation when a member leaves the org (alongside Direct Webhook mode for testing/solo).

### Telemetry, Cockpit UX & Responsive Polish
- **Full SC 5.0 Telemetry Coverage:** Added `ARMISTICE`, `NVG` (ship & turret light-amp), `VERSE HH:MM UTC` clock, `WINGS` transformation state, `BUFFET / STALL` stick-shaker bar, gunfire indicator, IFCS flags (`WIND · PROX · G-BST · SB-BST · PRED · ADV`), and CPU/GPU/Server/Net performance readouts.
- **Upgraded FPS Vitals & Environment:** Unified segmented suit-HUD **Vitals** card and slanted segmented tick-bar **Environment** gauges with bold `▼` pointers + vertical needles, 50% larger Edge FPS compass, and compact atmosphere strip.
- **Flight & Systems Layout Cleanup:** Moved Weapons/FC controls into the Systems bank, stripped redundant group headers for cleaner touch targets, and placed the larger Env/IFCS strip above `LAMP / GEAR / DOORS`.
- **Kindle & Portrait-Phone Polish:** Replaced `FULL` with a compact 4-corner fullscreen icon with non-clipping top-bar wrap, tightened Kindle Silk wake-lock fallback, and added `@media (max-width: 760px)` responsive portrait-phone stacking with zero horizontal overflow.
- **4 Lightweight UX Upgrades + Built-In Setup Guide:** Context-aware **Auto-View** switching (15 s manual-override pause), zero-dependency **LAN Pairing QR Code**, live **Demo / Simulator Mode** (auto-yields to real telemetry), **OBS Transparent Overlay** (`?obs=1&view=...&panel=...`), and a scrollable in-app **Setup Guide**.

### Add-Ons, Launcher & Audio / Locales
- **Unified 1-Click Add-Ons Panel:** **Wingman AI Plugin** (`wingman_bridge.py` + drop-in Skill API v3 `wingman-skill/apex_dash/` + Auto-Mute Betty + 1-click **Install Skill**), **Discord QRF**, **Star Comms** (`starcomms://` launch button + auto-launch toggle), and **PlanetFab Maps** (1-click **Open Maps Folder**).
- **Generic Companion App Auto-Launcher (`launcher.pyw`):** Optional `companion_apps` list in `launcher.json` to start external tools (`.bat`, `.exe`, `.lnk`) alongside Dash.
- **Constant `[` AFK Macro:** Taps `[` every 3 s while Star Citizen is focused so shared mission invites are caught immediately, with configurable `W/S` step interval down to `1 s`.
- **Curated 12 Betty Voices & 6 UI Locales:** Added **Cheetah**, **Zira**, **Erika**, **Maria**, **Anna**, **Sheila (AU)**, **Dry AI**, **Dispatch**, and **WSO** (neural packs resampled to 16 kHz mono); trimmed 6 redundant Piper packs with automatic fallback to **Kristin** (`sounds/` reduced 27 MB → 19.4 MB). Added **English, German, French, Spanish, Greek**, and **Australian (Mate)** (`locales/*.json`, 278 identical keys each).
