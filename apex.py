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
        self._intel_cache: dict = {}

    def save(self):
        try:
            self.path.write_text(json.dumps(self.data, indent=1), encoding="utf-8")
        except Exception as e:
            log.warning("speedwall save failed: %s", e)

    def ship(self, cls):
        return self.data["ships"].setdefault(cls or "unknown", {"learned": 0.0, "manual": None})

    def intel_default(self, cls):
        """Ship-intel SCM speed (m/s) used as the AUTO Speed Wall until this ship is calibrated / learned."""
        if not cls or cls == "unknown":
            return 0.0
        k = str(cls)
        if k in self._intel_cache:
            return self._intel_cache[k]
        val = 0.0
        try:
            import tactical_tools as tt
            info = tt.ship_intel(k)
            if info and info.get("scm"):
                val = float(info["scm"])
        except Exception:
            val = 0.0
        self._intel_cache[k] = val
        return val

    def source_for(self, cls):
        """'manual' | 'learned' | 'auto' (ship intel) | '' (nothing known)."""
        s = self.data["ships"].get(cls or "unknown") or {}
        if s.get("manual"):
            return "manual"
        learned = float(s.get("learned") or 0.0)
        intel = float(self.intel_default(cls) or 0.0)
        if s.get("calibrated_at") and learned:
            return "learned"
        if intel and intel >= learned:
            return "auto"
        return "learned" if learned else ""

    def max_for(self, cls):
        s = self.data["ships"].get(cls or "unknown") or {}
        if s.get("manual"):
            return float(s["manual"])
        learned = float(s.get("learned") or 0.0)
        if s.get("calibrated_at") and learned:
            return learned
        # not calibrated yet: ship-intel default (never written to speedwall.json), unless a boost
        # already went faster than that default (then the observed speed is the better max)
        return max(learned, float(self.intel_default(cls) or 0.0))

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
        src = self.source_for(cls)
        return {"ship": cls, "max": m, "source": src, "auto": src == "auto",
                "intel": self.intel_default(cls) if cls else 0,
                "learned": self.ship(cls)["learned"] if cls else 0,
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
    "radar": ("Radar offline.", 20),
    "power": ("Power offline.", 20),
    "weapons": ("Weapons offline.", 20),
    "thrusters": ("Thrusters offline.", 20),
    "shield_fault": ("Shields offline.", 20),
    "coolers": ("Coolers offline.", 20),
    "quantum": ("Quantum drive offline.", 20),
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
    "check_helmet": ("Check Helmet!", 5),   # on foot, no breathable atmo and O2 falling (repeats every ~5 s)
}
ANNUN = {"hit": "hit", "prox": "proximity", "radr": "radar", "pwr": "power",
         "wpn": "weapons", "thr": "thrusters", "shld": "shield_fault", "cool": "coolers", "qdrv": "quantum"}


# Mode presets: the callouts each one KEEPS on (everything else in ALERTS goes into betty.json "disabled").
PRESETS = {
    "all": None,     # every callout on
    "combat": {      # combat + flight safety; drops housekeeping chatter (gear, doors, body temp, mining mode, QT fuel); speed wall on
        "pull_up", "terrain", "sink_rate", "bingo_fuel", "missile", "hit", "proximity", "radar", "power", "weapons",
        "thrusters", "shield_fault", "coolers", "quantum", "over_g", "boost_critical", "hull_50", "hull_25",
        "shields_down", "crimestat", "health_low", "calibrated", "interdiction", "speed_wall", "check_helmet"},
    "mining_quiet": {  # no combat chatter; keeps terrain / collision / fuel / hull / systems and the mining ones
        "pull_up", "terrain", "sink_rate", "gear_up", "bingo_fuel", "qt_fuel_low", "proximity", "power", "thrusters",
        "coolers", "quantum", "hull_50", "hull_25", "health_low", "mining_mode", "calibrated", "check_helmet"},
    "essentials": {  # only what can kill you or strand you
        "pull_up", "terrain", "sink_rate", "missile", "proximity", "power", "shield_fault", "shields_down",
        "hull_50", "hull_25", "health_low", "bingo_fuel", "interdiction", "check_helmet"},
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


# Betty voices. Every voice lives in sounds/<voice>/standard/<id>.wav (16000 Hz mono 16-bit).
# Apex (internal key "aegis") is the default for new installs; a saved betty.json naming a removed voice falls back to it.
VOICES = {
    "hornet": "Hornet (F/A-18)",
    "aegis": "Apex",
    "viper": "Viper (F-16)",
    "rita": "Rita (Su-27)",
    "typhoon": "Typhoon (RAF)",
    "gpws": "GPWS (Heavy)",
    "warthog": "Warthog (A-10)",
    "dry_ai": "Dry AI",
    "wso": "WSO",
}
PACKS = ("standard",)   # Unhinged pack removed; old "unhinged" settings fall back to standard
DEFAULT_VOICE = "aegis"   # default Betty voice for new installs (shown as "Apex")
DEFAULT_FX = ["bass", "robot", "shimmer", "reverb"]   # default FX layers for new installs (canonical order)
VOICE_ALIASES = {"apex": "aegis"}   # accepted names for the Apex voice


def sound_file(folder: Path, aid: str, pack: str = "standard", voice: str = DEFAULT_VOICE) -> Path:
    """The wav to play for a callout: the chosen voice, falling back to the default voice (Hornet)."""
    folder = Path(folder)
    voice = voice if voice in VOICES else DEFAULT_VOICE
    f = folder / voice / "standard" / f"{aid}.wav"
    if f.exists():
        return f
    return folder / DEFAULT_VOICE / "standard" / f"{aid}.wav"


# --------------------------------------------------------------------------- Betty VOICE FX (real-time DSP, cached)
# Processed copies are cached in the OS temp folder, so nothing is added to the install or the zip.
FX_LAYERS = ("deep", "bass", "robot", "shimmer", "comms", "reverb")   # canonical processing order (DEEP shapes timbre first)
FX_LABELS = {"deep": "DEEP", "bass": "BASS", "robot": "ROBOT", "shimmer": "AI SHIMMER", "comms": "COMMS", "reverb": "REVERB"}
FX_MODES = ("off",) + FX_LAYERS + ("holo",)                  # legacy single-select names still accepted
_FX_LEGACY = {"off": [], "none": [], "": [], "holo": ["shimmer", "reverb"], "ai / holo": ["shimmer", "reverb"],
              "ai_holo": ["shimmer", "reverb"], "ai shimmer": ["shimmer"], "ai_shimmer": ["shimmer"]}


PITCH_MIN, PITCH_MAX = -12, 4          # TIMBRE slider range in semitones (-12 = one octave down)


def normalize_pitch(val) -> int:
    """TIMBRE setting -> integer semitones clamped to PITCH_MIN..PITCH_MAX; anything invalid -> 0."""
    if isinstance(val, bool) or val is None:
        return 0
    try:
        if isinstance(val, str):
            val = val.strip().lower().replace("st", "").strip()
        v = int(round(float(val)))
    except (TypeError, ValueError, OverflowError):
        return 0
    return max(PITCH_MIN, min(PITCH_MAX, v))


def normalize_fx(val) -> list:
    """Any FX setting (list/tuple/set of layers, or a legacy string like "off", "holo", "robot+reverb",
    "comms,reverb") -> ordered subset of FX_LAYERS. Unknown names are ignored."""
    if val is None:
        return []
    if isinstance(val, str):
        s = val.strip().lower()
        if s in _FX_LEGACY:
            items = list(_FX_LEGACY[s])
        else:
            import re
            items = []
            for tok in re.split(r"[+,;|\s]+", s):
                if tok:
                    items.extend(_FX_LEGACY.get(tok, [tok]))
    elif isinstance(val, (list, tuple, set, frozenset)):
        items = []
        for v in val:
            if isinstance(v, str):
                t = v.strip().lower()
                items.extend(_FX_LEGACY.get(t, [t]) if t != "off" else [])
    else:
        return []
    want = {str(i).strip().lower() for i in items}
    return [l for l in FX_LAYERS if l in want]


def _fx_is_clear(val) -> bool:
    if val is None:
        return True
    if isinstance(val, str):
        return val.strip().lower() in ("", "off", "none")
    return isinstance(val, (list, tuple, set, frozenset)) and not normalize_fx(val) and all(
        isinstance(v, str) and v.strip().lower() in ("", "off", "none") for v in val)


def fx_label(layers) -> str:
    layers = normalize_fx(layers)
    return " + ".join(FX_LABELS[l] for l in layers) if layers else "OFF"
_FX_CACHE: dict = {}


def fx_cache_dir() -> Path:
    import tempfile
    return Path(tempfile.gettempdir()) / "apex_betty_fx"


def _fx_read(path: Path):
    import wave
    import numpy as np
    with wave.open(str(path), "rb") as w:
        sr, ch, sw, n = w.getframerate(), w.getnchannels(), w.getsampwidth(), w.getnframes()
        raw = w.readframes(n)
    if sw != 2:
        raise ValueError("only 16-bit PCM")
    x = np.frombuffer(raw, dtype="<i2").astype(np.float64) / 32768.0
    if ch > 1:
        x = x.reshape(-1, ch).mean(axis=1)
    return x, sr


def _fx_write(path: Path, x, sr: int):
    import wave
    import numpy as np
    pcm = np.clip(np.round(x * 32767.0), -32768, 32767).astype("<i2")
    tmp = path.with_suffix(".tmp")
    with wave.open(str(tmp), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(pcm.tobytes())
    os.replace(tmp, path)


def _delay(x, n: int):
    import numpy as np
    if n <= 0:
        return x.copy()
    y = np.zeros_like(x)
    if n < len(x):
        y[n:] = x[:-n]
    return y


def _comb(x, n: int, g: float):
    """Feedback comb filter y[i] = x[i] + g*y[i-n] (metallic resonance)."""
    import numpy as np
    y = x.astype(np.float64).copy()
    if n <= 0 or n >= len(y):
        return y
    for start in range(n, len(y), n):          # block recursion: each block depends only on the previous one
        end = min(len(y), start + n)
        y[start:end] += g * y[start - n:start - n + (end - start)]
    return y


def _bandpass(x, sr: int, lo: float, hi: float):
    import numpy as np
    X = np.fft.rfft(x)
    f = np.fft.rfftfreq(len(x), 1.0 / sr)
    H = 1 / np.sqrt(1 + (lo / np.maximum(f, 1e-6)) ** 8) * 1 / np.sqrt(1 + (f / hi) ** 8)
    return np.fft.irfft(X * H, n=len(x))


def _peak_to(x, peak: float = 0.8):
    import numpy as np
    m = float(np.max(np.abs(x))) if len(x) else 0.0
    return x * (peak / m) if m > 1e-9 else x


def _wsola_stretch(x, sr: int, factor: float):
    """WSOLA time-stretch: output length ~= len(x) * factor, pitch unchanged (waveform-similarity overlap-add)."""
    import numpy as np
    n = len(x)
    N = int(round(sr * 0.030))                  # 30 ms frames
    Hs = N // 2                                 # synthesis hop (50% overlap)
    if n < 2 * N or factor <= 0:
        return np.interp(np.linspace(0, n - 1, max(1, int(round(n * factor)))), np.arange(n), x) if n else x
    Ha = Hs / factor                            # analysis hop
    tol = int(round(sr * 0.010))                # +-10 ms similarity search
    win = np.hanning(N + 1)[:N]
    out_len = int(round(n * factor)) + N
    y = np.zeros(out_len)
    wsum = np.zeros(out_len)
    xp = np.concatenate([x, np.zeros(N + tol + 2)])
    pos = 0.0
    prev = 0
    k = 0
    y[:N] += xp[:N] * win
    wsum[:N] += win
    while True:
        k += 1
        s_out = k * Hs
        if s_out >= out_len - N:
            break
        target = prev + Hs                      # the segment that naturally follows the previous frame
        centre = int(round(pos + Ha))
        lo, hi = max(0, centre - tol), min(n - N, centre + tol)
        if hi <= lo:
            best = max(0, min(n - N, centre))
        else:
            ref = xp[target:target + N] if target + N <= len(xp) else np.zeros(N)
            cands = np.lib.stride_tricks.sliding_window_view(xp[lo:hi + N], N)
            num = cands @ ref
            den = np.sqrt((cands * cands).sum(axis=1)) + 1e-9
            best = lo + int(np.argmax(num / den))
        y[s_out:s_out + N] += xp[best:best + N] * win
        wsum[s_out:s_out + N] += win
        prev = best
        pos += Ha
        if best + N >= n + tol:
            break
    end = min(out_len, int(round(n * factor)))
    y = y[:end] / np.maximum(wsum[:end], 1e-6)
    return y


def _stage_deep(x, sr, ratio: float = 0.78):
    """Deep, thick male cockpit timbre: pitch + vocal-tract formants down by ~0.78x (-4.3 semitones) at normal
    speed (resample down, then WSOLA time-restore), warm 130-320 Hz chest boost, gentle sub-octave body (+10% wet)."""
    import numpy as np
    n = len(x)
    if n < 16:
        return x
    # 1) resample shorter -> pitch & formants drop by ratio, duration grows by 1/ratio
    m = max(2, int(round(n / ratio)))          # longer: same samples spread over more time = lower pitch
    low = np.interp(np.linspace(0, n - 1, m), np.arange(n), x)
    # 2) WSOLA stretch back to the original length -> normal snappy speed, lowered pitch kept
    y = _wsola_stretch(low, sr, n / m)
    if len(y) < n:
        y = np.concatenate([y, np.zeros(n - len(y))])
    y = y[:n]
    # 3) warm chest boost (~130-320 Hz, about +4 dB)
    Y = np.fft.rfft(y)
    f = np.fft.rfftfreq(n, 1.0 / sr)
    bump = np.exp(-0.5 * ((f - 220.0) / 80.0) ** 2)
    y = np.fft.irfft(Y * (1.0 + 0.6 * bump), n=n)
    # 4) gentle sub-octave body: octave-down copy (tempo restored), lowpassed, +10% wet
    m2 = 2 * n                                 # longer: one octave down
    half = np.interp(np.linspace(0, n - 1, m2), np.arange(n), y)
    sub = _wsola_stretch(half, sr, n / m2)
    if len(sub) < n:
        sub = np.concatenate([sub, np.zeros(n - len(sub))])
    sub = sub[:n]
    S = np.fft.rfft(sub)
    sub = np.fft.irfft(S / np.sqrt(1 + (f / 300.0) ** 8), n=n)
    sub = sub / (np.max(np.abs(sub)) + 1e-9) * np.max(np.abs(y))
    return y + 0.10 * sub


def _stage_bass(x, sr):
    """True full-octave-down (0.5x) time-synced vocal doubler layered in the 50-520 Hz sub/chest band."""
    import numpy as np
    n = len(x)
    if n < 64:
        return x
    # Compress time to 0.50x with WSOLA, then stretch back via interpolation -> exact 1-octave-down duplicate locked in sync!
    half = _wsola_stretch(x, sr, 0.50)
    oct_down = np.interp(np.linspace(0.0, max(1, len(half) - 1), n), np.arange(len(half)), half)
    # Shape the octave-down layer for deep 50-120 Hz sub rumble + warm 150-520 Hz vocal body
    sub = _bandpass(oct_down, sr, 45.0, 140.0)
    body = _bandpass(oct_down, sr, 45.0, 520.0)
    pk = float(np.max(np.abs(x))) if n else 1.0
    sub_layer = _peak_to(body + 0.9 * sub, pk * 0.72)
    y = 0.78 * x + 0.62 * sub_layer
    return _peak_to(y, pk)


def _stage_robot(x, sr):
    """Metallic short comb-filter delays (9 ms + 16 ms) + subtle 55 Hz ring-mod sheen (15% wet). No reverb."""
    import numpy as np
    ms = lambda t: int(round(sr * t / 1000.0))
    d1 = _comb(x, ms(9), 0.55)
    d2 = _comb(x, ms(16), 0.45)
    metal = 0.5 * x + 0.35 * d1 + 0.35 * d2
    t = np.arange(len(x)) / sr
    ring = metal * np.sin(2 * np.pi * 55.0 * t)
    return 0.85 * metal + 0.15 * ring * 1.6


def _stage_shimmer(x, sr):
    """Smooth LFO micro-detuned sci-fi Ship AI chorus double + glassy 1.6-5.5 kHz presence sheen. No reverb."""
    import numpy as np
    ms = lambda t: int(round(sr * t / 1000.0))
    n = len(x)
    if not n:
        return x
    idx = np.arange(n, dtype=np.float64)
    t = idx / sr
    d1 = np.clip(idx - (ms(6.5) + ms(1.4) * np.sin(2 * np.pi * 1.3 * t)), 0, n - 1)
    d2 = np.clip(idx - (ms(11.5) + ms(1.8) * np.cos(2 * np.pi * 0.85 * t)), 0, n - 1)
    doubled = 0.55 * np.interp(d1, idx, x) + 0.45 * np.interp(d2, idx, x)
    air = _bandpass(doubled, sr, 1600.0, min(5500.0, sr * 0.45))
    return 0.68 * x + 0.26 * doubled + 0.18 * air


def _stage_comms(x, sr):
    """Tight 400-2800 Hz helmet-radio bandpass + gentle tanh drive + subtle start/end micro-squelch click."""
    import numpy as np
    y = _bandpass(x, sr, 400.0, 2800.0)
    y = _peak_to(y, 0.9)
    y = np.tanh(1.8 * y) / np.tanh(1.8)                     # gentle radio saturation
    y = _bandpass(y, sr, 400.0, 2800.0)
    rng = np.random.default_rng(7)
    click_n = max(4, int(sr * 0.006))
    click = rng.standard_normal(click_n) * np.exp(-np.arange(click_n) / (sr * 0.0015))
    click = _bandpass(click, sr, 800.0, 3000.0)
    click = click / (np.max(np.abs(click)) + 1e-9) * 0.35
    gap = np.zeros(int(sr * 0.012))
    return np.concatenate([click, gap, y, gap, click[::-1]])


def _stage_reverb(x, sr):
    """Tight futuristic bridge/cockpit chamber reflections (29 / 58 / 97 / 142 ms, bandpassed 600-5200 Hz, 30% wet)."""
    import numpy as np
    ms = lambda t: int(round(sr * t / 1000.0))
    xp = np.concatenate([x, np.zeros(ms(142) + int(sr * 0.12))])
    hall = (0.34 * _delay(xp, ms(29)) + 0.24 * _delay(xp, ms(58))
            + 0.16 * _delay(xp, ms(97)) + 0.10 * _delay(xp, ms(142)))
    hall = _bandpass(hall, sr, 600.0, min(5200.0, sr * 0.45))
    hall = hall / (np.max(np.abs(hall)) + 1e-9) * (np.max(np.abs(xp)) if len(xp) else 0.0)
    return 0.78 * xp + 0.30 * hall


def _stage_pitch(x, sr, pitch_st):
    """TIMBRE: time-synced pitch + formant shift by pitch_st semitones (WSOLA time-stretch by the ratio, then
    resample back to the original length). Lowered voices get gentle proportional 90-280 Hz chest warmth."""
    import numpy as np
    n = len(x)
    pitch_st = normalize_pitch(pitch_st)
    if n < 16 or pitch_st == 0:
        return x
    ratio = 2.0 ** (pitch_st / 12.0)
    st = _wsola_stretch(x, sr, ratio)
    if len(st) < 2:
        return x
    y = np.interp(np.linspace(0.0, len(st) - 1, n), np.arange(len(st)), st)
    if pitch_st < 0:
        y = y + _bandpass(y, sr, 90.0, 280.0) * min(0.45, abs(pitch_st) * 0.06)
    return y


_FX_STAGES = {"deep": _stage_deep, "bass": _stage_bass, "robot": _stage_robot, "shimmer": _stage_shimmer, "comms": _stage_comms, "reverb": _stage_reverb}
_fx_robot, _fx_comms = _stage_robot, _stage_comms            # older names


def apply_voice_fx(wav_path, fx, pitch_st=0) -> Path:
    """Return a WAV path with the TIMBRE shift (pitch_st semitones) and the VOICE FX layers applied in canonical
    order (cached temp copy). No layers ("off" / [] / unknown) and pitch_st 0 -> the original file."""
    src = Path(wav_path)
    layers = normalize_fx(fx)
    pitch_st = normalize_pitch(pitch_st)
    if (not layers and pitch_st == 0) or not src.exists():
        return src
    tag = "+".join(layers) if layers else "dry"
    try:
        st = src.stat()
        parts = src.parts
        voice = parts[-3] if len(parts) >= 3 else "voice"
        key = (str(src), tag, pitch_st, "v5", st.st_mtime_ns, st.st_size)
        hit = _FX_CACHE.get(key)
        if hit is not None and hit.exists():
            return hit
        out_dir = fx_cache_dir()
        out_dir.mkdir(parents=True, exist_ok=True)
        out = out_dir / f"{voice}_{src.stem}_{tag}_p{pitch_st}_v5_{st.st_mtime_ns:x}_{st.st_size:x}.wav"
        if not out.exists():
            y, sr = _fx_read(src)
            if pitch_st != 0:
                y = _stage_pitch(y, sr, pitch_st)          # TIMBRE first, before deep/bass/robot/...
            for layer in layers:
                y = _FX_STAGES[layer](y, sr)
            peak = float(max(abs(y).max(), 1e-9)) if len(y) else 0.0
            if peak > 0.89:                                  # keep headroom, never clip
                y = y * (0.89 / peak)
            _fx_write(out, y, sr)
        if len(_FX_CACHE) > 400:
            _FX_CACHE.clear()
        _FX_CACHE[key] = out
        return out
    except Exception as e:                                   # numpy missing or bad file: play the dry clip
        log.warning("voice fx %s: %s", tag, e)
        return src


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
        pack, voice, fx, pitch = "standard", DEFAULT_VOICE, "off", 0
        try:
            if self.pick:
                got = tuple(self.pick())
                pack, voice = got[0], got[1]
                fx = got[2] if len(got) > 2 else "off"
                pitch = got[3] if len(got) > 3 else 0
        except Exception:
            pack, voice, fx, pitch = "standard", DEFAULT_VOICE, "off", 0
        return apply_voice_fx(sound_file(self.folder, aid, pack, voice), fx, pitch_st=pitch)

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



# --------------------------------------------------------------------------- RADR chime (1 whoop yellow, 3 whoops red)
RADR_CHIME_COOLDOWN_S = 3.0
RADR_WHOOP_GAP_S = 0.055


def radr_level(v) -> int:
    """vehicle.state.annunciators.radr -> 0 (nominal / off / unspecified / missing), 1 yellow (MINOR_ON /
    MINOR_FLASHING, raw enum 3 / 4), 2 red (MAJOR_ON / MAJOR_FLASHING, raw enum 5 / 6)."""
    if v is None or isinstance(v, bool):
        return 0
    if isinstance(v, (int, float)):
        n = int(v)
        return 2 if n in (5, 6) else 1 if n in (3, 4) else 0
    s = str(v).strip().upper()
    if s.isdigit():
        n = int(s)
        return 2 if n in (5, 6) else 1 if n in (3, 4) else 0
    return 2 if "MAJOR" in s else 1 if "MINOR" in s else 0


def radr_is_yellow(v) -> bool:
    """True when radr is yellow (MINOR)."""
    return radr_level(v) == 1


RADR_CHIME_STYLES = ("f18_rwr", "whoop_rwr")          # D: Exact F-18 HQ (default), C: Whoop-RWR Hybrid
RADR_CHIME_STYLE_DEFAULT = "f18_rwr"
RADR_SR = 22050
RADR_REFLECT_WET = 0.26


def normalize_radr_style(v) -> str:
    s = str(v or "").strip().lower().replace("-", "_").replace(" ", "_")
    alias = {"d": "f18_rwr", "f18": "f18_rwr", "f_18_rwr": "f18_rwr", "exact_f18_hq": "f18_rwr",
             "c": "whoop_rwr", "whoop": "whoop_rwr", "hybrid": "whoop_rwr", "whooprwr": "whoop_rwr"}
    s = alias.get(s, s)
    return s if s in RADR_CHIME_STYLES else RADR_CHIME_STYLE_DEFAULT


def _fm_tone(freqs, sr, mod_ratio, mod_idx, sub_amp, bright, atk_ms, dec_ms):
    """One FM-textured tone following the per-sample carrier frequency list `freqs`:
    sin(ph + mod_idx*sin(mod_ratio*ph)) + sub_amp*sin(ph/2) + bright*sin(2*ph), raised-cosine attack / decay."""
    import numpy as np
    f = np.asarray(freqs, dtype=np.float64)
    n = len(f)
    ph = 2.0 * np.pi * np.cumsum(f) / sr
    x = np.sin(ph + mod_idx * np.sin(mod_ratio * ph)) + sub_amp * np.sin(0.5 * ph) + bright * np.sin(2.0 * ph)
    env = np.ones(n)
    a_n = min(n, max(1, int(round(sr * atk_ms / 1000.0))))
    d_n = min(n, max(1, int(round(sr * dec_ms / 1000.0))))
    env[:a_n] = 0.5 - 0.5 * np.cos(np.pi * np.arange(a_n) / a_n)
    env[n - d_n:] *= (0.5 - 0.5 * np.cos(np.pi * np.arange(d_n) / d_n))[::-1]
    return x * env


def _glide_steps(points, dur, sr, glide_s=0.018):
    """Stepped/glided contour through `points`: hold each step, then glide (geometrically) to the next over glide_s."""
    import numpy as np
    n = int(round(sr * dur))
    k = len(points)
    seg = n / k
    g = max(1, int(round(sr * glide_s)))
    f = np.empty(n)
    for i in range(n):
        j = min(k - 1, int(i // seg))
        end = (j + 1) * seg
        if j < k - 1 and i > end - g:
            u = (i - (end - g)) / g
            f[i] = points[j] * (points[j + 1] / points[j]) ** u
        else:
            f[i] = points[j]
    return f


def _sweep(f0, f1, dur, sr):
    """Geometric (exponential) rising sweep f0 -> f1."""
    import numpy as np
    n = int(round(sr * dur))
    return f0 * (f1 / f0) ** (np.arange(n) / max(1, n - 1))


def _early_reflections(x, sr, wet=RADR_REFLECT_WET):
    """Subtle cockpit early reflections: short taps at 7 / 11 / 17 / 23 ms, band-limited, mixed at `wet`."""
    import numpy as np
    taps = ((7, 0.55), (11, 0.40), (17, 0.28), (23, 0.18))
    tail = int(sr * 0.030)
    xp = np.concatenate([x, np.zeros(tail)])
    refl = np.zeros_like(xp)
    for ms, g in taps:
        d = int(round(sr * ms / 1000.0))
        refl[d:] += g * xp[:len(xp) - d]
    refl = _bandpass(refl, sr, 250.0, min(6000.0, sr * 0.45))
    pk_r = float(np.max(np.abs(refl))) if len(refl) else 0.0
    pk_x = float(np.max(np.abs(xp))) if len(xp) else 0.0
    if pk_r > 1e-9:
        refl *= pk_x / pk_r
    return xp + wet * refl


def _wav_bytes(samples, sr: int) -> bytes:
    import array, io, wave
    a = array.array("h", (int(round(max(-1.0, min(1.0, v)) * 32767)) for v in samples))
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(a.tobytes())
    return buf.getvalue()


def synth_radr_chime(style: str = RADR_CHIME_STYLE_DEFAULT, kind: str = "yellow", sr: int = RADR_SR) -> bytes:
    """Dry RADR chime WAV (16-bit mono) for style 'f18_rwr' (D) or 'whoop_rwr' (C), kind 'yellow' or 'red'.
    Includes the style's cockpit early reflections (wet 0.26). Betty FX / timbre are applied afterwards."""
    import numpy as np
    style = normalize_radr_style(style)
    red = str(kind).lower() == "red"
    sil = lambda ms: np.zeros(int(round(sr * ms / 1000.0)))
    parts = []
    if style == "f18_rwr":
        if not red:
            f = _glide_steps([590.0, 569.0, 527.0, 484.0], 0.30, sr)
            parts = [_fm_tone(f, sr, 2.0, 0.36, 0.28, 0.16, 6, 42)]
        else:
            for i in range(3):
                if i:
                    parts.append(sil(45))
                parts.append(_fm_tone(np.full(int(round(sr * 0.070)), 560.0), sr, 2.0, 0.45, 0.26, 0.20, 4, 18))
                parts.append(_fm_tone(np.full(int(round(sr * 0.070)), 427.0), sr, 2.0, 0.40, 0.28, 0.18, 4, 18))
    else:
        if not red:
            parts = [_fm_tone(_sweep(460.0, 1120.0, 0.185, sr), sr, 2.0, 0.42, 0.28, 0.20, 6, 38)]
        else:
            for i in range(3):
                if i:
                    parts.append(sil(48))
                parts.append(_fm_tone(_sweep(620.0, 1520.0, 0.145, sr), sr, 2.0, 0.52, 0.25, 0.24, 4, 26))
    x = np.concatenate(parts)
    x = _early_reflections(x, sr, RADR_REFLECT_WET)
    pk = float(np.max(np.abs(x))) or 1.0
    x = x * (0.62 / pk)
    return _wav_bytes(x.tolist(), sr)


def synth_radr_whoop(sr: int = RADR_SR, count: int = 1, style: str = RADR_CHIME_STYLE_DEFAULT, **_ignored) -> bytes:
    """Back-compat wrapper: yellow (count=1) or red (count=3) RADR chime for the given style."""
    return synth_radr_chime(style, "red" if int(count) == 3 else "yellow", sr)


def play_wav_bytes(data: bytes, volume: int = 100) -> bool:
    """Play WAV bytes on this PC at volume % via cached temp file + winsound SND_FILENAME | SND_ASYNC
    (Windows Python forbids SND_MEMORY | SND_ASYNC). No-op off Windows. Never raises."""
    try:
        vol = max(0, min(100, int(volume)))
    except (TypeError, ValueError):
        vol = 100
    if not data or vol <= 0:
        return False
    try:
        import winsound
    except ImportError:
        return False
    try:
        import hashlib, tempfile
        if vol < 100:
            data = scale_wav(data, vol)
        d = Path(tempfile.gettempdir()) / "apex_betty_fx"
        d.mkdir(parents=True, exist_ok=True)
        h = hashlib.sha1(data).hexdigest()[:16]
        out = d / f"play_{h}.wav"
        if not out.exists():
            tmp = d / f"play_{h}_{threading.get_ident()}.tmp"
            tmp.write_bytes(data)
            try:
                tmp.replace(out)
            except OSError:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass
                if not out.exists():
                    out.write_bytes(data)
        winsound.PlaySound(str(out), winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT)
        return True
    except Exception as e:
        log.warning("radr chime: %s", e)
        return False


class RadrChime:
    """Edge-triggered RADR detector: 1 whoop when radr goes INTO yellow (MINOR), 3 whoops when it goes INTO
    red (MAJOR), nothing while it stays the same colour.

    Yellow entries are rate-limited by cooldown_s (a re-entry inside the cooldown is skipped and consumed, so it
    never fires late). Red entries have their own cooldown_s, and a yellow -> red escalation always plays the
    3 whoops immediately, even inside the yellow cooldown. The first live sample only sets the baseline, so a
    RADR that is already yellow / red at startup or reconnect never chimes by itself. While telemetry is not
    live the baseline is dropped; while live but unseated / not in a ship / ship power off, transitions are
    tracked silently."""

    def __init__(self, cooldown_s: float = RADR_CHIME_COOLDOWN_S):
        self.cooldown_s = float(cooldown_s)
        self.prev: int | None = None
        self.last_yellow = -1e9
        self.last_red = -1e9
        self.fires = 0

    def update(self, value, allowed: bool = True, live: bool = True, now: float | None = None) -> int:
        """Returns the number of whoops to play now: 0, 1 (yellow) or 3 (red)."""
        now = time.monotonic() if now is None else now
        if not live:
            self.prev = None
            return 0
        if value is None:
            return 0                          # field absent this frame: keep the baseline, no edge
        lvl = radr_level(value)
        prev = self.prev
        self.prev = lvl
        if prev is None or not allowed or lvl == prev:
            return 0
        if lvl == 2:
            if prev != 1 and now - self.last_red < self.cooldown_s:
                return 0
            self.last_red = now
            self.fires += 1
            return 3
        if lvl == 1:
            if now - self.last_yellow < self.cooldown_s:
                return 0
            self.last_yellow = now
            self.fires += 1
            return 1
        return 0


class Betty:
    def __init__(self, player=None, cfg_path: Path = HERE / "betty.json"):
        # new keys (volume, preset) merge into an existing betty.json with these defaults; nothing else is touched
        self.cfg = {"muted": False, "disabled": [], "cooldowns": {}, "volume": 100, "preset": "all", "pack": "standard", "voice": DEFAULT_VOICE, "fx": [], "pitch_st": 0, "radr_chime": True, "radr_chime_style": RADR_CHIME_STYLE_DEFAULT}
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
        v = self.cfg.get("voice")
        if isinstance(v, str) and v.strip().lower() in VOICE_ALIASES:
            self.cfg["voice"] = VOICE_ALIASES[v.strip().lower()]
        if self.cfg.get("voice") not in VOICES:
            self.cfg["voice"] = DEFAULT_VOICE
        if not isinstance(loaded, dict) or not loaded or "voice" not in loaded:
            if not isinstance(loaded, dict) or "fx" not in loaded:
                self.cfg["fx"] = list(DEFAULT_FX)   # new install (no betty.json, or no voice chosen yet)
        self.cfg["fx"] = normalize_fx(self.cfg.get("fx"))      # legacy "off"/"holo"/... strings migrate to a layer list
        self.cfg["pitch_st"] = normalize_pitch(self.cfg.get("pitch_st", 0))
        self.cfg["radr_chime"] = self.cfg.get("radr_chime", True) is not False
        self.cfg["radr_chime_style"] = normalize_radr_style(self.cfg.get("radr_chime_style"))
        self.radr = RadrChime()
        self._radr_wav: dict = {}          # (style, kind, fx tuple, pitch_st) -> processed WAV bytes
        self._radr_lock = threading.Lock()
        self._radr_dry: dict = {}          # (style, kind) -> dry WAV bytes
        self._radr_red_now = False
        self.chime_player = play_wav_bytes
        self.warm_radr_cache()
        self.player = player or Player(volume=lambda: self.cfg["volume"],
                                       pick=lambda: (self.cfg["pack"], self.cfg["voice"], self.cfg["fx"],
                                                     self.cfg.get("pitch_st", 0)))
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
        if isinstance(voice, str) and voice.strip().lower() in VOICE_ALIASES:
            voice = VOICE_ALIASES[voice.strip().lower()]
        if voice not in VOICES:
            return False
        self.cfg["voice"] = voice
        self.save()
        return True

    def set_fx(self, val) -> bool:
        """Set the VOICE FX layers: a list of layers, or a legacy string ("off", "robot", "comms", "holo",
        "robot+reverb", ...). Returns False (unchanged) for an unknown name."""
        if val is not None and not isinstance(val, (str, list, tuple, set, frozenset)):
            return False
        layers = normalize_fx(val)
        if not layers and not _fx_is_clear(val):
            return False
        self.cfg["fx"] = layers
        self.save()
        return True

    def toggle_fx(self, layer) -> bool:
        """Switch one FX layer on/off (legacy "holo" toggles AI SHIMMER + REVERB together)."""
        name = str(layer or "").strip().lower()
        group = _FX_LEGACY.get(name, [name])
        if not group or any(g not in FX_LAYERS for g in group):
            return False
        cur = self.fx
        if all(g in cur for g in group):
            cur = [c for c in cur if c not in group]
        else:
            cur = cur + [g for g in group if g not in cur]
        self.cfg["fx"] = normalize_fx(cur)
        self.save()
        return True

    def set_pitch(self, st) -> int:
        """TIMBRE: shift the voice by st semitones (clamped to PITCH_MIN..PITCH_MAX). Returns the stored value."""
        self.cfg["pitch_st"] = normalize_pitch(st)
        self.save()
        return self.cfg["pitch_st"]

    def snapshot(self) -> dict:
        return {"radr_chime": self.cfg.get("radr_chime", True) is not False,
                "radr_chime_style": normalize_radr_style(self.cfg.get("radr_chime_style")),
                "disabled": list(self.cfg["disabled"]), "volume": self.cfg["volume"], "preset": self.cfg["preset"],
                "pack": self.cfg["pack"], "voice": self.cfg["voice"], "fx": list(self.fx),
                "pitch_st": normalize_pitch(self.cfg.get("pitch_st", 0))}

    def state(self) -> dict:
        return self.snapshot()

    @property
    def fx(self) -> list:
        return normalize_fx(self.cfg.get("fx"))

    def set_muted(self, on):
        self.cfg["muted"] = bool(on)
        self.save()

    def set_radr_chime(self, on) -> bool:
        self.cfg["radr_chime"] = bool(on)
        self.save()
        return self.cfg["radr_chime"]

    def set_radr_chime_style(self, style) -> bool:
        s = str(style or "").strip().lower().replace("-", "_")
        if s not in RADR_CHIME_STYLES:
            return False
        self.cfg["radr_chime_style"] = s
        self.save()
        self.warm_radr_cache()
        return True

    def radr_wav(self, whoops: int = 1, style: str | None = None) -> bytes:
        """RADR chime bytes (whoops 1 = yellow, 3 = red) for the chosen style, run through Betty's TIMBRE shift and
        stackable VOICE FX layers exactly like her voice clips. Cached per (style, kind, fx, timbre)."""
        style = normalize_radr_style(style or self.cfg.get("radr_chime_style"))
        kind = "red" if whoops == 3 else "yellow"
        fx = tuple(self.fx)
        pitch = normalize_pitch(self.cfg.get("pitch_st", 0))
        key = (style, kind, fx, pitch)
        with self._radr_lock:
            hit = self._radr_wav.get(key)
            if hit is not None:
                return hit
            dk = (style, kind)
            if dk not in self._radr_dry:
                self._radr_dry[dk] = synth_radr_chime(style, kind)
            data = self._radr_dry[dk]
            if fx or pitch:
                try:
                    import hashlib, tempfile
                    h = hashlib.sha1(data).hexdigest()[:12]
                    d = Path(tempfile.gettempdir()) / "apex_betty_fx"
                    d.mkdir(parents=True, exist_ok=True)
                    src = d / f"radr_{style}_{kind}_{h}.wav"
                    if not src.exists():
                        src.write_bytes(data)
                    data = apply_voice_fx(src, list(fx), pitch_st=pitch).read_bytes()
                except Exception as e:
                    log.warning("radr chime fx: %s", e)
            if len(self._radr_wav) > 64:
                self._radr_wav.clear()
            self._radr_wav[key] = data
            return data

    def warm_radr_cache(self):
        """Pre-render yellow + red for the current style / FX / timbre off the alert path (zero lag on playback)."""
        def run():
            for w in (1, 3):
                try:
                    self.radr_wav(w)
                except Exception as e:
                    log.debug("radr warm: %s", e)
        threading.Thread(target=run, daemon=True).start()

    def play_radr_test(self, kind="yellow") -> bool:
        """Audition the active RADR style with the current FX layers / timbre at the Betty volume (TEST button)."""
        if self.cfg["volume"] <= 0:
            return False
        try:
            self.chime_player(self.radr_wav(3 if str(kind).lower() == "red" else 1), self.cfg["volume"])
            return True
        except Exception as e:
            log.warning("radr chime test: %s", e)
            return False

    def radr_chime_replaces_voice(self) -> bool:
        """The 3-whoop red chime stands in for Betty's spoken 'radar' (MAJOR) callout while the chime is on and
        Betty is not muted, so the two never collide on the sound device."""
        return self.cfg.get("radr_chime", True) is not False and not self.cfg["muted"]

    def check_radr_chime(self, t: T, live: bool = True, now=None) -> bool:
        """Play one rising RADR whoop when RADR turns yellow, or three quick whoops when it turns red, while
        seated in a powered ship with live telemetry. Respects the Betty mute, the Betty volume and betty.json "radr_chime" (default on)."""
        P = "vehicle.state."
        value = t.get(P + "annunciators.radr")
        in_ship = any(t.get(P + k) not in (None, "") for k in ("name", "className", "class_name"))
        loco = t.get("actor.state.locomotion")
        if isinstance(loco, bool) or loco is None:
            loco_name = ""
        elif isinstance(loco, (int, float)):
            loco_name = {1: "ON_FOOT", 2: "EVA", 3: "SEATED"}.get(int(loco), "")
        else:
            loco_name = str(loco).upper()
        seated = not ("ON_FOOT" in loco_name or "EVA" in loco_name)
        power_off = t.get(P + "power.powerplants") is False
        allowed = bool(in_ship and seated and not power_off)
        whoops = self.radr.update(value, allowed=allowed, live=bool(live), now=now)
        self._radr_red_now = whoops == 3 and self.radr_chime_replaces_voice()
        if not whoops:
            return False
        if self.cfg["muted"] or self.cfg.get("radr_chime", True) is False or self.cfg["volume"] <= 0:
            return False
        try:
            self.chime_player(self.radr_wav(whoops), self.cfg["volume"])
        except Exception as e:
            log.warning("radr chime play: %s", e)
        return True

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
                    if not (k == "radr" and getattr(self, "_radr_red_now", False)):
                        act.append(aid)     # red RADR: the 3-whoop chime replaces the spoken "radar" callout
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


class CheckHelmet:
    """On-foot 'Check Helmet!' warning. Telemetry has no helmet-on field, so the warning triggers when
    ALL of these hold:
      - on foot (actor.state.locomotion ON_FOOT),
      - atmosphere NOT breathable (actor.environment.breathable_atmosphere is False, the field behind
        the "NO ATMO - HELMET REQ" banner),
      - suit O2 is dropping: at least DROP_FRAC lower than it was about WINDOW_S seconds ago.
    It stops as soon as O2 stops falling, the atmosphere becomes breathable, or the player is no longer
    on foot. While it holds, Betty says "Check Helmet!" every REPEAT_S seconds (through Betty.say, so
    the Betty mute, volume and per-callout toggle apply)."""

    WINDOW_S = 4.0        # compare O2 with the sample about this many seconds ago
    DROP_FRAC = 0.015     # O2 must have fallen by >= 1.5 % of full over that window
    REPEAT_S = 5.0
    KEEP_S = 12.0

    def __init__(self):
        self.hist: list = []      # [(t, o2_frac)]
        self.active = False

    @staticmethod
    def on_foot(t) -> bool:
        v = t.get("actor.state.locomotion")
        if isinstance(v, bool) or v is None:
            return False
        if isinstance(v, (int, float)):
            return int(v) == 1
        return "ON_FOOT" in str(v).upper()

    def update(self, t, now: float) -> bool:
        o2 = t.frac("actor.vitals.oxygen")
        foot = self.on_foot(t)
        breath = t.get("actor.environment.breathable_atmosphere")
        if not foot or breath is not False or o2 is None:
            self.hist = []
            self.active = False
            return False
        if self.hist and now < self.hist[-1][0]:
            self.hist = []
        self.hist.append((now, float(o2)))
        self.hist = [(ts, v) for ts, v in self.hist if now - ts <= self.KEEP_S]
        # reference: the newest sample at least WINDOW_S old; if none yet, the oldest sample once it is
        # at least half the window old
        ref = None
        for ts, v in self.hist:
            if now - ts >= self.WINDOW_S:
                ref = v
        if ref is None and self.hist and now - self.hist[0][0] >= self.WINDOW_S / 2:
            ref = self.hist[0][1]
        self.active = ref is not None and (ref - float(o2)) >= self.DROP_FRAC - 1e-9
        return self.active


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
        # mining-callout guard: candidate MINING must hold steady, and never right after a seat change
        self._mine_cand_since = None
        self._mine_announced = False
        self._loco = None
        self._op_prev = None
        self._seat_change_at = None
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

    MINING_STABLE_S = 2.0      # MINING must hold this long before Betty announces it
    SEAT_GUARD_S = 10.0        # no mining callout this soon after sitting down / standing up

    def _mining_callout(self, t, tel_op, op, now):
        # Betty "mining mode online": SC 5.0 can report operatorMode MINING for several seconds while the
        # pilot sits down or stands up (seen on Grey's Shiv, often together with NAV master mode, which the
        # MODE readout shows as "NAV MIN"). Only announce a real mining state: telemetry MINING (not the
        # manual FLIGHT/MINING toggle), a mining-capable ship, not NAV master mode, pilot seated, held steady,
        # and not within a few seconds of a seat change.
        import dashmodel as dm
        now = time.monotonic() if now is None else now
        P = 'vehicle.state.'
        loco = dm._loco_name(t.get('actor.state.locomotion'))
        if loco and self._loco is not None and loco != self._loco:
            self._seat_change_at = now
        if loco:
            self._loco = loco
        seated = not loco or 'SEATED' in loco
        ship = ' '.join(str(t.get(P + k) or '') for k in ('name', 'className', 'class_name'))
        master = t.get(P + 'masterMode.mode')
        real = bool(tel_op) and op == 'MINING' and seated and dm.mining_is_real(tel_op, master, ship, loco)
        if not tel_op and op == 'MINING' and self._op_prev != 'MINING':
            self.betty.say('mining_mode', now)      # no operatorMode in telemetry: dash FLIGHT/MINING toggle
        self._op_prev = op
        if op != 'MINING':
            self._mine_announced = False
        if not real:
            self._mine_cand_since = None
            return
        if self._mine_cand_since is None:
            self._mine_cand_since = now
        if self._mine_announced:
            return
        if now - self._mine_cand_since < self.MINING_STABLE_S:
            return
        if self._seat_change_at is not None and now - self._seat_change_at < self.SEAT_GUARD_S:
            return
        self._mine_announced = True
        self.betty.say('mining_mode', now)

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
        self._op = op
        self._mining_callout(t, tel_op, op, now)
        live = (getattr(self.hub, "status", None) or {}).get("level") == "live"
        radr_played = False
        self.betty._radr_red_now = False
        try:                                  # before evaluate(): a red RADR chime replaces the spoken "radar" callout
            radr_played = self.betty.check_radr_chime(t, live=live, now=now)
        except Exception as e:
            log.warning("radr chime: %s", e)
        alerts = self.betty.evaluate(t, wall, now)
        check_helmet = False
        try:                                  # on-foot "Check Helmet!" warning (no breathable atmo + O2 falling)
            if getattr(self, "check_helmet", None) is None:
                self.check_helmet = CheckHelmet()
            check_helmet = self.check_helmet.update(t, time.monotonic() if now is None else now)
            if check_helmet and self.betty.say("check_helmet", now):
                alerts = list(alerts) + ["check_helmet"]
        except Exception as e:
            log.warning("check helmet: %s", e)
        self.betty._radr_red_now = False
        if radr_played:
            alerts = list(alerts) + ["radr_chime"]
        try:                                  # backup poll (bridge also calls this the moment Game.log changes)
            gl = getattr(self.hub, "gamelog", None)
            if gl is not None:
                d = getattr(self.hub, "demo", None)
                demo_on = bool(d is not None and (d.status() or {}).get("active"))
                if self.betty.check_interdiction(gl.snapshot(demo=demo_on), demo=demo_on):
                    alerts = list(alerts) + ["interdiction"]
        except Exception as e:
            log.debug("interdiction check: %s", type(e).__name__)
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
                "betty": self.betty.snapshot(), "check_helmet": check_helmet, "op": op, "manual_mode": manual, "op_source": "telemetry" if tel_op else ("manual" if manual else None),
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
        if cmd == "radr_chime":
            on = self.betty.set_radr_chime(bool(data.get("on", True)))
            return True, "RADR chime on" if on else "RADR chime off"
        if cmd == "radr_chime_style":
            ok = self.betty.set_radr_chime_style(data.get("name") or data.get("style"))
            if ok and data.get("test"):
                self.betty.play_radr_test(data.get("kind", "yellow"))
            return ok, f"RADR chime style {self.betty.cfg['radr_chime_style']}" if ok else f"unknown RADR chime style {data.get('name')!r}"
        if cmd == "radr_chime_test":
            kind = "red" if str(data.get("kind", "yellow")).lower() == "red" else "yellow"
            return self.betty.play_radr_test(kind), f"RADR chime test ({kind})"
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
        if cmd == "betty_fx":
            if data.get("toggle") is not None:
                ok = self.betty.toggle_fx(data.get("toggle"))
                bad = data.get("toggle")
            else:
                val = data["fx"] if "fx" in data and data.get("fx") is not None else data.get("name", data.get("fx"))
                ok = self.betty.set_fx(val)
                bad = val
            if ok and data.get("test", True):
                self.betty.player.play(str(data.get("id") or "calibrated"))
            return ok, f"Betty voice FX {fx_label(self.betty.fx)}" if ok else f"unknown voice FX {bad!r}"
        if cmd == "betty_pitch":
            val = data["semitones"] if "semitones" in data else data.get("pitch_st", data.get("value", 0))
            st = self.betty.set_pitch(val)
            if data.get("test"):
                self.betty.player.play(str(data.get("id") or "calibrated"))
            return True, f"Betty timbre {st:+d} st" if st else "Betty timbre 0 st"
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
