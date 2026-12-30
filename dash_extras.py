"""Apex Dynamics Flight Dash - 5.0 update batch helpers (AFK macro, auto-decoy burst, offline voice,
user.cfg telemetry toggle, Edge-window text-input focus, 5.0 live summary).

Everything here is optional and degrades gracefully: a missing package, model folder or config key never
stops bridge.py. Settings live in dash_extras.json (created on the first save from CONFIG; safe defaults
are used when it or any key is missing). No telemetry passphrase is read, logged or stored here.
"""
from __future__ import annotations

import asyncio
import importlib.util
import json
import logging
import os
import threading
import time
from pathlib import Path

log = logging.getLogger("sc-dash.extras")

HERE = Path(__file__).resolve().parent
SETTINGS_FILE = HERE / "dash_extras.json"

DEFAULTS = {
    "afk": {"interval_s": 180},
    "decoy": {"enabled": False, "default_burst": 3, "bind": "decoy_burst_up", "ships": {}, "delay_s": 1.5},
    "voice": {"enabled": False, "mode": "ptt", "wake_word": "apex", "model_dir": ""},
    "actions": {"enabled": True},
    "language": "auto",          # UI language: auto | en | de | fr | es | el | any locales/<code>.json
    # CONFIG -> AUTOMATION & DEMO auto-actions (all OFF by default; never run in Demo mode)
    "auto_actions": {"decoy_missile": False, "noise_missile": False, "lock_doors": False, "interdict_scm": False},
}

# Fallback key binds used only when keybinds.json has no entry for the name (never written to disk).
FALLBACK_BINDS = {
    "missile_count_inc": {"keys": "g", "action": "v_weapon_increase_max_missiles"},
    "missile_count_dec": {"keys": "lctrl+g", "action": "v_weapon_decrease_max_missiles"},
    "subtarget_next": {"keys": "r", "action": "v_target_cycle_subitem_fwd"},
    "subtarget_prev": {"keys": "lalt+8", "action": "v_target_cycle_subitem_back"},
    "decoy_burst_up": {"keys": "ralt+h", "action": "v_weapon_countermeasure_decoy_burst_increase"},
    "decoy_launch": {"keys": "h", "action": "v_weapon_countermeasure_decoy_launch"},
    "noise_launch": {"keys": "j", "action": "v_weapon_countermeasure_noise_launch"},
    "lock_doors": {"keys": "rctrl+rbracket", "action": "v_lock_all_doors"},
}

# Non-combat 5.0 TriggerGameAction allowlist (combat: fire, missiles, countermeasures stay on keybinds).
ACTION_ALLOW_PREFIXES = (
    "v_lights", "v_light_", "v_toggle_landing", "v_landing", "v_toggle_all_doors", "v_toggle_all_doorlocks", "v_door", "v_open_", "v_close_",
    "v_lock_", "v_unlock_", "v_flightready", "v_power_", "v_toggle_quantum", "v_quantum", "v_atc_", "v_ifcs_",
    "v_master_mode", "v_vtol", "v_toggle_vtol", "v_autoland", "v_docking", "v_request_dock", "v_starmap", "v_mobiglas",
    "v_headtrack", "v_trackir", "v_toggle_mining_mode", "v_set_mining_mode", "v_toggle_scan_mode", "v_set_scan_mode",
    "v_toggle_salvage_mode", "v_set_salvage_mode", "v_mining_", "v_salvage_", "v_scanning", "v_scan_",
    "v_shield_raise_level", "v_shield_reset_level", "v_yaw_left", "v_yaw_right", "v_pitch_up", "v_pitch_down",
    "v_weapon_preset", "v_weapon_gimbals_state_toggle", "v_weapon_staggered_fire_toggle", "v_weapon_pip_toggle_lead_lag",
    "v_target_hail", "v_toggle_helmet", "v_visor", "v_hud", "v_toggle_contact", "v_cycle_camera", "v_view",
)
ACTION_DENY_HINTS = ("fire", "launch", "eject", "self_destruct", "selfdestruct", "countermeasure", "decoy", "noise",
                     "missile_armed", "shoot")
# On-foot / FPS buttons use names that do not start with the ship-action prefixes.
ACTION_ALLOW_NAMES = {
    "toggleequiphelmet",
    "toggle_flashlight",
    "mobiglas",
    "pc_pit_inventory",
    "visor_wipe",
    "headtrack_recenter_device",
    "hmd_recenter",
    "v_flight_advanced_hud_toggle",
}


def action_allowed(name: str) -> bool:
    n = str(name or "").lower()
    if not n:
        return False
    if n in ACTION_ALLOW_NAMES:
        return True
    if any(d in n for d in ACTION_DENY_HINTS):
        return False
    return n.startswith(ACTION_ALLOW_PREFIXES)


def _as_bool(v) -> bool:
    if isinstance(v, str):
        return v.strip().lower() in ("1", "true", "on", "yes")
    return bool(v) if isinstance(v, (bool, int, float)) else False


def _deep_merge(base: dict, over: dict) -> dict:
    out = json.loads(json.dumps(base))
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def _clamp(v, lo, hi, default):
    try:
        v = float(v)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, v))


class Settings:
    def __init__(self, path: Path = SETTINGS_FILE):
        self.path = Path(path)
        self.data = json.loads(json.dumps(DEFAULTS))
        self.load()

    def load(self):
        try:
            if self.path.exists():
                loaded = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    self.data = _deep_merge(DEFAULTS, loaded)
        except Exception as e:
            log.warning("dash_extras.json not read (%s); using defaults", e)
        self.sanitize()

    def sanitize(self):
        d = self.data
        d["afk"]["interval_s"] = int(_clamp(d["afk"].get("interval_s"), 1, 3600, 180))
        dc = d["decoy"]
        dc["enabled"] = bool(dc.get("enabled"))
        dc["default_burst"] = int(_clamp(dc.get("default_burst"), 1, 10, 3))
        dc["bind"] = str(dc.get("bind") or "decoy_burst_up")[:40]
        dc["delay_s"] = _clamp(dc.get("delay_s"), 0.2, 10, 1.5)
        ships = dc.get("ships") if isinstance(dc.get("ships"), dict) else {}
        dc["ships"] = {str(k).strip().upper()[:60]: int(_clamp(v, 1, 10, dc["default_burst"]))
                       for k, v in ships.items() if str(k).strip()}
        vc = d["voice"]
        vc["enabled"] = bool(vc.get("enabled"))
        vc["mode"] = "wake" if str(vc.get("mode")).lower() == "wake" else "ptt"
        vc["wake_word"] = (str(vc.get("wake_word") or "apex").strip().lower() or "apex")[:24]
        vc["model_dir"] = str(vc.get("model_dir") or "")[:300]
        d["actions"]["enabled"] = bool(d["actions"].get("enabled", True))
        lang = d.get("language")
        lang = str(lang).strip().lower()[:16] if isinstance(lang, (str, int)) and not isinstance(lang, bool) else "auto"
        d["language"] = lang if lang and all(c.isalnum() or c in "-_" for c in lang) else "auto"
        aa = d.get("auto_actions") if isinstance(d.get("auto_actions"), dict) else {}
        d["auto_actions"] = {k: _as_bool(aa.get(k, False)) for k in ("decoy_missile", "noise_missile", "lock_doors", "interdict_scm")}

    def save(self):
        try:
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.data, indent=1), encoding="utf-8")
            tmp.replace(self.path)
        except Exception as e:
            log.warning("dash_extras.json not saved: %s", e)

    def update(self, patch: dict):
        if isinstance(patch, dict):
            self.data = _deep_merge(self.data, patch)
            self.sanitize()
            self.save()


# --------------------------------------------------------------------------
# key helpers
# --------------------------------------------------------------------------
def install_fallback_binds(keys) -> None:
    """Give KeySender in-memory defaults for the new binds when the user's keybinds.json lacks them."""
    if keys is None:
        return
    try:
        from keysender import parse_combo
    except Exception:
        return
    user = (getattr(keys, "cfg", {}) or {}).get("binds") or {}
    for name, fb in FALLBACK_BINDS.items():
        if name in keys.binds:
            continue
        ub = user.get(name)
        combo = (ub.get("keys") if isinstance(ub, dict) else None) or fb["keys"]
        try:
            keys.binds[name] = {"keys": parse_combo(combo), "label": combo, "hold": False, "taps": 1, "verified": False}
        except Exception:
            pass


async def game_focused(keys) -> bool:
    """True when StarCitizen.exe is the foreground window (always True in dry-run)."""
    if keys is None:
        return False
    if getattr(keys, "dry_run", False):
        return True
    if os.name != "nt":
        return False
    try:
        if keys._win is None:
            from keysender import _Win
            keys._win = _Win()
        fg = await asyncio.to_thread(keys._win.foreground_exe)
        return (fg or "").lower() == str(keys.process).lower()
    except Exception:
        return False


async def raw_tap(keys, name: str, hold_ms: float) -> tuple[bool, str]:
    """Hold a raw key (w / s / lbracket) for hold_ms. Only while the game is focused."""
    if keys is None:
        return False, "key sender unavailable"
    if getattr(keys, "dry_run", False):
        log.info("[dry-run] would hold %s for %d ms", name, hold_ms)
        return True, f"dry-run {name}"
    if os.name != "nt":
        return False, "key sending only works on Windows"
    if keys._win is None:
        from keysender import _Win
        keys._win = _Win()
    if not await game_focused(keys):
        return False, "game not focused"
    async with keys._lock:
        if not await game_focused(keys):
            return False, "game not focused"
        try:
            keys._win.key(name, False)
            await asyncio.sleep(hold_ms / 1000.0)
        finally:
            try:
                keys._win.key(name, True)
            except Exception:
                pass
    return True, name


# --------------------------------------------------------------------------
# AFK macro
# --------------------------------------------------------------------------
class AfkMacro:
    def __init__(self, hub, settings: Settings):
        self.hub, self.settings = hub, settings
        self.on = False
        self.last = ""
        self.runs = 0
        self._wake = asyncio.Event()

    def snapshot(self) -> dict:
        return {"on": self.on, "interval_s": self.settings.data["afk"]["interval_s"], "last": self.last, "runs": self.runs}

    def set(self, on: bool) -> dict:
        self.on = bool(on)
        self.last = "AFK on" if self.on else "AFK off"
        self._wake.set()
        self.publish()
        return self.snapshot()

    def publish(self):
        try:
            self.hub.broadcast({"type": "extras", "afk": self.snapshot()})
        except Exception:
            pass

    async def _sleep(self, s: float) -> bool:
        """Sleep up to s seconds; returns False if AFK was switched off meanwhile."""
        end = time.monotonic() + s
        while self.on:
            left = end - time.monotonic()
            if left <= 0:
                return True
            self._wake.clear()
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=min(left, 0.5))
            except asyncio.TimeoutError:
                pass
        return False

    ACCEPT_INTERVAL_S = 3.0  # constant `[` tap cadence so shared mission invites are never missed

    async def tap_accept(self) -> str:
        keys = self.hub.keys
        if not self.on:
            return "stopped"
        if not await game_focused(keys):
            return "skipped: Star Citizen not focused"
        ok, why = await raw_tap(keys, "lbracket", 60)
        if not ok:
            return "skipped: " + why
        return "tapped [ (accept)"

    async def sequence(self) -> str:
        keys = self.hub.keys
        for key, hold, pause in (("w", 150, 250), ("s", 150, 250), ("lbracket", 60, 0)):
            if not self.on:
                return "stopped"
            if not await game_focused(keys):
                return "skipped: Star Citizen not focused"
            ok, why = await raw_tap(keys, key, hold)
            if not ok:
                return "skipped: " + why
            if pause and not await self._sleep(pause / 1000.0):
                return "stopped"
        self.runs += 1
        return "step forward, step back, ["

    async def loop(self):
        next_step = 0.0
        while True:
            try:
                if not self.on:
                    next_step = 0.0
                    self._wake.clear()
                    await self._wake.wait()
                    continue
                now = time.monotonic()
                interval = max(1.0, float(self.settings.data["afk"]["interval_s"]))
                if next_step <= 0.0:
                    next_step = now + interval
                wait_s = min(self.ACCEPT_INTERVAL_S, max(0.1, next_step - now))
                if not await self._sleep(wait_s):
                    continue
                if not self.on:
                    continue
                now = time.monotonic()
                if now >= next_step:
                    self.last = await self.sequence()
                    next_step = time.monotonic() + max(1.0, float(self.settings.data["afk"]["interval_s"]))
                    log.info("AFK macro: %s", self.last)
                    self.publish()
                else:
                    res = await self.tap_accept()
                    if res != self.last:
                        self.last = res
                        self.publish()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.warning("AFK loop: %s", e)
                await asyncio.sleep(2)


# --------------------------------------------------------------------------
# Auto-decoy burst on seat entry
# --------------------------------------------------------------------------
def _sv(state: dict, *names):
    for n in names:
        if n in state:
            return state[n]
    return None


def pilot_ship(state: dict) -> str | None:
    """Ship name when the player sits in a pilot seat, else None."""
    loco = str(_sv(state, "actor.state.locomotion") or "").upper()
    role = str(_sv(state, "actor.state.crew_role", "actor.state.crewRole") or "").upper()
    ship = _sv(state, "vehicle.state.name", "vehicle.state.class_name", "vehicle.state.className")
    seated = "SEATED" in loco or loco == "3"
    if not ship or not seated:
        return None
    if role and "PILOT" not in role and role != "1":
        return None
    return str(ship)


class DecoyAuto:
    def __init__(self, hub, settings: Settings):
        self.hub, self.settings = hub, settings
        self._last_ship: str | None = None
        self._seen = False
        self._task: asyncio.Task | None = None
        self.last = ""

    def snapshot(self) -> dict:
        return {**self.settings.data["decoy"], "last": self.last}

    def target_for(self, ship: str) -> int:
        dc = self.settings.data["decoy"]
        ships = dc.get("ships") or {}
        key = ship.strip().upper()
        for k, v in ships.items():
            if k == key or (k and (k in key or key in k)):
                return int(v)
        return int(dc.get("default_burst", 3))

    def check(self):
        ship = pilot_ship(self.hub.state)
        if not self._seen:            # first observation after start: don't fire on connect
            self._seen = True
            self._last_ship = ship
            return
        prev, self._last_ship = self._last_ship, ship
        if not ship or ship == prev:
            return
        dc = self.settings.data["decoy"]
        if not dc.get("enabled"):
            return
        target = self.target_for(ship)
        if target <= 1:
            self.last = f"{ship}: burst {target}, nothing to send"
            return
        if self._task and not self._task.done():
            self._task.cancel()
        self._task = asyncio.ensure_future(self._apply(ship, target))

    async def _apply(self, ship: str, target: int):
        try:
            await asyncio.sleep(float(self.settings.data["decoy"].get("delay_s", 1.5)))
            if pilot_ship(self.hub.state) != ship:
                self.last = f"{ship}: left seat before burst set"
                return
            keys = self.hub.keys
            if not await game_focused(keys):
                self.last = f"{ship}: skipped, Star Citizen not focused"
                return
            ok, text = await keys.press(self.settings.data["decoy"].get("bind") or "decoy_burst_up", target - 1)
            self.last = f"{ship}: burst -> {target} ({text})" if ok else f"{ship}: failed ({text})"
            log.info("auto-decoy: %s", self.last)
        except asyncio.CancelledError:
            pass
        except Exception as e:
            self.last = f"{ship}: error {e}"

    async def loop(self):
        while True:
            try:
                self.check()
            except Exception as e:
                log.debug("decoy check: %s", e)
            await asyncio.sleep(0.5)


# --------------------------------------------------------------------------
# Auto-actions (CONFIG -> AUTOMATION & DEMO): auto-decoy / auto-noise on incoming missiles, auto-lock doors
# --------------------------------------------------------------------------
# Incoming-missile warning = vehicle.state.annunciators.misl (MINOR = missile lock, MAJOR = incoming missile).
# The 5.0 telemetry stream carries NO seeker type; the seeker (IR / EM / CS) comes from the HUD detector in
# missile_detector.py and is published on hub.apex as "missile_seeker" ("missile_warning" mirrors MISL).
MISL_KEY = "vehicle.state.annunciators.misl"


def misl_warning(state: dict) -> bool:
    s = str((state or {}).get(MISL_KEY) or "").upper()
    return ("MINOR" in s) or ("MAJOR" in s)


def _sv_any(state: dict, *names) -> str:
    for n in names:
        if n in (state or {}) and state[n] is not None:
            return str(state[n]).upper()
    return ""


def quantum_state(state: dict) -> str:
    """Quantum travel state without the enum prefix, e.g. TRAVELING / ALIGNING / IDLE / OFF."""
    s = _sv_any(state, "vehicle.state.quantum_travel.state", "vehicle.state.quantumTravel.state")
    return s.rsplit("STATE_", 1)[-1] if s else ""


def master_mode_str(state: dict) -> str:
    return _sv_any(state, "vehicle.state.master_mode.mode", "vehicle.state.masterMode.mode",
                   "vehicle.state.master_mode", "vehicle.state.masterMode")


def in_nav_or_quantum(state: dict) -> bool:
    """True when the ship is in NAV master mode, quantum operator mode, or quantum travel is active."""
    mm = master_mode_str(state)
    qt = quantum_state(state)
    op = _sv_any(state, "actor.state.operator_mode", "actor.state.operatorMode")
    nav = "NAV" in mm
    scm = "SCM" in mm and not nav
    if nav or "QUANTUM" in op or qt in ("TRAVELING", "ALIGNING"):
        return True
    # IDLE alone is ambiguous (the drive can read IDLE in SCM); only count it when not explicitly SCM
    return qt == "IDLE" and not scm


class AutoActions:
    DECOY_COOLDOWN_S = 5.0      # decoy may repeat while an IR / CS missile stays inbound
    NOISE_COOLDOWN_S = 12.0     # noise may repeat while an EM missile stays inbound
    SEEKER_GRACE_S = 1.2        # let the HUD seeker detector latch before treating a warning as "generic"
    DOOR_DELAY_S = 1.5          # wait after sitting down before locking
    DOOR_COOLDOWN_S = 10.0
    DOOR_CLOSE_WAIT_S = 2.5     # close all doors first, wait for them to shut, THEN lock (locking an open door locks it open)
    INTERDICT_FRESH_S = 15.0     # only react to an interdiction notice from the last 15 s
    INTERDICT_COOLDOWN_S = 10.0
    INTERDICT_ABORT_WAIT_S = 0.15  # pause between aborting quantum travel and switching to SCM

    def __init__(self, hub, settings: Settings):
        self.hub, self.settings = hub, settings
        self._seen = False
        self._warn_since: float | None = None
        self._decoy_active = False
        self._noise_active = False
        self._last_decoy = -1e9
        self._last_noise = -1e9
        self._last_ship: str | None = None
        self._last_door = -1e9
        self._tasks: set = set()
        self.last = ""
        self.fired: list[str] = []
        self._last_interdict_ts = 0.0       # ts_unix of the last interdiction notice handled
        self._last_interdict_fire = -1e9

    def cfg(self) -> dict:
        return self.settings.data["auto_actions"]

    def snapshot(self) -> dict:
        return {**self.cfg(), "last": self.last}

    def seeker(self, state: dict) -> str | None:
        ap = getattr(self.hub, "apex", None)
        v = ap.get("missile_seeker") if isinstance(ap, dict) else None
        v = v or (state or {}).get("missile_seeker")
        v = str(v or "").upper()
        return v if v in ("IR", "EM", "CS") else None

    def _spawn(self, coro):
        try:
            t = asyncio.ensure_future(coro)
        except RuntimeError:
            coro.close()
            return
        self._tasks.add(t)
        t.add_done_callback(self._tasks.discard)

    def observe(self, state: dict, demo_active: bool = False, now: float | None = None,
                combat: dict | None = None) -> list[str]:
        """Feed one telemetry state. Returns the auto-actions triggered by this observation."""
        now = time.monotonic() if now is None else float(now)
        state = state if isinstance(state, dict) else {}
        fired: list[str] = []
        cfg = self.cfg()
        ship = pilot_ship(state)
        warn = misl_warning(state)
        seeker = self.seeker(state) if warn else None
        if warn:
            if self._warn_since is None:
                self._warn_since = now
        else:
            self._warn_since = None
        generic = warn and seeker is None and (now - self._warn_since) >= self.SEEKER_GRACE_S
        decoy_threat = warn and (seeker in ("IR", "CS") or generic)
        noise_threat = warn and seeker == "EM"
        first, self._seen = not self._seen, True
        prev_ship, self._last_ship = self._last_ship, ship
        prev_decoy, self._decoy_active = self._decoy_active, decoy_threat
        prev_noise, self._noise_active = self._noise_active, noise_threat
        if demo_active:
            return fired
        if cfg.get("decoy_missile") and decoy_threat and (
                not prev_decoy or now - self._last_decoy >= self.DECOY_COOLDOWN_S):
            self._last_decoy = now
            fired.append("decoy_missile")
            self._spawn(self._fire_cm("decoy_missile", "decoy_launch", seeker or "generic"))
        if cfg.get("noise_missile") and noise_threat and (
                not prev_noise or now - self._last_noise >= self.NOISE_COOLDOWN_S):
            self._last_noise = now
            fired.append("noise_missile")
            self._spawn(self._fire_cm("noise_missile", "noise_launch", "EM"))
        if cfg.get("lock_doors") and not first and ship and ship != prev_ship \
                and now - self._last_door >= self.DOOR_COOLDOWN_S:
            self._last_door = now
            fired.append("lock_doors")
            self._spawn(self._lock_doors(ship))
        if cfg.get("interdict_scm") and isinstance(combat, dict):
            it = combat.get("interdicted")
            try:
                ts = float(it.get("ts_unix")) if isinstance(it, dict) and it.get("ts_unix") else None
            except (TypeError, ValueError):
                ts = None
            if ts is not None and ts > self._last_interdict_ts:
                age = time.time() - ts
                if -5.0 <= age <= self.INTERDICT_FRESH_S:
                    self._last_interdict_ts = ts
                    if ship and in_nav_or_quantum(state) \
                            and now - self._last_interdict_fire >= self.INTERDICT_COOLDOWN_S:
                        self._last_interdict_fire = now
                        fired.append("interdict_scm")
                        self._spawn(self._interdict_scm(quantum_state(state) == "TRAVELING"))
        return fired

    async def _interdict_scm(self, traveling: bool):
        """Interdicted in NAV / Quantum: (abort quantum travel if TRAVELING, then) switch to SCM."""
        rule = "interdict_scm"
        try:
            if not self.cfg().get(rule):
                return
            d = getattr(self.hub, "demo", None)
            if d is not None and d.status().get("active"):
                return
            if not pilot_ship(self.hub.state):
                self.last = f"{rule}: skipped, not seated in a ship"
                return
            keys = getattr(self.hub, "keys", None)
            if not await game_focused(keys):
                self.last = f"{rule}: skipped, Star Citizen not focused"
                return
            gl = getattr(self.hub, "game_link", None)
            steps = []
            if traveling:
                ok_q, text_q = False, "unavailable"
                if gl is not None and gl.has_action("v_toggle_qdrive_engagement"):
                    ok_q, text_q = await gl.trigger_action("v_toggle_qdrive_engagement")
                if not ok_q and keys is not None and "quantum_engage" in (getattr(keys, "binds", None) or {}):
                    ok_q, text_q = await keys.press("quantum_engage", 1)
                steps.append("abort QT: " + (text_q if ok_q else f"failed ({text_q})"))
                await asyncio.sleep(self.INTERDICT_ABORT_WAIT_S)
            ok, text = False, "unavailable"
            if gl is not None and gl.has_action("v_master_mode_set_scm"):
                ok, text = await gl.trigger_action("v_master_mode_set_scm")
            if not ok and keys is not None:
                ok, text = await keys.press("master_mode_scm", 1)
                if not ok and "NAV" in master_mode_str(self.hub.state):
                    ok, text = await keys.press("master_mode_cycle", 1)
            steps.append("SCM: " + (text if ok else f"failed ({text})"))
            self.last = f"{rule}: " + "; ".join(steps)
            if ok:
                self.fired.append(rule)
            log.info("auto-action: %s", self.last)
        except asyncio.CancelledError:
            pass
        except Exception as e:
            self.last = f"{rule}: error {e}"

    async def _fire_cm(self, rule: str, bind: str, seeker: str):
        try:
            keys = getattr(self.hub, "keys", None)
            if not self.cfg().get(rule):
                return
            if not await game_focused(keys):
                self.last = f"{rule}: skipped, Star Citizen not focused"
                return
            ok, text = await keys.press(bind, 1)
            self.last = f"{rule} ({seeker}): {text}" if ok else f"{rule} ({seeker}): failed ({text})"
            if ok:
                self.fired.append(rule)
            log.info("auto-action: %s", self.last)
        except asyncio.CancelledError:
            pass
        except Exception as e:
            self.last = f"{rule}: error {e}"

    async def _lock_doors(self, ship: str):
        try:
            await asyncio.sleep(self.DOOR_DELAY_S)
            if not self.cfg().get("lock_doors"):
                return
            if pilot_ship(self.hub.state) != ship:
                self.last = f"lock_doors: left {ship} before locking"
                return
            keys = getattr(self.hub, "keys", None)
            if not await game_focused(keys):
                self.last = "lock_doors: skipped, Star Citizen not focused"
                return
            gl = getattr(self.hub, "game_link", None)
            # Close every door / ramp FIRST: locking while a door is open locks it OPEN and blocks closing.
            closed = False
            if gl is not None:
                for close_act in ("v_close_all_doors", "v_close_doors"):
                    if gl.has_action(close_act):
                        cok, ctext = await gl.trigger_action(close_act)
                        closed = bool(cok)
                        if cok:
                            break
            if closed:
                await asyncio.sleep(self.DOOR_CLOSE_WAIT_S)   # let the doors / ramp finish closing
                if not self.cfg().get("lock_doors"):
                    return
                if pilot_ship(self.hub.state) != ship:
                    self.last = f"lock_doors: left {ship} before locking"
                    return
            ok, text = False, "unavailable"
            if gl is not None and gl.has_action("v_lock_all_doors"):
                ok, text = await gl.trigger_action("v_lock_all_doors")
            if not ok and keys is not None:
                ok, text = await keys.press("lock_doors", 1)
            self.last = f"lock_doors ({ship}): {text}" if ok else f"lock_doors ({ship}): failed ({text})"
            if closed:
                self.last += " (after close all doors)"
            if ok:
                self.fired.append("lock_doors")
            log.info("auto-action: %s", self.last)
        except asyncio.CancelledError:
            pass
        except Exception as e:
            self.last = f"lock_doors: error {e}"

    async def loop(self):
        """Poll telemetry (covers seat entry even when no other loop calls observe)."""
        while True:
            try:
                d = getattr(self.hub, "demo", None)
                demo = bool(d is not None and d.status().get("active"))
                glw = getattr(self.hub, "gamelog", None)
                combat = glw.snapshot() if glw is not None and hasattr(glw, "snapshot") else None
                self.observe(dict(getattr(self.hub, "state", {}) or {}), demo_active=demo, combat=combat)
            except Exception as e:
                log.debug("auto-actions: %s", e)
            await asyncio.sleep(0.25)


# --------------------------------------------------------------------------
# Offline voice commands (Vosk phrase grammar, optional)
# --------------------------------------------------------------------------
VOICE_COMMANDS: dict[str, dict] = {
    "flight ready": {"bind": "flight_ready"},
    "landing gear": {"bind": "landing_gear"},
    "gear up": {"bind": "landing_gear"},
    "gear down": {"bind": "landing_gear"},
    "call atc": {"action": "v_atc_request", "fallback": None},
    "request landing": {"action": "v_atc_request"},
    "lights on": {"bind": "headlights"},
    "lights off": {"bind": "headlights"},
    "toggle lights": {"bind": "headlights"},
    "open doors": {"bind": "doors_toggle"},
    "close doors": {"bind": "doors_toggle"},
    "shields on": {"bind": "power_shields_on"},
    "shields off": {"bind": "power_shields_off"},
    "engines on": {"bind": "power_engines_on"},
    "engines off": {"bind": "power_engines_off"},
    "weapons on": {"bind": "power_weapons_on"},
    "weapons off": {"bind": "power_weapons_off"},
    "quantum jump": {"action": "v_toggle_quantum_travel", "fallback": None},
    "quantum mode": {"action": "v_set_quantum_mode"},
    "launch decoy": {"bind": "decoy_launch"},
    "launch noise": {"bind": "noise_launch"},
    "cruise mode": {"bind": "cruise_mode"},
    "vtol": {"action": "v_vtol_toggle"},
    "mining mode": {"bind": "mining_mode"},
    "scan mode": {"bind": "scan_mode"},
    "afk mode": {"afk": "toggle"},
    "afk on": {"afk": True},
    "afk off": {"afk": False},
}


class VoiceEngine:
    def __init__(self, hub, settings: Settings, extras: "Extras"):
        self.hub, self.settings, self.extras = hub, settings, extras
        self.thread: threading.Thread | None = None
        self.stop_flag = threading.Event()
        self.ptt_until = 0.0
        self.status = ""
        self.last = ""
        self.loop_ref = None

    # -- availability
    def model_path(self) -> Path | None:
        cfg = self.settings.data["voice"].get("model_dir") or ""
        cands = [Path(cfg)] if cfg else []
        cands += [HERE / "vosk-model"]
        cands += sorted(HERE.glob("vosk-model-*"))
        for c in cands:
            if c.is_dir():
                return c
        return None

    def availability(self) -> tuple[bool, str]:
        missing = [m for m in ("vosk", "sounddevice") if importlib.util.find_spec(m) is None]
        if missing:
            return False, "Offline voice is not installed (optional). See SETUP GUIDE > ADD-ONS to add it."
        if self.model_path() is None:
            return False, "Vosk model folder not found: unzip a small Vosk model to vosk-model next to bridge.py"
        return True, "ready"

    def snapshot(self) -> dict:
        ok, why = self.availability()
        return {**self.settings.data["voice"], "available": ok, "status": self.status or why,
                "running": bool(self.thread and self.thread.is_alive()), "last": self.last,
                "commands": sorted(VOICE_COMMANDS)}

    def apply(self):
        vc = self.settings.data["voice"]
        ok, why = self.availability()
        if vc.get("enabled") and ok:
            self.start()
        else:
            self.stop()
            self.status = why if not ok else "voice commands off"

    def start(self):
        if self.thread and self.thread.is_alive():
            return
        self.stop_flag.clear()
        try:
            self.loop_ref = asyncio.get_running_loop()
        except RuntimeError:
            self.loop_ref = None
        self.thread = threading.Thread(target=self._run, name="voice", daemon=True)
        self.thread.start()

    def stop(self):
        self.stop_flag.set()

    def ptt(self, seconds: float = 6.0):
        self.ptt_until = time.monotonic() + max(1.0, min(20.0, seconds))

    async def execute(self, phrase: str):
        cmd = VOICE_COMMANDS.get(phrase)
        if not cmd:
            return
        try:
            if "afk" in cmd:
                v = cmd["afk"]
                self.extras.afk.set((not self.extras.afk.on) if v == "toggle" else bool(v))
                self.last = f"{phrase}: AFK {'on' if self.extras.afk.on else 'off'}"
            elif "action" in cmd:
                gl = getattr(self.hub, "game_link", None)
                name = cmd["action"]
                if (self.settings.data["actions"].get("enabled", True) and gl is not None and gl.has_action(name)
                        and action_allowed(name)):
                    ok, text = await gl.trigger_action(name)
                elif cmd.get("fallback") and self.hub.keys is not None:
                    ok, text = await self.hub.keys.press(cmd["fallback"], 1)
                else:
                    ok, text = False, f"{name} unavailable"
                self.last = f"{phrase}: {text}"
            elif "bind" in cmd and self.hub.keys is not None:
                ok, text = await self.hub.keys.press(cmd["bind"], 1)
                self.last = f"{phrase}: {text}"
            log.info("voice: %s", self.last)
            self.hub.broadcast({"type": "extras", "voice": self.snapshot()})
        except Exception as e:
            log.warning("voice execute: %s", e)

    def _heard(self, text: str):
        text = " ".join(str(text or "").lower().split())
        if not text:
            return
        vc = self.settings.data["voice"]
        if vc.get("mode") == "wake":
            w = vc.get("wake_word", "apex")
            if not text.startswith(w + " "):
                return
            text = text[len(w) + 1:]
        elif time.monotonic() > self.ptt_until:
            return
        if text in VOICE_COMMANDS and self.loop_ref is not None:
            self.ptt_until = 0.0
            asyncio.run_coroutine_threadsafe(self.execute(text), self.loop_ref)

    def _run(self):
        try:
            import vosk
            import sounddevice as sd
            vosk.SetLogLevel(-1)
            model = vosk.Model(str(self.model_path()))
            phrases = list(VOICE_COMMANDS)
            wake = self.settings.data["voice"].get("wake_word", "apex")
            grammar = phrases + [f"{wake} {p}" for p in phrases] + ["[unk]"]
            rec = vosk.KaldiRecognizer(model, 16000, json.dumps(grammar))
            self.status = "listening (" + ("wake word '" + wake + "'" if self.settings.data["voice"].get("mode") == "wake"
                                           else "push-to-talk") + ")"
            with sd.RawInputStream(samplerate=16000, blocksize=4000, dtype="int16", channels=1) as stream:
                while not self.stop_flag.is_set():
                    data, _ = stream.read(4000)
                    if rec.AcceptWaveform(bytes(data)):
                        self._heard(json.loads(rec.Result()).get("text", ""))
        except Exception as e:
            self.status = f"voice stopped: {type(e).__name__}: {e}"
            log.warning("%s", self.status)


# --------------------------------------------------------------------------
# user.cfg telemetry toggle
# --------------------------------------------------------------------------
TELE_KEYS = {"server.game.telemetry.enabled": "1", "server.game.telemetry.trigger.actions.enabled": "1"}
SC_ROOTS = [r"C:\Program Files\Roberts Space Industries\StarCitizen",
            r"C:\Program Files (x86)\Roberts Space Industries\StarCitizen"]


def sc_channel_dirs(extra_dir: str | None = None) -> list[Path]:
    out: list[Path] = []
    roots = []
    if extra_dir:
        p = Path(extra_dir)
        roots.append(p.parent)
        if p.is_dir() and p not in out:
            out.append(p)
    roots += [Path(r) for r in SC_ROOTS]
    try:   # custom install locations: RSI Launcher libraries and a scan of the fixed drives
        import scpaths
        for d, _how in scpaths.discover_channel_dirs(extra_dir or scpaths.read_saved_dir()):
            if d not in out:
                out.append(d)
    except Exception:
        pass
    for root in roots:
        for ch in ("LIVE", "PTU", "EPTU", "HOTFIX", "TECH-PREVIEW"):
            d = root / ch
            if d.is_dir() and d not in out:
                out.append(d)
    return out


def _cfg_values(text: str) -> dict:
    vals = {}
    for line in text.splitlines():
        s = line.strip()
        if not s or s[0] in ";#" or "=" not in s:
            continue
        k, v = s.split("=", 1)
        vals[k.strip().lower()] = v.strip()
    return vals


def telemetry_cfg_status(extra_dir: str | None = None) -> list[dict]:
    res = []
    for d in sc_channel_dirs(extra_dir):
        cfg = d / "user.cfg"
        try:
            text = cfg.read_text(encoding="utf-8", errors="ignore") if cfg.exists() else ""
        except Exception:
            text = ""
        vals = _cfg_values(text)
        on = all(vals.get(k) == v for k, v in TELE_KEYS.items())
        res.append({"channel": d.name, "dir": str(d), "exists": cfg.exists(), "enabled": on})
    return res


def set_telemetry_cfg(enable: bool, extra_dir: str | None = None, channels: list[str] | None = None) -> dict:
    """Add or flip the two 5.0 telemetry lines in user.cfg of each detected channel; other lines untouched."""
    dirs = sc_channel_dirs(extra_dir)
    if channels:
        want = {c.upper() for c in channels}
        dirs = [d for d in dirs if d.name.upper() in want]
    if not dirs:
        return {"ok": False, "message": "Star Citizen folder not found (looked for LIVE / PTU)", "channels": []}
    changed = []
    for d in dirs:
        cfg = d / "user.cfg"
        try:
            raw = cfg.read_bytes() if cfg.exists() else b""
            text = raw.decode("utf-8", errors="ignore")
            nl = "\r\n" if "\r\n" in text else "\n"
            lines = text.splitlines()
            seen = set()
            for i, line in enumerate(lines):
                s = line.strip()
                if not s or s[0] in ";#" or "=" not in s:
                    continue
                k = s.split("=", 1)[0].strip().lower()
                if k in TELE_KEYS:
                    seen.add(k)
                    lines[i] = f"{k} = {TELE_KEYS[k] if enable else '0'}"
            if enable:
                for k, v in TELE_KEYS.items():
                    if k not in seen:
                        lines.append(f"{k} = {v}")
            new = nl.join(lines) + (nl if lines else "")
            if new != text:
                if cfg.exists():
                    try:
                        cfg.with_name("user.cfg.apex-bak").write_bytes(raw)
                    except Exception:
                        pass
                cfg.write_bytes(new.encode("utf-8"))
            changed.append(d.name)
        except Exception as e:
            return {"ok": False, "message": f"{d.name}: {e}", "channels": changed}
    msg = (f"Telemetry {'enabled' if enable else 'disabled'} in user.cfg ({', '.join(changed)}). "
           "Restart Star Citizen to apply.")
    return {"ok": True, "message": msg, "channels": telemetry_cfg_status(extra_dir)}


# --------------------------------------------------------------------------
# Edge-window text input focus (JS -> bridge -> focusguard)
# --------------------------------------------------------------------------
class TextFocus:
    def __init__(self, hub):
        self.hub = hub
        self.prev = 0
        self.active = False
        self.timer: threading.Timer | None = None

    def _guard(self):
        return getattr(self.hub, "focus", None)

    def set(self, editing: bool) -> dict:
        if os.name != "nt":
            return {"ok": True, "message": "not Windows"}
        g = self._guard()
        try:
            import focusguard
            win = g.win if g is not None else focusguard.Win32()
            dash = [h for h in win.top_windows() if win.title(h).startswith(focusguard.DASH_TITLE)]
            if editing:
                if not self.active:
                    self.prev = win.foreground()
                self.active = True
                if g is not None:
                    g.editing = True
                    w = getattr(self.hub, "focus_watcher", None)
                    if w is not None:
                        w.paused = True
                for h in dash:
                    self._style(win, h, False)
                if dash:
                    win.activate(dash[0])
                if self.timer:
                    self.timer.cancel()
                self.timer = threading.Timer(120.0, lambda: self.set(False))   # safety: never stay focusable forever
                self.timer.daemon = True
                self.timer.start()
            else:
                if self.timer:
                    self.timer.cancel()
                    self.timer = None
                for h in dash:
                    self._style(win, h, True)
                    try:
                        import ctypes
                        for c in []:
                            pass
                    except Exception:
                        pass
                if g is not None:
                    g.editing = False
                    w = getattr(self.hub, "focus_watcher", None)
                    if w is not None:
                        w.paused = False
                    try:
                        g.harden()
                    except Exception:
                        pass
                if self.active and self.prev:
                    win.activate(self.prev)
                self.active = False
                self.prev = 0
            return {"ok": True, "editing": self.active}
        except Exception as e:
            return {"ok": False, "message": str(e)}

    @staticmethod
    def _style(win, h: int, noactivate: bool):
        todo = [int(h)]
        try:
            win.u.EnumChildWindows(h, win.EnumProc(lambda c, _: todo.append(int(c)) or True), 0)
        except Exception:
            pass
        for w in todo:
            ex = win.u.GetWindowLongW(w, -20)
            new = (ex | 0x08000000) if noactivate else (ex & ~0x08000000)
            if new != ex:
                win.u.SetWindowLongW(w, -20, new)


# --------------------------------------------------------------------------
# facade + HTTP routes
# --------------------------------------------------------------------------
class Extras:
    def __init__(self, hub, args=None):
        self.hub = hub
        self.args = args
        self.settings = Settings()
        install_fallback_binds(getattr(hub, "keys", None))
        self.afk = AfkMacro(hub, self.settings)
        self.decoy = DecoyAuto(hub, self.settings)
        self.voice = VoiceEngine(hub, self.settings, self)
        self.textfocus = TextFocus(hub)
        self.auto_actions = AutoActions(hub, self.settings)

    def extra_dir(self):
        return getattr(self.args, "ptu_dir", None)

    def snapshot(self) -> dict:
        return {"type": "extras", "afk": self.afk.snapshot(), "decoy": self.decoy.snapshot(),
                "voice": self.voice.snapshot(), "actions": dict(self.settings.data["actions"]),
                "telemetry_cfg": telemetry_cfg_status(self.extra_dir()),
                "language": self.settings.data.get("language", "auto"),
                "auto_actions": self.auto_actions.snapshot()}

    async def start(self):
        self.voice.apply()
        asyncio.ensure_future(self.afk.loop())
        asyncio.ensure_future(self.decoy.loop())
        asyncio.ensure_future(self.auto_actions.loop())

    def routes(self, app):
        from aiohttp import web

        async def get_extras(request):
            return web.json_response(self.snapshot(), dumps=lambda o: json.dumps(o, default=str))

        async def post_settings(request):
            try:
                body = await request.json()
            except Exception:
                body = {}
            self.settings.update(body if isinstance(body, dict) else {})
            self.voice.apply()
            snap = self.snapshot()
            self.hub.broadcast(snap)
            return web.json_response({"ok": True, **snap}, dumps=lambda o: json.dumps(o, default=str))

        async def get_locales(request):
            try:
                import i18n
                i18n.load_all(force=True)          # pick up community-added packs without a restart
                payload = i18n.api_payload(self.settings.data.get("language", "auto"))
            except Exception as e:
                payload = {"language": "auto", "resolved": "en", "available": [], "packs": {}, "error": str(e)}
            return web.json_response(payload, dumps=lambda o: json.dumps(o, ensure_ascii=False, default=str))

        async def post_afk(request):
            try:
                body = await request.json()
            except Exception:
                body = {}
            on = body.get("on") if isinstance(body, dict) and "on" in body else (not self.afk.on)
            self.afk.set(bool(on))
            return web.json_response({"ok": True, "afk": self.afk.snapshot()})

        async def post_voice_ptt(request):
            self.voice.ptt()
            return web.json_response({"ok": True, "voice": self.voice.snapshot()},
                                     dumps=lambda o: json.dumps(o, default=str))

        async def get_tele(request):
            return web.json_response({"ok": True, "channels": telemetry_cfg_status(self.extra_dir())})

        async def post_tele(request):
            try:
                body = await request.json()
            except Exception:
                body = {}
            enable = bool(body.get("enable", True)) if isinstance(body, dict) else True
            chans = body.get("channels") if isinstance(body, dict) else None
            res = await asyncio.to_thread(set_telemetry_cfg, enable, self.extra_dir(), chans)
            return web.json_response(res)

        async def post_focus(request):
            try:
                body = await request.json()
            except Exception:
                body = {}
            res = await asyncio.to_thread(self.textfocus.set, bool(body.get("editing")))
            return web.json_response(res)

        app.router.add_get("/api/extras", get_extras)
        app.router.add_post("/api/extras/settings", post_settings)
        app.router.add_get("/api/locales", get_locales)
        app.router.add_post("/api/afk", post_afk)
        app.router.add_post("/api/voice/ptt", post_voice_ptt)
        app.router.add_get("/api/telemetry_cfg", get_tele)
        app.router.add_post("/api/telemetry_cfg", post_tele)
        app.router.add_post("/api/dash_focus", post_focus)
