"""Apex Dash tactical tools (pure logic, no Qt): shield-face auto-balancer, ship intel table,
target range-delta tracker + audio notice gate, and the shared tactical_config.json.

All automated behaviour is OPT-IN and starts OFF on every launch (enabled flags are never restored
from disk, so nothing triggers unexpectedly after a restart). tactical_config.json is gitignored and
only ever holds thresholds / toggles - never passphrases, tokens or webhooks.
"""
from __future__ import annotations

import difflib
import json
import math
import os
import re
import threading
import time
from collections import deque
from pathlib import Path

HERE = Path(__file__).resolve().parent
CONFIG_FILE = HERE / "tactical_config.json"
V = "vehicle.state."
I = V + "flight.instruments."


def _num(v):
    try:
        if v is None or isinstance(v, bool):
            return None
        f = float(v)
        return None if (math.isnan(f) or abs(f) > 1e15) else f
    except (TypeError, ValueError):
        return None


def _frac(v):
    f = _num(v)
    if f is None:
        return None
    if f > 1.5:
        f /= 100.0
    return max(0.0, min(1.0, f))


# --------------------------------------------------------------------------- config
CONFIG_DEFAULTS = {
    "shield_drop_pct": 3.0,          # face drop (percent of full) within the window that counts as "taking hits"
    "shield_window_s": 2.0,
    "shield_cooldown_s": 2.5,
    "shield_quiet_s": 6.0,
    "range_deadband_ms": 15.0,
    "range_audio_cooldown_s": 9.0,
    "ap_target_alt_m": 1500,
    "ap_target_heading": None,
    "uex_api_key": "",
    # Target HUD OCR (read-only screen reading). ON by default; only runs while the Target Intel
    # overlay is open, Star Citizen is focused and you are seated in a ship.
    "target_ocr_enabled": True,
    "target_ocr_region": "top_right",
    "target_ocr_custom": [0.62, 0.04, 0.99, 0.42],
    "target_ocr_hz": 2.0,
}
_SECRET_HINTS = ("passphrase", "webhook", "token", "password", "secret")


def load_config(path: Path | str | None = None) -> dict:
    path = CONFIG_FILE if path is None else path
    out = dict(CONFIG_DEFAULTS)
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        if isinstance(data, dict):
            for k in CONFIG_DEFAULTS:
                if k in data:
                    out[k] = data[k]
    except Exception:
        pass
    for k in ("shield_drop_pct", "shield_window_s", "shield_cooldown_s", "shield_quiet_s",
              "range_deadband_ms", "range_audio_cooldown_s"):
        v = _num(out.get(k))
        out[k] = CONFIG_DEFAULTS[k] if v is None or v <= 0 else v
    out["uex_api_key"] = str(out.get("uex_api_key") or "")
    out["target_ocr_enabled"] = _bool(out.get("target_ocr_enabled")) is not False
    try:
        import target_ocr as _to
        out["target_ocr_region"] = _to.clean_region(out.get("target_ocr_region"))
        out["target_ocr_custom"] = list(_to.clean_custom(out.get("target_ocr_custom")))
    except Exception:
        out["target_ocr_region"] = "top_right"
    hz = _num(out.get("target_ocr_hz"))
    out["target_ocr_hz"] = 2.0 if hz is None else max(0.5, min(4.0, hz))
    return out


def save_config(patch: dict, path: Path | str | None = None) -> bool:
    path = CONFIG_FILE if path is None else path
    """Merge non-secret-looking settings into tactical_config.json (atomic write)."""
    cur = load_config(path)
    for k, v in (patch or {}).items():
        if k in CONFIG_DEFAULTS and not any(h in k.lower() for h in _SECRET_HINTS):
            cur[k] = v
    try:
        p = Path(path)
        tmp = p.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(cur, indent=1), encoding="utf-8")
        os.replace(tmp, p)
        return True
    except Exception:
        return False


# --------------------------------------------------------------------------- telemetry snapshot
def pilot_seated(S: dict) -> bool:
    loco = str(S.get("actor.state.locomotion") or "").upper()
    role = str(S.get("actor.state.crew_role") or S.get("actor.state.crewRole") or "").upper()
    ship = S.get(V + "name") or S.get(V + "class_name") or S.get(V + "className")
    seated = "SEATED" in loco or loco == "3"
    if not ship or not seated:
        return False
    if role and "PILOT" not in role and role not in ("1",):
        return False
    seat = str(S.get("actor.state.seat_name") or S.get("actor.state.seatName") or "").lower()
    if seat and ("turret" in seat or "gunner" in seat):
        return False
    return True


def raw_shield_faces(S: dict) -> list[float]:
    faces = []
    for i in range(6):
        v = _frac(S.get(f"{V}shields.faces.{i}"))
        if v is None:
            break
        faces.append(v)
    return faces


def _bool(v):
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return bool(v)
    if isinstance(v, str):
        return v.strip().lower() in ("1", "true", "on", "yes")
    return None


def snapshot_from_model(M, combat=None) -> dict:
    """Flat tactical view of the dash model (read-only)."""
    S = dict(getattr(M, "S", {}) or {})
    gear = str(S.get(V + "flight.state.gear") or "").upper()
    landed = _bool(S.get(V + "flight.state.is_landed"))
    if landed is None:
        landed = _bool(S.get(V + "flight.state.isLanded"))
    hit = str(S.get(V + "annunciators.hit") or "").upper()
    pp = _bool(S.get(V + "power.powerplants"))
    sg = _bool(S.get(V + "power.shield_generators"))
    if sg is None:
        sg = _bool(S.get(V + "power.shieldGenerators"))
    faces = raw_shield_faces(S)
    level = _frac(S.get(V + "shields.level"))
    itd = None
    if isinstance(combat, dict):
        itd = combat.get("interdicted")
    itd_ts = None
    if isinstance(itd, dict):
        itd_ts = _num(itd.get("ts_unix"))
    qt = str(S.get(V + "quantum_travel.state") or S.get(V + "quantumTravel.state") or "").upper()
    return {
        "ship": str(S.get(V + "name") or ""),
        "ship_class": str(S.get(V + "class_name") or S.get(V + "className") or ""),
        "pilot": pilot_seated(S),
        "power_on": pp,
        "shields_on": sg,
        "landed": bool(landed),
        "gear_down": "DEPLOYED" in gear and "RETRACT" not in gear,
        "gear": gear,
        "hit": ("MINOR" in hit or "MAJOR" in hit),
        "hit_major": "MAJOR" in hit,
        "interdiction_ts": itd_ts,
        "quantum": qt,
        "faces": faces,
        "shield_level": level,
        "hull": _frac(S.get(V + "health")),
        "heading": _num(S.get(I + "heading")),
        "altitude": _num(S.get(I + "altitude")),
        "radar_altitude": _num(S.get(I + "radar_altitude")) if S.get(I + "radar_altitude") is not None
        else _num(S.get(I + "radarAltitude")),
        "vsi": _num(S.get(I + "vertical_speed_indicator")) if S.get(I + "vertical_speed_indicator") is not None
        else _num(S.get(I + "verticalSpeedIndicator")),
        "speed": _num(S.get(I + "speed")),
        "target": target_from_state(S),
    }


_TARGET_NAME_KEYS = ("target.name", "target.display_name", "target.displayName", "targeting.target.name",
                     "vehicle.target.name", V + "target.name", V + "targeting.target.name",
                     "target.vehicle.name", "target.class_name")
_TARGET_DIST_KEYS = ("target.distance", "target.distance_m", "target.distanceM", "targeting.target.distance",
                     V + "target.distance", V + "targeting.target.distance_m", "target.range_m")


def target_from_state(S: dict) -> dict:
    """Current target name / distance if the telemetry build exposes them (SC 5.0 schema has none today)."""
    name = None
    dist = None
    for k in _TARGET_NAME_KEYS:
        if S.get(k):
            name = str(S.get(k))
            break
    for k in _TARGET_DIST_KEYS:
        d = _num(S.get(k))
        if d is not None and d >= 0:
            dist = d
            break
    if name is None:
        for k, v in S.items():
            kl = k.lower()
            if "target" in kl and kl.endswith(".name") and isinstance(v, str) and v:
                name = v
                break
    return {"name": name, "distance_m": dist}


# --------------------------------------------------------------------------- 1. shield auto-balancer
SHIELD_ACTIONS = {
    "FRONT": "v_shield_raise_level_forward",
    "REAR": "v_shield_raise_level_back",
    "LEFT": "v_shield_raise_level_left",
    "RIGHT": "v_shield_raise_level_right",
    "TOP": "v_shield_raise_level_up",
    "BOTTOM": "v_shield_raise_level_down",
}
SHIELD_RESET = "v_shield_reset_level"
FACE_LAYOUTS = {
    2: ("FRONT", "REAR"),
    4: ("FRONT", "REAR", "LEFT", "RIGHT"),
    6: ("FRONT", "REAR", "LEFT", "RIGHT", "TOP", "BOTTOM"),
}


class ShieldBalancer:
    """Rate-limited shield shunt toward the face that is losing charge fastest."""

    def __init__(self, drop_pct=3.0, window_s=2.0, cooldown_s=2.5, quiet_s=6.0):
        self.enabled = False                      # opt-in, always OFF at start
        self.drop = max(0.005, float(drop_pct) / 100.0)
        self.window_s = float(window_s)
        self.cooldown_s = float(cooldown_s)
        self.quiet_s = float(quiet_s)
        self.hist: deque = deque()
        self.last_shunt = -1e9
        self.last_hit_t = None
        self.shunted = False
        self.reset_done = True
        self.last_action = ""
        self.shunt_count = 0
        self.status = "OFF"
        self.weak_face = ""

    def set_enabled(self, on: bool):
        self.enabled = bool(on)
        self.hist.clear()
        self.shunted = False
        self.reset_done = True
        self.last_hit_t = None
        self.status = "STANDBY" if self.enabled else "OFF"

    @staticmethod
    def interlock(snap: dict) -> str:
        """'' when allowed, else the reason it must not act."""
        if not snap.get("pilot"):
            return "not in pilot seat"
        if snap.get("power_on") is False:
            return "ship power off"
        if snap.get("shields_on") is False:
            return "shields off"
        if snap.get("landed"):
            return "landed"
        if snap.get("gear_down"):
            return "gear down"
        return ""

    def update(self, snap: dict, now: float | None = None) -> list[str]:
        """Feed one telemetry snapshot; return game actions to send (usually empty)."""
        now = time.monotonic() if now is None else float(now)
        if not self.enabled:
            self.status = "OFF"
            return []
        why = self.interlock(snap)
        if why:
            self.status = "STANDBY · " + why
            self.hist.clear()
            return []
        faces = list(snap.get("faces") or [])
        names = FACE_LAYOUTS.get(len(faces))
        if not names:
            self.status = "STANDBY · " + ("single bubble shield" if len(faces) == 1 else "no shield face data")
            return []
        self.hist.append((now, faces))
        while len(self.hist) > 1 and now - self.hist[0][0] > self.window_s:
            self.hist.popleft()
        base_t, base = self.hist[0]
        if len(base) != len(faces) or now - base_t < min(0.4, self.window_s / 2):
            self.status = "WATCHING"
            return []
        drops = [b - c for b, c in zip(base, faces)]
        order = sorted(range(len(drops)), key=lambda i: drops[i], reverse=True)
        top = order[0]
        others = [drops[i] for i in order[1:]]
        taking_hits = drops[top] >= self.drop
        if taking_hits:
            self.last_hit_t = now
            self.reset_done = False
        out: list[str] = []
        if taking_hits and (not others or drops[top] - max(others) >= self.drop * 0.5):
            face = names[top]
            self.weak_face = face
            if now - self.last_shunt >= self.cooldown_s:
                self.last_shunt = now
                self.shunted = True
                self.shunt_count += 1
                self.last_action = f"shunt {face}"
                out.append(SHIELD_ACTIONS[face])
            self.status = f"ACTIVE · boosting {face}"
            return out
        if taking_hits:
            self.status = "ACTIVE · hits on several faces"
            return out
        if self.shunted and not self.reset_done and self.last_hit_t is not None \
                and now - self.last_hit_t >= self.quiet_s:
            self.reset_done = True
            self.shunted = False
            self.weak_face = ""
            self.last_action = "reset balance"
            self.status = "WATCHING · balanced"
            return [SHIELD_RESET]
        self.status = "WATCHING" + (f" · boosted {self.weak_face}" if self.shunted and self.weak_face else "")
        return out


# --------------------------------------------------------------------------- 2. ship intel
# name, class, shield (size x count), SCM m/s, NAV m/s, profile, tactical note, cargo SCU (None = n/a)
SHIP_INTEL = [
    ("Gladius", "Light fighter", "S1 x1", 226, 1235, "Light / agile", "Small target; aim for thrusters, it turns inside most ships", None),
    ("Arrow", "Light fighter", "S1 x1", 222, 1231, "Light / very agile", "Fastest turner; force it into a head-on joust", None),
    ("F7C Hornet", "Medium fighter", "S1 x2", 215, 1150, "Medium / tough nose", "Strong frontal shields; flank it from the sides", None),
    ("F7A Hornet Mk II", "Medium fighter", "S1 x2", 218, 1160, "Medium / military", "Heavy forward guns; stay off its nose", None),
    ("F8C Lightning", "Heavy fighter", "S2 x2", 210, 1100, "Heavy / very tough", "Very strong shields; avoid head-on, attack rear", None),
    ("Vanguard", "Heavy fighter", "S2 x2", 205, 1150, "Heavy / long range", "Big nose guns; get behind and stay close", None),
    ("Sabre", "Stealth fighter", "S1 x2", 220, 1200, "Medium / stealth", "Low signature; watch for ambush from behind", None),
    ("Scorpius", "Heavy fighter", "S2 x2", 200, 1100, "Heavy / turret", "Rear gunner turret; attack from below/front", None),
    ("Hurricane", "Heavy fighter", "S2 x1", 190, 1050, "Heavy / turret", "Manned turret on top; approach from below", None),
    ("Buccaneer", "Light fighter", "S1 x2", 225, 1220, "Light / glass cannon", "High DPS, weak hull; burst it down fast", None),
    ("Avenger Titan", "Light fighter", "S1 x1", 215, 1180, "Light", "Nose gun; circle it", 8),
    ("Talon", "Light fighter", "S1 x2", 228, 1230, "Light / agile", "Twin S4 on wings; keep distance changing", None),
    ("Ares Ion", "Heavy fighter", "S2 x1", 195, 1100, "Heavy / capital killer", "Single S7 laser; close in and orbit it", None),
    ("Ares Inferno", "Heavy fighter", "S2 x1", 195, 1100, "Heavy / capital killer", "S7 gatling shreds shields up close; keep range", None),
    ("Guardian", "Long-range fighter", "S2 x1", 205, 1175, "Medium / long range", "Strong nose; attack from rear quarter", None),
    ("Eclipse", "Stealth bomber", "S2 x1", 180, 1050, "Medium / stealth", "Torpedo bomber; kill before it lines up", None),
    ("Retaliator", "Heavy bomber", "S3 x2", 150, 950, "Large / turrets", "Turrets top & bottom; attack from the sides", None),
    ("Cutlass Black", "Medium freight / fighter", "S1 x2", 200, 1100, "Medium", "Rear turret; approach from front-below", 46),
    ("C1 Spirit", "Medium freight", "S2 x1", 200, 1150, "Medium", "Rear ramp; limited rear defence", 64),
    ("Zeus Mk II", "Medium multi-role", "S2 x1", 195, 1125, "Medium", "Rear turret; attack from the front", 32),
    ("Freelancer", "Medium freight", "S2 x1", 175, 1050, "Medium", "Rear turret; attack from front or sides", 66),
    ("Corsair", "Exploration / gunship", "S2 x2", 170, 1000, "Large / heavy pilot guns", "Pilot guns hit hard up front; attack rear", 72),
    ("Constellation", "Multi-crew gunship", "S2 x2", 165, 950, "Large / turrets", "Top & bottom turrets + snub; attack from sides", 96),
    ("Redeemer", "Gunship", "S3 x1", 150, 900, "Large / gunship", "Two large turrets; stay out of turret arcs, hit engines", None),
    ("Perseus", "Patrol gunship", "S3 x2", 140, 850, "Large / capital guns", "Twin S7 turrets; close inside turret tracking, hit rear", None),
    ("Hammerhead", "Anti-fighter corvette", "S3 x2", 130, 800, "Capital / 6 turrets", "Turret coverage all around; bring torpedoes or cap ships", None),
    ("Polaris", "Corvette", "S4 x1", 120, 750, "Capital", "Size 10 torpedoes; keep out of its broadside", 576),
    ("Idris", "Frigate", "S4 x2", 100, 650, "Capital", "Railgun / beam; stay behind and below", None),
    ("Carrack", "Exploration", "S3 x2", 140, 900, "Large", "Light armament; slow to turn", 456),
    ("Reclaimer", "Salvage", "S3 x2", 100, 600, "Large / slow", "Very slow; turrets weak vs small fighters", 420),
    ("C2 Hercules", "Heavy freight", "S3 x2", 140, 850, "Large", "Rear ramp; attack from behind", 696),
    ("M2 Hercules", "Military transport", "S3 x2", 135, 850, "Large / armoured", "Armoured; turrets top, attack rear", 522),
    ("Caterpillar", "Freight", "S3 x1", 130, 800, "Large", "Turrets; slow turner, hit engines", 576),
    ("Prospector", "Mining", "S1 x1", 170, 1000, "Small / unarmed-ish", "Mining ship; soft target", 32),
    ("MOLE", "Mining", "S2 x1", 140, 850, "Medium / mining", "Mining lasers only; watch escort", 96),
    ("Golem", "Mining", "S1 x1", 160, 950, "Small / mining", "Solo mining ship; fragile", 32),
    ("Hull C", "Heavy freight", "S3 x1", 110, 700, "Large / freighter", "Defenceless when loaded; slow", 4608),
    ("Mercury Star Runner", "Data runner", "S2 x1", 200, 1150, "Medium", "Fast runner; rear turret", 114),
    ("Valkyrie", "Dropship", "S3 x1", 160, 950, "Large / dropship", "Side door guns; attack front", 30),
]
_MFR = {"rsi", "aegs", "aegis", "anvl", "anvil", "orig", "origin", "drak", "drake", "misc", "crus", "crusader",
        "banu", "argo", "cnou", "consolidated", "outland", "gama", "krig", "kruger", "tmbl", "tumbril", "espr",
        "esperia", "vncl", "vanduul", "xian", "aopoa", "mrai", "mirai", "gatac", " Roberts"}
_ALIASES = {
    "f7a": "F7A Hornet Mk II", "f7c": "F7C Hornet", "f8c": "F8C Lightning",
    "lightning": "F8C Lightning", "andromeda": "Constellation", "aquila": "Constellation", "taurus": "Constellation",
    "phoenix": "Constellation", "connie": "Constellation", "c2": "C2 Hercules", "m2": "M2 Hercules",
    "hercules": "C2 Hercules", "ion": "Ares Ion", "inferno": "Ares Inferno", "titan": "Avenger Titan",
    "avenger": "Avenger Titan", "cutlass": "Cutlass Black", "spirit": "C1 Spirit", "zeus": "Zeus Mk II",
    "msr": "Mercury Star Runner", "mercury": "Mercury Star Runner", "star runner": "Mercury Star Runner",
    "mole": "MOLE", "vanguard warden": "Vanguard", "warden": "Vanguard", "harbinger": "Vanguard",
    "sentinel": "Vanguard", "gladius valiant": "Gladius",
}


def _norm(s: str) -> str:
    s = str(s or "").lower().replace("_", " ").replace("-", " ")
    s = re.sub(r"[^a-z0-9 ]+", " ", s)
    toks = [t for t in s.split() if t not in _MFR]
    return " ".join(toks)


def ship_intel(name: str) -> dict | None:
    """Fuzzy lookup: 'RSI_Perseus', 'AEGS_Gladius', 'ANVL_Hornet_F7A_Mk2' -> intel dict or None."""
    q = _norm(name)
    if not q:
        return None
    rows = {_norm(r[0]): r for r in SHIP_INTEL}
    best = None
    if q in rows:
        best = rows[q]
    if best is None:
        # containment: the intel name's words all appear in the query (longest wins)
        cands = [k for k in rows if k and all(w in q.split() for w in k.split())]
        if cands:
            best = rows[max(cands, key=len)]
    if best is None:
        for alias, target in sorted(_ALIASES.items(), key=lambda kv: -len(kv[0])):
            if re.search(r"\b" + re.escape(alias) + r"\b", q):
                best = next((r for r in SHIP_INTEL if r[0] == target), None)
                if best:
                    break
    if best is None:
        m = difflib.get_close_matches(q, list(rows), n=1, cutoff=0.72)
        if m:
            best = rows[m[0]]
    if best is None:
        qt = set(q.split())
        scored = []
        for k, r in rows.items():
            kt = set(k.split())
            if kt:
                scored.append((len(qt & kt) / len(kt | qt), r))
        scored.sort(key=lambda x: -x[0])
        if scored and scored[0][0] >= 0.5:
            best = scored[0][1]
    if best is None:
        return None
    n, cls, sh, scm, nav, prof, note, scu = best
    return {"name": n, "class": cls, "shields": sh, "scm": scm, "nav": nav, "profile": prof, "note": note,
            "cargo_scu": scu, "query": str(name)}


def ship_names() -> list[str]:
    return [r[0] for r in SHIP_INTEL]


def ship_cargo_scu(name: str):
    info = ship_intel(name)
    return info.get("cargo_scu") if info else None


# --------------------------------------------------------------------------- range delta
CLOSING, OPENING, HOLDING, UNKNOWN = "CLOSING", "OPENING", "HOLDING", "—"


class RangeDeltaTracker:
    """Smooth closing / opening rate from (t, distance_m) samples. Negative = closing."""

    def __init__(self, window_s=4.0, deadband_ms=15.0):
        self.window_s = float(window_s)
        self.deadband = float(deadband_ms)
        self.samples: deque = deque()
        self.target_key = None

    def reset(self):
        self.samples.clear()

    def add(self, t: float, distance_m, target_key=None):
        d = _num(distance_m)
        if target_key is not None and target_key != self.target_key:
            self.samples.clear()
            self.target_key = target_key
        if d is None or d < 0:
            return
        if self.samples and t < self.samples[-1][0]:
            return
        if self.samples and t == self.samples[-1][0]:
            t = t + 0.001
        # target swap / teleport: a jump bigger than 20 km between samples resets the track
        if self.samples and abs(d - self.samples[-1][1]) > 20000:
            self.samples.clear()
        self.samples.append((float(t), d))
        while len(self.samples) > 2 and t - self.samples[0][0] > self.window_s:
            self.samples.popleft()

    def rate(self):
        """Least-squares slope in m/s, or None with too little data."""
        pts = list(self.samples)
        if len(pts) < 2 or pts[-1][0] - pts[0][0] < 0.5:
            return None
        n = len(pts)
        mt = sum(p[0] for p in pts) / n
        md = sum(p[1] for p in pts) / n
        den = sum((p[0] - mt) ** 2 for p in pts)
        if den <= 0:
            return None
        return sum((p[0] - mt) * (p[1] - md) for p in pts) / den

    def state(self) -> str:
        r = self.rate()
        if r is None:
            return UNKNOWN
        if r <= -self.deadband:
            return CLOSING
        if r >= self.deadband:
            return OPENING
        return HOLDING

    def distance(self):
        return self.samples[-1][1] if self.samples else None


class RangeAudioGate:
    """Decides when to announce 'Target closing' / 'Target opening': only on a state transition into
    CLOSING/OPENING (or a significant surge), never inside the cooldown, never while Betty is muted."""

    SURGE_MS = 60.0

    def __init__(self, cooldown_s=9.0):
        self.enabled = False                  # opt-in, OFF at start
        self.cooldown_s = float(cooldown_s)
        self.last_state = UNKNOWN
        self.last_spoken_t = -1e9
        self.last_spoken_rate = 0.0
        self.spoken: list[str] = []

    def set_enabled(self, on: bool):
        self.enabled = bool(on)
        self.last_state = UNKNOWN

    def check(self, state: str, rate, now: float, muted: bool = False):
        prev, self.last_state = self.last_state, state
        if not self.enabled or muted or state not in (CLOSING, OPENING):
            return None
        r = abs(_num(rate) or 0.0)
        transition = state != prev
        surge = state == prev and r - abs(self.last_spoken_rate) >= self.SURGE_MS and now - self.last_spoken_t >= self.cooldown_s * 2
        if not (transition or surge):
            return None
        if now - self.last_spoken_t < self.cooldown_s:
            return None
        self.last_spoken_t = now
        self.last_spoken_rate = r
        phrase = "Target closing" if state == CLOSING else "Target opening"
        self.spoken.append(phrase)
        return phrase


def speak_async(text: str) -> None:
    """Speak a short notice off the UI thread: Windows SAPI, else a soft tone via winsound. Never raises."""
    def run():
        try:
            if os.name == "nt":
                try:
                    import comtypes.client  # type: ignore
                    comtypes.client.CreateObject("SAPI.SpVoice").Speak(text)
                    return
                except Exception:
                    pass
                try:
                    import subprocess
                    safe = re.sub(r"[^A-Za-z ]", "", text)
                    subprocess.run(["powershell", "-NoProfile", "-Command",
                                    "Add-Type -AssemblyName System.Speech; "
                                    "$s=New-Object System.Speech.Synthesis.SpeechSynthesizer; "
                                    f"$s.Speak('{safe}')"], timeout=8, creationflags=0x08000000,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    return
                except Exception:
                    pass
                try:
                    import winsound
                    winsound.Beep(880 if "closing" in text.lower() else 520, 180)
                except Exception:
                    pass
        except Exception:
            pass
    threading.Thread(target=run, daemon=True).start()


def fmt_distance(m) -> str:
    d = _num(m)
    if d is None:
        return "—"
    if d >= 1000:
        return f"{d / 1000:.1f} km"
    return f"{int(round(d))} m"
