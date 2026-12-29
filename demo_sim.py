"""Lightweight Dash UX helpers: context-aware auto-view + built-in Demo/Simulator telemetry.

Zero dependencies (stdlib only). Shared by bridge.py (demo feed + /api/demo) and nativedash.py (Edge auto-view).
"""
from __future__ import annotations

import math

import dashmodel as dm

AUTO_VIEW_COOLDOWN = 15.0     # seconds auto-switching stays paused after a manual view tap
SHIELD_LOW = 0.35             # shields below this fraction count as combat / emergency
DEMO_CYCLE = 50.0             # one full demo loop (seconds)

# Demo phases: (start second, name)
DEMO_PHASES = [(0.0, "CRUISE"), (12.0, "QUANTUM"), (22.0, "COMBAT"), (32.0, "LANDING"), (40.0, "FPS")]


def _get(state, *names):
    for n in names:
        if n in state:
            return state[n]
    return None


def _enum(v) -> str:
    return "" if v is None else str(v).upper()


def _frac(state, base):
    c, m = state.get(base + ".current"), state.get(base + ".max")
    if isinstance(c, (int, float)) and isinstance(m, (int, float)) and m:
        return c / m
    v = state.get(base)
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return v / 100.0 if v > 1.5 else v
    return None


def auto_view_signals(state: dict, manual_mode: str = "") -> dict:
    """Pull the few 5.0 telemetry flags auto-view cares about out of the flat bridge state."""
    s = state or {}
    loco = _enum(_get(s, "actor.state.locomotion", "actor.state.locomotion_state"))
    if loco.isdigit():
        loco = {"1": "ON_FOOT", "2": "EVA", "3": "SEATED"}.get(loco, "")
    seat = str(_get(s, "actor.state.seat_name", "actor.state.seatName") or "")
    role = _enum(_get(s, "actor.state.crew_role", "actor.state.crewRole"))
    op = _enum(_get(s, "actor.state.operator_mode", "actor.state.operatorMode")) or str(manual_mode or "").upper()
    gear = _enum(_get(s, "vehicle.state.flight.state.gear"))
    qt = _enum(_get(s, "vehicle.state.quantum_travel.state", "vehicle.state.quantumTravel.state"))
    spool = _get(s, "vehicle.state.quantum_travel.spool_ratio", "vehicle.state.quantumTravel.spoolRatio")
    misl = _enum(_get(s, "vehicle.state.annunciators.misl"))
    hit = _enum(_get(s, "vehicle.state.annunciators.hit"))
    shield = _frac(s, "vehicle.state.shields.level")
    if shield is None:
        faces = [f for f in (_frac(s, f"vehicle.state.shields.faces.{i}") for i in range(4)) if f is not None]
        shield = min(faces) if faces else None
    on_foot = ("ON_FOOT" in loco or "EVA" in loco) and "SEATED" not in loco
    if not loco and role and "PILOT" not in role and not seat:
        on_foot = True
    hot = lambda a: "MINOR" in a or "MAJOR" in a  # noqa: E731
    return {
        "on_foot": on_foot,
        "combat": hot(misl) or hot(hit) or (shield is not None and shield < SHIELD_LOW) or op.endswith("COMBAT"),
        "quantum": any(k in qt for k in ("SPOOL", "ALIGN", "TRAVEL", "CHARG", "CALIBRAT"))
                   or (isinstance(spool, (int, float)) and spool > 0.02 and "OFF" not in qt) or op.endswith("QUANTUM"),
        "gear_down": "DEPLOYED" in gear and "DEPLOYING" not in gear or gear.endswith("_DOWN"),
        "mining": (
            (not on_foot)
            and dm.mining_is_real(
                state.get("actor.state.operator_mode") or state.get("actor.state.operatorMode") or "",
                _get(s, "vehicle.state.master_mode.mode", "vehicle.state.masterMode.mode") or "",
                " ".join(str(state.get(k) or "") for k in ("vehicle.state.name", "vehicle.state.class_name", "vehicle.state.className")),
                loco)
        ),
        "has_actor": bool(loco or seat or role),
    }


def pick_auto_view(state: dict, target: str = "edge", manual_mode: str = "") -> str:
    """Which view fits the current flight state (pure logic, no cooldown handling).

    Priority: on foot -> FPS; combat/emergency -> FLIGHT; quantum spool/jump -> NAV;
    landing gear down -> SYSTEMS (Kindle RIGHT panel) / FLIGHT (Edge has no SYSTEMS view); else FLIGHT
    (or MINING while the ship is in mining mode).
    target: "edge" -> FLIGHT/MINING/FPS/NAV, "kindle" -> CENTER/MINING/FPS/NAV/RIGHT.
    """
    f = auto_view_signals(state, manual_mode)
    flight = "FLIGHT" if target == "edge" else "CENTER"
    if f["on_foot"]:
        return "FPS"
    if f["combat"]:
        return flight
    if f["quantum"]:
        return "NAV"
    if f["gear_down"]:
        return flight if target == "edge" else "RIGHT"
    if f["mining"]:
        return "MINING"
    return flight


class AutoView:
    """Tracks manual taps: holds a manual pick until the flight state actually changes
    (with a cooldown so rapid transitions right after a tap don't fight the pilot)."""

    def __init__(self, cooldown: float = AUTO_VIEW_COOLDOWN):
        self.cooldown = cooldown
        self.manual_at: float | None = None
        self._pinned: bool = False
        self._pin_baseline: str | None = None

    def manual(self, now: float):
        self.manual_at = now
        self._pinned = True
        self._pin_baseline = None

    def paused(self, now: float) -> bool:
        return self.manual_at is not None and (now - self.manual_at) < self.cooldown

    def choose(self, state: dict, current: str, now: float, enabled: bool, live: bool,
               target: str = "edge", manual_mode: str = ""):
        """Return the view to show (current if auto-view should not act)."""
        if not enabled or not live:
            return current
        want = pick_auto_view(state, target, manual_mode)
        if self._pinned:
            if self._pin_baseline is None:
                self._pin_baseline = want
            if self.paused(now) or want == self._pin_baseline:
                return current
            # Flight state genuinely changed (e.g. stood up -> FPS, quantum -> NAV, combat -> FLIGHT)
            self._pinned = False
            self._pin_baseline = None
            return want
        if self.paused(now):
            return current
        return want


# ---------------------------------------------------------------- demo simulator
def demo_phase(t: float) -> str:
    t = t % DEMO_CYCLE
    name = DEMO_PHASES[0][1]
    for start, nm in DEMO_PHASES:
        if t >= start:
            name = nm
    return name


def _g(cur, mx):
    return {"current": round(cur, 3), "max": mx}


def demo_frame(t: float) -> dict:
    """Synthetic 5.0 PTU-shaped telemetry frame at demo time t (seconds)."""
    ph = demo_phase(t)
    lt = t % DEMO_CYCLE
    avail = lambda on: {"enabled": True, "active": bool(on)}  # noqa: E731
    ann = {k: "ANNUNCIATOR_STATE_NOMINAL" for k in ("cool", "hit", "misl", "prox", "pwr", "qdrv", "radr", "shld", "thr", "wpn")}
    on_foot = ph == "FPS"
    gear = "VEHICLE_COMPONENT_DEPLOYMENT_STATE_DEPLOYED" if ph == "LANDING" else "VEHICLE_COMPONENT_DEPLOYMENT_STATE_RETRACTED"
    qt = {"state": "IDLE", "spool_ratio": 0.0, "calibration_ratio": 0.0}
    shield = 0.92
    speed = 220 + 30 * math.sin(t / 5)
    op = "FLIGHT"
    alt = 5200 + 200 * math.sin(t / 15)
    if ph == "QUANTUM":
        q = lt - 12.0
        if q < 5:
            qt = {"state": "SPOOLING", "spool_ratio": round(q / 5, 3), "calibration_ratio": round(min(1, q / 4), 3)}
        elif q < 6.5:
            qt = {"state": "ALIGNING", "spool_ratio": 1.0, "calibration_ratio": 1.0}
        else:
            qt = {"state": "TRAVELING", "spool_ratio": 1.0, "calibration_ratio": 1.0}
        qt.update({"destination": {"display_name": "Crusader"}, "eta_seconds": max(0, int(22 - q)),
                   "remaining_distance_m": max(0, int(48e6 * (1 - q / 10)))})
        op = "QUANTUM"
        speed = 800 if q < 6.5 else 180000
    elif ph == "COMBAT":
        c = lt - 22.0
        shield = max(0.18, 0.9 - c * 0.09) if c < 8 else min(0.9, 0.18 + (c - 8) * 0.4)
        if 1.5 < c < 8:
            ann["misl"] = "ANNUNCIATOR_STATE_MAJOR_FLASHING"
        if 3 < c < 7:
            ann["hit"] = "ANNUNCIATOR_STATE_MINOR_ON"
        op = "COMBAT"
        speed = 310 + 60 * math.sin(t * 1.3)
    elif ph == "LANDING":
        l = lt - 32.0
        speed = max(0, 140 - l * 18)
        alt = max(3, 900 - l * 110)
        ann["prox"] = "ANNUNCIATOR_STATE_MINOR_ON" if l > 5 else "ANNUNCIATOR_STATE_NOMINAL"
    elif on_foot:
        speed = 1.4 + 0.4 * math.sin(t)
    shields = {"level": round(shield, 3),
               "faces": [round(shield, 3), round(min(1, shield + 0.05), 3), round(shield, 3), round(min(1, shield + 0.03), 3)]}
    walk = max(0.0, lt - 40.0)
    l_night = True
    actor_state = {
        "locomotion": "ACTOR_LOCOMOTION_STATE_ON_FOOT" if on_foot else "ACTOR_LOCOMOTION_STATE_SEATED",
        "crew_role": "ACTOR_CREW_ROLE_PASSENGER" if on_foot else "ACTOR_CREW_ROLE_PILOT",
        "operator_mode": "ACTOR_OPERATOR_MODE_" + op, "crime_stat": 0, "player_name": "DEMO PILOT",
        "seat_name": "" if on_foot else "Demo_Pilot_Seat",
    }
    frame = {
        "vehicle": {"state": {
            "name": "Aegis Avenger Titan (DEMO)", "class_name": "AEGS_Avenger_Titan", "manufacturer": "Aegis",
            "type": "VEHICLE_TYPE_SPACESHIP", "lights_enabled": True,
            "health": {"current": 0.96, "max": 1.0},
            "annunciators": ann,
            "flight": {
                "state": {"is_landed": ph == "LANDING" and lt > 38.5, "gear": gear,
                          "vtol": "VEHICLE_COMPONENT_DEPLOYMENT_STATE_RETRACTED",
                          "transformation": ("VEHICLE_COMPONENT_DEPLOYMENT_STATE_DEPLOYING" if ph == "LANDING" and lt < 34
                                             else "VEHICLE_COMPONENT_DEPLOYMENT_STATE_DEPLOYED" if ph == "LANDING"
                                             else "VEHICLE_COMPONENT_DEPLOYMENT_STATE_RETRACTED" if ph == "QUANTUM"
                                             else "VEHICLE_COMPONENT_DEPLOYMENT_STATE_DEPLOYED")},
                "settings": {"ifcs_coupled": avail(True), "ifcs_esp": avail(True), "ifcs_g_safe": avail(True),
                             "ifcs_gravity_compensation": avail(True), "ifcs_cruise_mode": avail(False),
                             "ifcs_speed_limiter": avail(True), "ifcs_proximity_assist": avail(True),
                             "ifcs_stability": avail(True), "ifcs_core": avail(True),
                             "ifcs_wind_compensation": avail(ph in ("LANDING", "FPS") or lt < 6),
                             "ifcs_proximity_assist_landing": avail(ph == "LANDING"),
                             "ifcs_spacebreak_enables_boost": True, "ifcs_g_safe_disabled_by_boost": ph == "COMBAT",
                             "course_prediction": ph == "QUANTUM", "advanced_hud_enabled_scm": True,
                             "advanced_hud_enabled_nav": ph == "QUANTUM", "advanced_hud_labels": True,
                             "flight_light_amplification": ph == "LANDING" and l_night},
                "instruments": {"speed": round(speed, 1), "hydrogen_fuel": round(0.82 - 0.1 * lt / DEMO_CYCLE, 3),
                                "quantum_fuel": 0.64,
                                "g_meter": {"current": round(1 + 0.5 * math.sin(t), 2), "max": 9.0},
                                "boost": {"engaged": False, "output": 0.0, "reserves": 0.9, "critical": False},
                                "altitude": round(alt), "radar_altitude": round(max(2, alt - 300)),
                                "vertical_speed_indicator": round(-4 * math.sin(t / 7), 1), "atmospheric_density": 0.35,
                                "heading": round((t * 4) % 360 if not on_foot else (40 + walk * 6) % 360, 1)}},
            "power": {"powerplants": True, "engines": True, "weapons": ph == "COMBAT", "coolers": True,
                      "life_support": True, "gravity_generators": True, "sensors": True,
                      "shield_generators": True, "shield_emitters": True},
            "shields": shields,
            "quantum_travel": qt,
            "master_mode": {"mode": "VEHICLE_MASTER_MODE_NAV" if ph == "QUANTUM" else "VEHICLE_MASTER_MODE_SCM",
                            "spooled": True},
        }},
        "actor": {"state": actor_state,
                  "vitals": {"health": _g(94 - (3 if ph == "COMBAT" else 0), 100),
                             "oxygen": _g(0.97, 1.0), "hunger": _g(78, 100), "thirst": _g(71, 100),
                             "body_temperature": _g(36.8 + 0.2 * math.sin(t / 20), 45),
                             "heart_rate": round((112 if ph == "COMBAT" else 84 if on_foot else 68) + 3 * math.sin(t), 1),
                             "gravity": 1.0, "pressure": 1.0},
                  "environment": {"external_temperature": 18.0, "ambient_radiation_rate": 0.0,
                                  "breathable_atmosphere": True},
                  },
        "session": {"build": "demo-5.0"},
    }
    import time as _time
    now_ms = int(_time.time() * 1000)
    frame["actor"]["state"]["location"] = {
        "hierarchy": [{"id": "stanton", "display_name": "Stanton"}, {"id": "daymar", "display_name": "Daymar"}]
                     + ([{"id": "shubin", "display_name": "Shubin Mining Facility SCD-1"}] if ph in ("LANDING", "FPS") else []),
        "jurisdiction": {"id": "uee", "display_name": "UEE"},
        "armistice_zone": ph in ("LANDING", "FPS"),
    }
    # tracked mission: accepted in CRUISE, progresses through the loop, hidden for the last 4 s of FPS
    if lt < 46.0:
        step = 0 if lt < 12 else 1 if lt < 22 else 2 if lt < 32 else 3
        objs = ["Fly to Shubin Mining Facility SCD-1", "Land at the facility pad", "Clear hostiles in the facility",
                "Retrieve the cargo crate", "Return to your ship"]
        frame["actor"]["state"]["tracked_contract"] = {"revision": step + 1, "details": {
            "contract_id": "demo-bounty-0417", "title": "Remove Hostiles at SCD-1", "giver_name": "Shubin Interstellar",
            "current_objective": {"text": objs[step]}, "objectives_completed": step, "objectives_total": 4,
            "ends_at_unix_ms": now_ms + int((46.0 - lt) * 1000) + 9 * 60 * 1000}}
    c = (lt - 22.0) if ph == "COMBAT" else 0.0
    shake = 0.0
    if ph == "COMBAT":
        shake = max(0.0, 0.75 * math.sin(c * 0.9)) if 2 < c < 8.5 else 0.0
    elif ph == "LANDING" and 3 < lt - 32 < 6.5:
        shake = 0.35 + 0.2 * math.sin(t * 5)
    frame["force_feedback"] = {"stick_shaker": round(shake, 3),
                               "gunfire": round(0.6 if ph == "COMBAT" and int(t * 3) % 2 == 0 and 3 < c < 8 else 0.0, 3),
                               "angular": {ax: {"resistance": round(0.1 + 0.1 * abs(math.sin(t + i)), 3), "damping": 0.2}
                                           for i, ax in enumerate("xyz")}}
    frame["turret"] = {"light_amplification": on_foot and lt > 44}
    busy = ph in ("COMBAT", "QUANTUM")
    frame["game"] = {"state": "GAME_STATE_IN_GAME", "menu_open": False, "game_mode": "SC_Default", "debug": {
        "fps": round((58 if busy else 72) + 4 * math.sin(t / 3), 1), "frame_time_ms": 15.2,
        "main_thread_ms": round((9.5 if ph == "COMBAT" else 6.2) + 0.6 * math.sin(t), 2),
        "render_thread_ms": round(5.4 + 0.4 * math.sin(t / 2), 2),
        "gpu_ms": round((7.8 if ph == "COMBAT" else 4.9) + 0.3 * math.sin(t / 4), 2),
        "vram": {"used_mb": 7400, "budget_mb": 11800},
        "network": {"ping_ms": round(48 + 6 * math.sin(t / 6), 1), "packet_loss_percent": 0.0,
                    "bits_per_second_in": int(1_250_000 + 300_000 * math.sin(t / 4)),
                    "bits_per_second_out": int(240_000 + 40_000 * math.sin(t / 5))},
        "server": {"fps": 11.2, "min_frame_time_ms": round(62 + 8 * math.sin(t / 7), 1),
                   "max_frame_time_ms": round(118 + 30 * abs(math.sin(t / 5)), 1), "hitch_count": 0},
        "universe_time_unix_ms": now_ms, "shard_name": "DEMO SHARD"}}
    frame["header"] = {"sequence": int(t * 10), "game_time_unix_ms": now_ms}
    if on_foot:   # left the ship: vehicle telemetry drops away like the real stream
        frame["vehicle"] = {}
    return frame


class DemoController:
    """Runtime Demo/Simulator switch. Feeds demo_frame() into the hub while enabled and no real telemetry is live.
    Real Star Citizen telemetry always wins: as soon as the game stream goes live, demo turns itself off."""

    def __init__(self, hub, enabled: bool = False, rate: float = 10.0):
        import time
        self.hub, self.enabled, self.rate = hub, bool(enabled), max(2.0, min(rate, 20.0))
        self._game_status = None
        orig = hub.set_status

        def guarded(level, text, **extra):     # while demo feeds, remember the game link's status instead of showing it
            if not str(text).startswith("DEMO MODE - simulated"):
                self._game_status = (level, text, extra)     # latest status from the game link / startup
            if self.feeding and not str(text).startswith("DEMO MODE - simulated"):
                if level == "live" and str(text).startswith(("live", "REPLAY")):
                    orig(level, text, **extra)       # real telemetry is live: let it through, step() yields
                return
            orig(level, text, **extra)
        hub.set_status = guarded
        self.t0 = time.monotonic()
        self.feeding = False
        self.yielded = False
        self._saved_fix = None
        self._fix_t = 0.0

    def real_live(self) -> bool:
        st = self.hub.status or {}
        return st.get("level") == "live" and str(st.get("text", "")).startswith(("live", "REPLAY"))

    def status(self) -> dict:
        import time
        return {"enabled": self.enabled, "active": self.enabled and self.feeding,
                "phase": demo_phase(time.monotonic() - self.t0) if self.enabled and self.feeding else "",
                "yielded_to_game": self.yielded, "cycle_s": DEMO_CYCLE}

    def set_enabled(self, on: bool) -> dict:
        import time
        on = bool(on)
        if on and self.real_live():
            self.yielded = True
            on = False
        if on and not self.enabled:
            self.t0 = time.monotonic()
            self.yielded = False
        if not on and self.feeding:
            self._stop_feeding()
        if not on:
            self._restore_status()
        self.enabled = on
        self.publish()
        return self.status()

    def publish(self):
        try:
            self.hub.broadcast({"type": "demo", "demo": self.status()})
        except Exception:
            pass

    def _restore_status(self):
        gs = self._game_status
        if gs and str((self.hub.status or {}).get("text", "")).startswith("DEMO MODE - simulated"):
            try:
                self.hub.set_status(gs[0], gs[1], **gs[2])
            except Exception:
                pass

    def _stop_feeding(self):
        self.feeding = False
        vg = getattr(self.hub, "vg", None)
        if vg is not None and isinstance(getattr(vg, "fix", None), dict) and vg.fix.get("source") == "demo":
            vg.fix = self._saved_fix
            vg.est = {"lat": self._saved_fix["lat"], "lon": self._saved_fix["lon"]} if self._saved_fix else None
            vg._dirty = True
        self._saved_fix = None
        try:
            self.hub.clear_state()
        except Exception:
            pass

    def _nav_fix(self, t: float):
        vg = getattr(self.hub, "vg", None)
        if vg is None or not hasattr(vg, "apply_fix"):
            return
        import time
        if isinstance(getattr(vg, "fix", None), dict) and vg.fix.get("source") != "demo":
            return                                   # never overwrite a real /showlocation fix
        if time.monotonic() - self._fix_t < 1.0:
            return
        if not self.feeding or self._fix_t == 0.0:
            if not (isinstance(getattr(vg, "fix", None), dict) and vg.fix.get("source") == "demo"):
                self._saved_fix = getattr(vg, "fix", None)
        self._fix_t = time.monotonic()
        walk = max(0.0, (t % DEMO_CYCLE) - 40.0)
        lat = -12.4821 + walk * 0.00021 + 0.004 * math.sin(t / 9)
        lon = 41.2035 + walk * 0.00017 + 0.004 * math.cos(t / 9)
        try:
            vg.apply_fix({"lat": lat, "lon": lon, "body": "Daymar"}, source="demo")
        except Exception:
            pass
        if not getattr(self, "_trail_seeded", False) and hasattr(vg, "seed_trail"):
            # 8-point breadcrumb curve leading into the current demo position on Daymar
            self._trail_seeded = True
            pts = []
            for i in range(7, 0, -1):
                back = i * 0.36          # ~1.8 km per step (~13 km curve) so it reads on the 25 km view
                pts.append((lat - back * 0.75 - 0.25 * math.sin(i * 0.8),
                            lon - back + 0.22 * math.sin(i * 0.55)))
            pts.append((lat, lon))
            try:
                vg.seed_trail(pts, "Daymar")
            except Exception:
                pass

    def step(self):
        """One controller tick (called ~rate times a second)."""
        import time
        if self.enabled and self.real_live():
            self.enabled = False
            self.yielded = True
            if self.feeding:
                self.feeding = False
                vg = getattr(self.hub, "vg", None)
                if vg is not None and isinstance(getattr(vg, "fix", None), dict) and vg.fix.get("source") == "demo":
                    vg.fix = self._saved_fix
                    vg._dirty = True
                self._saved_fix = None
            self.publish()
            return
        if not self.enabled:
            return
        if not self.feeding:
            self.feeding = True
            self._fix_t = 0.0
            self._trail_seeded = False
            try:
                self.hub.clear_state()
            except Exception:
                pass
            self.publish()
        t = time.monotonic() - self.t0
        self.hub.apply_frame(demo_frame(t))
        self.hub.set_status("live", "DEMO MODE - simulated telemetry (turn off in CONFIG)")
        self._nav_fix(t)

    async def run(self):
        import asyncio
        while True:
            try:
                self.step()
            except Exception:
                pass
            await asyncio.sleep(1.0 / self.rate)
