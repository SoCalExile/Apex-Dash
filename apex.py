"""Apex Dynamics dash: server-side helpers for the 5.0 PTU telemetry feed.

- T: read flat telemetry state with either proto snake_case or JSON camelCase paths
- SpeedWall: learns each ship's max speed while boosting, CALIBRATE flow, manual override, warning threshold
- Betty: cockpit voice alerts (wav files in sounds/, played on this PC), cooldowns, global mute
- MiningPower: laser power slider (telemetry has no laser power value -> estimated position + wheel steps)
"""
from __future__ import annotations

import json
import logging
import os
import queue
import re
import threading
import time
from pathlib import Path

log = logging.getLogger("sc-dash.apex")
HERE = Path(__file__).resolve().parent


def _snake(s: str) -> str:
    return re.sub(r"(?<!^)(?=[A-Z])", "_", s).lower()


class T:
    """Telemetry view over the hub's flat state."""

    def __init__(self, state: dict):
        self.s = state or {}

    @classmethod
    def nested(cls, frame: dict, prefix: str = ""):
        """Build from a nested proto-dict frame (flattens to dotted keys like the hub does)."""
        flat = {}

        def walk(d, pre):
            for k, v in d.items():
                key = pre + k
                if isinstance(v, dict):
                    walk(v, key + ".")
                else:
                    flat[key] = v
        walk(frame or {}, prefix)
        return cls(flat)

    def get(self, path: str, default=None):
        if path in self.s:
            return self.s[path]
        sp = ".".join(_snake(p) for p in path.split("."))
        return self.s.get(sp, default)

    def num(self, path, default=None):
        v = self.get(path)
        if v is None:
            # Gauge {current,max}
            c = self.get(path + ".current")
            return float(c) if isinstance(c, (int, float)) else default
        return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else default

    def frac(self, path):
        """Gauge or plain value -> 0..1 fraction (None if missing)."""
        c, m = self.get(path + ".current"), self.get(path + ".max")
        if isinstance(c, (int, float)) and isinstance(m, (int, float)) and m:
            return max(0.0, min(1.5, c / m))
        v = self.get(path)
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            return v / 100.0 if v > 1.5 else float(v)
        return None

    def enum(self, path):
        v = self.get(path)
        if v is None:
            return None
        return str(v).upper()

    def bool(self, path):
        v = self.get(path)
        if isinstance(v, dict):
            return None
        if v is None:
            # Availability {enabled, active}
            a = self.get(path + ".active")
            return None if a is None else bool(a)
        return bool(v)


def annun_level(v) -> int:
    """0 nominal/off, 1 minor, 2 major."""
    if v is None:
        return 0
    s = str(v).upper()
    if s.isdigit():
        n = int(s)
        return 2 if n in (5, 6) else 1 if n in (3, 4) else 0
    return 2 if "MAJOR" in s else 1 if "MINOR" in s else 0


def operator_mode(t: T):
    v = t.get("actor.state.operatorMode")
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return {1: "INACTIVE", 2: "FLIGHT", 3: "COMBAT", 4: "TURRET", 5: "MISSILE", 6: "SCANNING", 7: "MINING",
                8: "QUANTUM_NAVIGATION", 9: "REFUEL", 11: "SALVAGE"}.get(int(v))
    return str(v).upper().replace("ACTOR_OPERATOR_MODE_", "") or None


# --------------------------------------------------------------------------- speed wall
class SpeedWall:
    def __init__(self, path: Path = HERE / "speedwall.json", say=None):
        self.path, self.say = path, say or (lambda *_: None)
        self.data = {"threshold": 0.90, "ships": {}}
        try:
            self.data.update(json.loads(path.read_text(encoding="utf-8")))
        except Exception:
            pass
        self.armed = False
        self._hist: list[tuple[float, float]] = []

    def save(self):
        try:
            self.path.write_text(json.dumps(self.data, indent=1), encoding="utf-8")
        except Exception as e:
            log.warning("speedwall save failed: %s", e)

    def ship(self, cls):
        return self.data["ships"].setdefault(cls or "unknown", {"learned": 0.0, "manual": None})

    def max_for(self, cls):
        s = self.data["ships"].get(cls or "unknown") or {}
        return float(s.get("manual") or s.get("learned") or 0.0)

    def set_threshold(self, v):
        self.data["threshold"] = max(0.80, min(0.98, float(v)))
        self.save()

    def set_manual(self, cls, v):
        self.ship(cls)["manual"] = float(v) if v else None
        self.save()

    def arm(self):
        self.armed, self._hist = True, []

    def update(self, cls, speed, boosting, now=None):
        """Learn while boosting; finish a calibration when the speed plateaus. -> 'calibrated' or None."""
        now = time.monotonic() if now is None else now
        if not cls or speed is None:
            return None
        s = self.ship(cls)
        if boosting and speed > s["learned"] + 0.5 and speed < 3000:
            s["learned"] = round(float(speed), 1)
            self._dirty = True
        if not self.armed:
            if getattr(self, "_dirty", False) and int(now) % 10 == 0:
                self._dirty = False
                self.save()
            return None
        if not boosting:
            self._hist = []
            return None
        self._hist.append((now, float(speed)))
        self._hist = [(t, v) for t, v in self._hist if now - t <= 2.5]
        if len(self._hist) >= 6 and now - self._hist[0][0] >= 2.0:
            vs = [v for _, v in self._hist]
            if max(vs) > 20 and (max(vs) - min(vs)) <= 0.006 * max(vs):
                s["learned"] = round(max(vs), 1)
                s["calibrated_at"] = time.strftime("%Y-%m-%d %H:%M")
                self.armed = False
                self.save()
                self.say("calibrated")
                return "calibrated"
        return None

    def snapshot(self, cls, speed):
        m = self.max_for(cls)
        thr = self.data["threshold"]
        return {"ship": cls, "max": m, "learned": self.ship(cls)["learned"] if cls else 0,
                "manual": (self.data["ships"].get(cls) or {}).get("manual") if cls else None,
                "threshold": thr, "armed": self.armed,
                "frac": (speed / m) if (m and speed is not None) else None,
                "warn": bool(m and speed is not None and speed >= thr * m)}


# --------------------------------------------------------------------------- Betty
ALERTS = {
    # id: (spoken text for TTS, cooldown s)
    "pull_up": ("Pull up. Pull up.", 4),
    "terrain": ("Terrain. Terrain.", 6),
    "sink_rate": ("Sink rate.", 8),
    "gear_up": ("Landing gear.", 12),
    "bingo_fuel": ("Bingo fuel.", 60),
    "qt_fuel_low": ("Quantum fuel low.", 120),
    "missile": ("Missile. Missile.", 5),   # toggle id only: gates missile_em/ir/cs countermeasure callouts, never spoken,
    "hit": ("Taking damage.", 10),
    "proximity": ("Proximity.", 10),
    "radar": ("Radar warning.", 20),
    "power": ("Power failure.", 20),
    "weapons": ("Weapons fault.", 20),
    "thrusters": ("Thruster fault.", 20),
    "shield_fault": ("Shield fault.", 20),
    "coolers": ("Overheat.", 20),
    "quantum": ("Quantum drive fault.", 20),
    "over_g": ("Over G.", 6),
    "boost_critical": ("Boost critical.", 10),
    "hull_50": ("Hull fifty percent.", 60),
    "hull_25": ("Hull twenty five percent.", 30),
    "shields_down": ("Shields down.", 15),
    "crimestat": ("Crime stat.", 30),
    "health_low": ("Health low.", 30),
    "body_temp": ("Body temperature.", 60),
    "door_open": ("Door open.", 30),
    "speed_wall": ("Approaching speed wall.", 10),
    "calibrated": ("Calibrated.", 1),
    "mining_mode": ("Mining mode.", 5),
    "interdiction": ("Quantum interdiction detected.", 8),   # Game.log quantum interdiction / dampening notice
}
ANNUN = {"hit": "hit", "prox": "proximity", "radr": "radar", "pwr": "power",
         "wpn": "weapons", "thr": "thrusters", "shld": "shield_fault", "cool": "coolers", "qdrv": "quantum"}


# Mode presets: the callouts each one KEEPS on (everything else in ALERTS goes into betty.json "disabled").
PRESETS = {
    "all": None,     # every callout on
    "combat": {      # combat + flight safety; drops housekeeping chatter (gear, doors, body temp, mining mode, QT fuel, speed wall)
        "pull_up", "terrain", "sink_rate", "bingo_fuel", "missile", "hit", "proximity", "radar", "power", "weapons",
        "thrusters", "shield_fault", "coolers", "quantum", "over_g", "boost_critical", "hull_50", "hull_25",
        "shields_down", "crimestat", "health_low", "calibrated", "interdiction"},
    "mining_quiet": {  # no combat chatter; keeps terrain / collision / fuel / hull / systems and the mining ones
        "pull_up", "terrain", "sink_rate", "gear_up", "bingo_fuel", "qt_fuel_low", "proximity", "power", "thrusters",
        "coolers", "quantum", "hull_50", "hull_25", "health_low", "mining_mode", "calibrated"},
    "essentials": {  # only what can kill you or strand you
        "pull_up", "terrain", "sink_rate", "missile", "proximity", "power", "shield_fault", "shields_down",
        "hull_50", "hull_25", "health_low", "bingo_fuel", "interdiction"},
}
PRESET_LABELS = {"all": "ALL ON", "combat": "COMBAT", "mining_quiet": "MINING QUIET", "essentials": "ESSENTIALS ONLY"}


def preset_disabled(name: str) -> list[str]:
    keep = PRESETS.get(name)
    return [] if keep is None else [a for a in ALERTS if a not in keep]


def scale_wav(data: bytes, volume: int) -> bytes:
    """A wav file's bytes with its 16-bit PCM samples scaled to volume % (stdlib only, for winsound SND_MEMORY)."""
    import array, io, sys, wave
    with wave.open(io.BytesIO(data)) as w:
        params = w.getparams()
        frames = w.readframes(w.getnframes())
    if params.sampwidth != 2:
        return data
    a = array.array("h")
    a.frombytes(frames)
    if sys.byteorder == "big":
        a.byteswap()
    k = max(0, min(100, int(volume))) / 100.0
    a = array.array("h", (max(-32768, min(32767, int(x * k))) for x in a))
    if sys.byteorder == "big":
        a.byteswap()
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setparams(params)
        w.writeframes(a.tobytes())
    return out.getvalue()


# Betty voices (Piper). "kristin" is the default Betty voice; "amy" is the original. Layout on disk:
#   amy standard  sounds/<id>.wav
#   other voices  sounds/<voice>/standard/<id>.wav
VOICES = {
    "amy": "Amy (US)", "kristin": "Kristin (US)", "cheetah": "Cheetah (US)", "zira": "Zira (US)",
    "alba": "Alba (UK)",
    "erika": "Erika (DE)", "maria": "Maria (IT)", "anna": "Anna (PL)",
    "sheila": "Sheila (AU)",
    "dry_ai": "Dry AI", "dispatch": "Dispatch", "wso": "WSO",
    "hornet": "Hornet (F/A-18)",
}
PACKS = ("standard",)   # Unhinged pack removed; old "unhinged" settings fall back to standard
LEGACY_ROOT_VOICE = "amy"   # Amy's clips are stored in sounds/ root
DEFAULT_VOICE = "kristin"   # default Betty voice (amy clips live in sounds/ root, others in sounds/<voice>/)


def sound_file(folder: Path, aid: str, pack: str = "standard", voice: str = DEFAULT_VOICE) -> Path:
    """The wav to play for a callout: the chosen voice + pack, falling back to that voice's standard pack,
    then the default voice's pack, then the default voice's standard sound."""
    folder = Path(folder)
    voice = voice if voice in VOICES else DEFAULT_VOICE
    pack = pack if pack in PACKS else "standard"
    tries = [(voice, pack)] + ([(voice, "standard")] if pack != "standard" else [])
    if voice != DEFAULT_VOICE:
        tries += [(DEFAULT_VOICE, pack)] + ([(DEFAULT_VOICE, "standard")] if pack != "standard" else [])
    for v, p in tries:
        if v == LEGACY_ROOT_VOICE:
            f = folder / f"{aid}.wav"
        else:
            f = folder / v / p / f"{aid}.wav"
        if f.exists():
            return f
    # last resort: the original Amy clip in sounds/ root
    return folder / f"{aid}.wav" if (folder / f"{aid}.wav").exists() else folder / DEFAULT_VOICE / "standard" / f"{aid}.wav"


class Player:
    """Plays wav files on this PC, one at a time (winsound, stdlib). No-op elsewhere.
    volume (0-100, a callable or a number): 100 plays the file as is; lower scales the samples in memory
    (winsound has no volume control) and plays them with SND_MEMORY."""

    def __init__(self, folder: Path = HERE / "sounds", volume=100, pick=None):
        self.folder = folder
        self.volume = volume
        self.pick = pick            # callable -> (pack, voice); None = standard / default voice
        self._cache: dict = {}
        self.q: queue.Queue = queue.Queue(maxsize=8)
        self.played: list[str] = []
        threading.Thread(target=self._run, daemon=True).start()

    def play(self, alert_id):
        try:
            self.q.put_nowait(alert_id)
        except queue.Full:
            pass

    def _run(self):
        try:
            import winsound
        except ImportError:
            winsound = None
        while True:
            aid = self.q.get()
            f = self.sound_path(aid)
            vol = self.current_volume()
            self.played.append(aid)
            if winsound and f.exists() and vol > 0:
                try:
                    if vol >= 100:
                        winsound.PlaySound(str(f), winsound.SND_FILENAME | winsound.SND_NODEFAULT)
                    else:
                        winsound.PlaySound(self.scaled(aid, vol), winsound.SND_MEMORY | winsound.SND_NODEFAULT)
                except Exception as e:
                    log.warning("sound %s: %s", aid, e)

    def current_volume(self) -> int:
        try:
            v = self.volume() if callable(self.volume) else self.volume
            return max(0, min(100, int(v)))
        except Exception:
            return 100

    def sound_path(self, aid: str) -> Path:
        try:
            pack, voice = self.pick() if self.pick else ("standard", DEFAULT_VOICE)
        except Exception:
            pack, voice = "standard", DEFAULT_VOICE
        return sound_file(self.folder, aid, pack, voice)

    def scaled(self, aid: str, vol: int) -> bytes:
        f = self.sound_path(aid)
        k = (str(f), vol)
        if k not in self._cache:
            if len(self._cache) > 200:
                self._cache.clear()
            self._cache[k] = scale_wav(f.read_bytes(), vol)
        return self._cache[k]


def _wingman_speaking() -> bool:
    try:
        import wingman_bridge
        return bool(wingman_bridge.should_mute_betty())
    except Exception:
        return False


class Betty:
    def __init__(self, player=None, cfg_path: Path = HERE / "betty.json"):
        # new keys (volume, preset) merge into an existing betty.json with these defaults; nothing else is touched
        self.cfg = {"muted": False, "disabled": [], "cooldowns": {}, "volume": 100, "preset": "all", "pack": "standard", "voice": DEFAULT_VOICE}
        self.cfg_path = cfg_path
        loaded = {}
        try:
            loaded = json.loads(cfg_path.read_text(encoding="utf-8"))
            self.cfg.update(loaded)
        except Exception:
            pass
        if "preset" not in loaded:             # a betty.json from before presets: its disabled list is a hand-made one
            self.cfg["preset"] = "custom" if self.cfg.get("disabled") else "all"
        self.cfg["disabled"] = [a for a in (self.cfg.get("disabled") or []) if isinstance(a, str)]
        self.cfg["volume"] = self._vol(self.cfg.get("volume"))
        if self.cfg.get("preset") not in PRESETS:
            self.cfg["preset"] = "custom" if self.cfg["disabled"] else "all"
        if self.cfg.get("pack") not in PACKS:
            self.cfg["pack"] = "standard"
        if self.cfg.get("voice") not in VOICES:
            self.cfg["voice"] = DEFAULT_VOICE
        self.player = player or Player(volume=lambda: self.cfg["volume"],
                                       pick=lambda: (self.cfg["pack"], self.cfg["voice"]))
        self.last: dict[str, float] = {}
        self.prev: dict = {}
        self.active: list[str] = []

    def save(self):
        try:
            self.cfg_path.write_text(json.dumps(self.cfg, indent=1), encoding="utf-8")
        except Exception:
            pass

    @staticmethod
    def _vol(v) -> int:
        try:
            return max(0, min(100, int(round(float(v)))))
        except (TypeError, ValueError):
            return 100

    def set_volume(self, v):
        self.cfg["volume"] = self._vol(v)
        self.save()

    def set_enabled(self, aid, on: bool):
        if aid not in ALERTS:
            return False
        dis = [a for a in self.cfg["disabled"] if a != aid]
        if not on:
            dis.append(aid)
        self.cfg["disabled"] = [a for a in ALERTS if a in dis] + [a for a in dis if a not in ALERTS]
        self.cfg["preset"] = next((n for n in PRESETS if sorted(preset_disabled(n)) == sorted(self.cfg["disabled"])), "custom")
        self.save()
        return True

    def set_preset(self, name):
        if name not in PRESETS:
            return False
        self.cfg["disabled"] = preset_disabled(name)
        self.cfg["preset"] = name
        self.save()
        return True

    def set_pack(self, pack) -> bool:
        if pack not in PACKS:
            return False
        self.cfg["pack"] = pack
        self.save()
        return True

    def set_voice(self, voice) -> bool:
        if voice not in VOICES:
            return False
        self.cfg["voice"] = voice
        self.save()
        return True

    def snapshot(self) -> dict:
        return {"disabled": list(self.cfg["disabled"]), "volume": self.cfg["volume"], "preset": self.cfg["preset"],
                "pack": self.cfg["pack"], "voice": self.cfg["voice"]}

    def set_muted(self, on):
        self.cfg["muted"] = bool(on)
        self.save()

    INTERDICT_FRESH_S = 15.0     # only call out an interdiction notice from the last 15 s

    def check_interdiction(self, combat, demo: bool = False, wall_now=None) -> bool:
        """Speak 'Quantum interdiction detected' once per fresh Game.log interdiction notice (never in Demo mode)."""
        import time as _t
        if demo or not isinstance(combat, dict):
            return False
        it = combat.get("interdicted")
        try:
            ts = float(it.get("ts_unix")) if isinstance(it, dict) and it.get("ts_unix") else None
        except (TypeError, ValueError):
            ts = None
        if ts is None:
            return False
        last = getattr(self, "_last_interdict_ts", None)
        if last is None:                      # first look: remember whatever is already in the log, don't replay old notices
            self._last_interdict_ts = ts
            age = (_t.time() if wall_now is None else wall_now) - ts
            if not (-5.0 <= age <= self.INTERDICT_FRESH_S):
                return False
        elif ts <= last:
            return False
        else:
            age = (_t.time() if wall_now is None else wall_now) - ts
            self._last_interdict_ts = ts
            if not (-5.0 <= age <= self.INTERDICT_FRESH_S):
                return False
        self._last_interdict_ts = ts
        return self.say("interdiction")

    def say(self, aid, now=None):
        now = time.monotonic() if now is None else now
        if _wingman_speaking():          # optional Wingman AI bridge: hold the callout (no cooldown) while Wingman talks
            return False
        cd = float(self.cfg["cooldowns"].get(aid, ALERTS.get(aid, ("", 10))[1]))
        if now - self.last.get(aid, -1e9) < cd:
            return False
        self.last[aid] = now
        if self.cfg["muted"] or aid in self.cfg["disabled"]:
            return False
        self.player.play(aid)
        return True

    def evaluate(self, t: T, wall: dict | None = None, now=None) -> list[str]:
        """Check all conditions; speak the ones that fire. Returns active alert ids."""
        now = time.monotonic() if now is None else now
        act = []
        P = "vehicle.state."
        in_ship = t.get(P + "name") not in (None, "")
        landed = bool(t.get(P + "flight.state.isLanded"))
        spd = t.num(P + "flight.instruments.speed")
        ralt = t.num(P + "flight.instruments.radarAltitude")
        vsi = t.num(P + "flight.instruments.verticalSpeedIndicator")
        gear = t.enum(P + "flight.state.gear") or ""
        gear_down = ("DEPLOYED" in gear) or ("DEPLOYING" in gear) or gear.endswith("_DOWN")
        if in_ship and not landed and not gear_down and ralt is not None and vsi is not None and vsi < -1:
            tti = ralt / max(0.1, -vsi)
            if ralt < 250 and tti < 4:
                act.append("pull_up")
            elif ralt < 600 and tti < 9:
                act.append("terrain")
            elif ralt < 800 and vsi < -30:
                act.append("sink_rate")
        if (in_ship and not landed and ralt is not None and ralt < 40 and spd is not None and spd < 60
                and vsi is not None and vsi < -0.5 and ("RETRACT" in gear)):
            act.append("gear_up")
        h2 = t.frac(P + "flight.instruments.hydrogenFuel")
        if in_ship and h2 is not None and 0 < h2 < 0.15:
            act.append("bingo_fuel")
        qt = t.frac(P + "flight.instruments.quantumFuel")
        if in_ship and qt is not None and 0 < qt < 0.15:
            act.append("qt_fuel_low")
        for k, aid in ANNUN.items():
            lvl = annun_level(t.get(P + "annunciators." + k))
            if lvl == 2 and self.prev.get(k, 0) < 2:
                if not (gear_down and aid == "proximity"):
                    act.append(aid)
            self.prev[k] = lvl
        g = t.num(P + "flight.instruments.gMeter")
        gmax = t.num(P + "flight.instruments.gMeter.max")
        if g is not None and ((gmax and abs(g) >= gmax * 0.97) or abs(g) >= 9.0):
            act.append("over_g")
        if t.get(P + "flight.instruments.boost.critical") is True:
            act.append("boost_critical")
        hull = t.frac(P + "health")
        ph = self.prev.get("hull")
        if hull is not None:
            if hull <= 0.25 and (ph is None or ph > 0.25):
                act.append("hull_25")
            elif hull <= 0.50 and (ph is None or ph > 0.50):
                act.append("hull_50")
            self.prev["hull"] = hull
        sh = t.frac(P + "shields.level")
        ps = self.prev.get("shields")
        if sh is not None:
            if sh <= 0.02 and ps is not None and ps > 0.05:
                act.append("shields_down")
            self.prev["shields"] = sh
        cs = t.num("actor.state.crimeStat")
        if cs is not None:
            if cs > (self.prev.get("cs") or 0):
                act.append("crimestat")
            self.prev["cs"] = cs
        hp = t.frac("actor.vitals.health")
        if hp is not None and 0 < hp < 0.30:
            act.append("health_low")
        bt = t.num("actor.vitals.bodyTemperature")
        if bt is not None and bt != 0 and (bt < 33.0 or bt > 40.0):
            act.append("body_temp")
        door = t.enum(P + "doors.openState") or ""
        door_flying = bool(in_ship and door.endswith("OPENED"))
        if door_flying:
            act.append("door_open")
        if wall and wall.get("warn"):
            act.append("speed_wall")
        prev_active = set(self.active or ())
        for a in act:
            if a == "door_open" and "door_open" in prev_active:
                continue       # warn once when taking off with a door open; don't nag repeatedly
            self.say(a, now)
        self.active = act
        return act


# --------------------------------------------------------------------------- mining laser power
class MiningPower:
    """Telemetry has no mining laser power value (5.0 PTU field reference), so the slider keeps an
    estimated position and sends wheel notches (mining_power_up / mining_power_down binds).
    RESYNC drives it to 0 with extra notches. If a telemetry field ever appears it is used instead."""

    def __init__(self, keys, steps: int = 20):
        self.keys, self.steps = keys, max(1, int(steps))
        self.pos = 0
        self.synced = False

    def telemetry_value(self, state: dict):
        for k, v in (state or {}).items():
            kl = k.lower()
            if "mining" in kl and ("power" in kl or "throttle" in kl) and isinstance(v, (int, float)):
                return float(v) if v <= 1.0 else float(v) / 100.0
        return None

    async def set_pct(self, pct: float):
        want = round(max(0.0, min(100.0, float(pct))) / 100.0 * self.steps)
        delta = want - self.pos
        if delta == 0 or self.keys is None:
            return True, "no change" if self.keys else "keypress fallback is off"
        ok, text = await self.keys.press("mining_power_up" if delta > 0 else "mining_power_down", abs(delta))
        if ok:
            self.pos = want
        return ok, text

    async def resync(self):
        if self.keys is None:
            return False, "keypress fallback is off"
        ok, text = await self.keys.press("mining_power_down", self.steps + 3)
        if ok:
            self.pos, self.synced = 0, True
        return ok, text

    def snapshot(self, state=None):
        tv = self.telemetry_value(state)
        if tv is not None:
            return {"pct": round(tv * 100), "source": "telemetry", "steps": self.steps}
        return {"pct": round(100 * self.pos / self.steps), "source": "estimated", "synced": self.synced,
                "steps": self.steps}


# --------------------------------------------------------------------------- loop + ws glue
class Apex:
    def __init__(self, hub, steps=20):
        self.hub = hub
        self.betty = Betty()
        self.wall = SpeedWall(say=self.betty.say)
        self.mining = MiningPower(getattr(hub, "keys", None), steps)
        self._op = None
        try:
            import missile_detector as md
            self.missile = md.MissileDetector()
            self.missile.on_latch(self._missile_latched)
        except Exception as e:                      # never break Betty/Dash if the detector can't load
            log.warning("missile detector unavailable: %s", e)
            self.missile = None
        self._seeker_spoken = None

    def _missile_latched(self, seeker):
        """Detector thread: speak the seeker once per incoming-missile event (respects mute / disabled missile)."""
        if self._seeker_spoken == seeker:
            return
        self._seeker_spoken = seeker
        b = self.betty
        if b.cfg["muted"] or "missile" in b.cfg["disabled"]:
            return
        b.player.play("missile_" + str(seeker).lower())

    def tick(self, now=None):
        t = T(self.hub.state)
        P = "vehicle.state."
        cls = t.get(P + "className") or t.get(P + "name")
        spd = t.num(P + "flight.instruments.speed")
        boost = bool(t.get(P + "flight.instruments.boost.engaged"))
        self.wall.update(cls, spd, boost, now)
        wall = self.wall.snapshot(cls, spd)
        tel_op = operator_mode(t)
        manual = getattr(self.hub, "manual_mode", None)
        op = tel_op or manual                       # no operatorMode in telemetry -> the dash's FLIGHT/MINING toggle
        if op == "MINING" and self._op != "MINING":
            self.betty.say("mining_mode", now)
        self._op = op
        alerts = self.betty.evaluate(t, wall, now)
        try:                                  # backup poll (bridge also calls this the moment Game.log changes)
            gl = getattr(self.hub, "gamelog", None)
            if gl is not None:
                d = getattr(self.hub, "demo", None)
                demo_on = bool(d is not None and (d.status() or {}).get("active"))
                if self.betty.check_interdiction(gl.snapshot(demo=demo_on), demo=demo_on):
                    alerts = list(alerts) + ["interdiction"]
        except Exception as e:
            log.debug("interdiction check: %s", type(e).__name__)
        live = (getattr(self.hub, "status", None) or {}).get("level") == "live"
        seeker = {"missile_seeker": None, "missile_seeker_conf": 0.0, "missile_warning": False}
        if self.missile is not None:
            try:
                self.missile.update_state(self.hub.state)
                seeker = self.missile.snapshot()
                if not seeker["missile_warning"]:
                    self._seeker_spoken = None
            except Exception as e:
                log.warning("missile detector: %s", e)
        return {"type": "apex", "wall": wall, "alerts": alerts, "muted": self.betty.cfg["muted"], **seeker,
                "betty": self.betty.snapshot(), "op": op, "manual_mode": manual, "op_source": "telemetry" if tel_op else ("manual" if manual else None),
                "telemetry": bool(live), "mining_power": self.mining.snapshot(self.hub.state)}

    async def loop(self, hz=5.0):
        import asyncio
        last = None
        while True:
            await asyncio.sleep(1.0 / hz)
            try:
                msg = self.tick()
            except Exception as e:
                log.warning("apex tick: %s", e)
                continue
            if msg != last:
                self.hub.apex = msg
                self.hub.broadcast(msg)
                last = msg

    async def handle(self, data: dict):
        """ws message type 'apex' -> (ok, text)."""
        cmd = data.get("cmd")
        t = T(self.hub.state)
        cls = t.get("vehicle.state.className") or t.get("vehicle.state.name")
        if cmd == "mode":                    # manual FLIGHT / MINING (used when telemetry sends no operatorMode)
            m = str(data.get("mode") or "").upper()
            if m not in ("FLIGHT", "MINING", ""):
                return False, f"unknown mode {m!r}"
            self.hub.manual_mode = m or None
            return True, f"mode set to {m or 'auto'} (manual)"
        if cmd == "mute":
            self.betty.set_muted(bool(data.get("on")))
            return True, "Betty muted" if data.get("on") else "Betty on"
        if cmd == "betty_toggle":
            aid, on = str(data.get("id") or ""), bool(data.get("on"))
            return (self.betty.set_enabled(aid, on), f"Betty {aid} {'on' if on else 'off'}") if aid in ALERTS else (False, f"unknown callout {aid!r}")
        if cmd == "betty_preset":
            ok = self.betty.set_preset(str(data.get("name") or ""))
            return ok, f"Betty preset {data.get('name')}" if ok else f"unknown preset {data.get('name')!r}"
        if cmd == "betty_volume":
            self.betty.set_volume(data.get("value", 100))
            if data.get("test"):
                self.betty.player.play(str(data.get("id") or "calibrated"))
            return True, f"Betty volume {self.betty.cfg['volume']}%"
        if cmd == "betty_pack":
            ok = self.betty.set_pack(str(data.get("name") or ""))
            if ok:
                self.betty.player.play("calibrated")
            return ok, f"Betty line pack {self.betty.cfg['pack']}" if ok else f"unknown line pack {data.get('name')!r}"
        if cmd == "betty_voice":
            ok = self.betty.set_voice(str(data.get("name") or ""))
            if ok:
                self.betty.player.play("pull_up")
            return ok, f"Betty voice {VOICES.get(self.betty.cfg['voice'])}" if ok else f"unknown voice {data.get('name')!r}"
        if cmd == "calibrate":
            self.wall.arm()
            return True, "speed wall calibration armed: boost to max speed"
        if cmd == "wall_threshold":
            self.wall.set_threshold(data.get("value", 0.9))
            return True, f"speed wall warning at {round(self.wall.data['threshold'] * 100)}%"
        if cmd == "wall_manual":
            self.wall.set_manual(cls, data.get("value"))
            return True, f"speed wall for {cls}: {data.get('value') or 'learned'}"
        if cmd == "mining_power":
            return await self.mining.set_pct(data.get("value", 0))
        if cmd == "mining_resync":
            return await self.mining.resync()
        if cmd == "test_voice":
            self.betty.player.play(str(data.get("id") or "calibrated"))
            return True, "playing"
        return False, f"unknown apex command {cmd!r}"


# --------------------------------------------------------------------------- demo feed (5.0 shape)
def demo_frame(t: float, op: str = "FLIGHT") -> dict:
    """A fake TelemetryStreamResponse in the 5.0 PTU shape (proto snake_case names)."""
    import math
    spd = 180 + 40 * math.sin(t / 6)
    boost = (int(t) % 30) < 4
    ann = {k: "ANNUNCIATOR_STATE_NOMINAL" for k in ANNUN}
    if (int(t) % 45) in range(30, 33):
        ann["misl"] = "ANNUNCIATOR_STATE_MAJOR_FLASHING"
    ann["cool"] = "ANNUNCIATOR_STATE_MINOR_ON" if math.sin(t / 9) > 0.8 else "ANNUNCIATOR_STATE_NOMINAL"
    avail = lambda on: {"enabled": True, "active": bool(on)}  # noqa: E731
    return {
        "vehicle": {"state": {
            "name": "MISC Prospector", "class_name": "MISC_Prospector", "manufacturer": "MISC",
            "type": "VEHICLE_TYPE_SPACESHIP", "lights_enabled": True,
            "health": {"current": 0.82, "max": 1.0},
            "doors": {"open_state": "DOOR_OPEN_STATE_CLOSED", "lock_state": "DOOR_LOCK_STATE_LOCKED"},
            "annunciators": ann,
            "flight": {
                "state": {"is_landed": False, "gear": "VEHICLE_COMPONENT_DEPLOYMENT_STATE_RETRACTED",
                          "vtol": "VEHICLE_COMPONENT_DEPLOYMENT_STATE_RETRACTED"},
                "settings": {"ifcs_coupled": avail(True), "ifcs_esp": avail(True), "ifcs_g_safe": avail(True),
                             "ifcs_gravity_compensation": avail(True), "ifcs_cruise_mode": avail(False),
                             "ifcs_speed_limiter": avail(True), "ifcs_proximity_assist": avail(True),
                             "ifcs_stability": avail(True), "ifcs_core": avail(True)},
                "instruments": {"speed": round(spd, 1), "hydrogen_fuel": 0.71, "quantum_fuel": 0.58,
                                "g_meter": {"current": round(1 + 0.6 * math.sin(t), 2), "max": 9.0},
                                "boost": {"engaged": boost, "output": 1.0 if boost else 0.0,
                                          "reserves": round(0.4 + 0.5 * abs(math.sin(t / 15)), 3), "critical": False},
                                "altitude": round(4200 + 300 * math.sin(t / 20)), "radar_altitude": round(850 + 200 * math.sin(t / 20)),
                                "vertical_speed_indicator": round(-6 * math.sin(t / 7), 1), "atmospheric_density": 0.4,
                                "heading": round((t * 3) % 360, 1)}},
            "power": {"powerplants": True, "engines": True, "weapons": False, "coolers": True, "life_support": True,
                      "gravity_generators": True, "sensors": True, "shield_generators": True, "shield_emitters": True},
            "shields": {"level": 0.9},
            "quantum_travel": {"state": "IDLE", "spool_ratio": 0.0, "calibration_ratio": 0.0},
            "master_mode": {"mode": "VEHICLE_MASTER_MODE_SCM", "spooled": True},
        }},
        "actor": {"state": {"locomotion": "ACTOR_LOCOMOTION_STATE_SEATED", "crew_role": "ACTOR_CREW_ROLE_PILOT",
                            "operator_mode": "ACTOR_OPERATOR_MODE_" + op, "crime_stat": 0, "player_name": "SoCalExile"},
                  "vitals": {"health": {"current": 92, "max": 100}, "body_temperature": {"current": 36.9, "max": 45}}},
    }
