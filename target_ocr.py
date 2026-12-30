"""Apex Dash - live Target HUD OCR (read-only screen reading, sends zero inputs).

Star Citizen 5.0 telemetry has no target fields, so this module reads the target status widget from
the Star Citizen screen with the same stack the ore / signature readers use:
  * capture: mss grab of the monitor the Star Citizen window is on (oreocr.pick_monitor +
    oreocr.game_window_rect), cropped to a normalized region preset
  * OCR:     oreocr.make_engine() -> Windows.Media.Ocr (winrt), Tesseract fallback
No new packages are needed. On Linux / when OCR is unavailable everything degrades to a no-op.

Pure helpers (region math, parser, lock hysteresis, capture gate) have no Qt / Windows dependency so
they are unit-testable anywhere.

Crash isolation: mss + Windows.Media.Ocr (winrt / COM) are native code. Running them on a thread inside
the PySide6 GUI process (nativedash.py) can take the whole dash down with a native access violation that
leaves no Python traceback. So by default TargetOcrWorker does NOT capture or OCR in-process: it talks
JSON lines over stdin/stdout to a dedicated headless subprocess (`python -m target_ocr --worker`),
started lazily on the first real capture (gated read or TEST SNAP), restarted with backoff if it dies,
and terminated on stop() / interpreter exit. If that subprocess dies, only OCR stops; the dash lives.
Injecting `grab` or `reader` (unit tests) keeps the old in-process path.
"""
from __future__ import annotations

import atexit
import asyncio
import difflib
import json
import os
import queue
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

# --------------------------------------------------------------------------- regions
# normalized (left, top, right, bottom) fractions of the Star Citizen monitor
REGION_PRESETS = {
    "top_right": (0.62, 0.04, 0.99, 0.42),
    "top_left": (0.01, 0.04, 0.38, 0.42),
    "bottom_right": (0.55, 0.50, 0.99, 0.96),
    "upper_wide": (0.20, 0.02, 0.99, 0.45),
}
REGION_LABELS = {
    "top_right": "TOP-RIGHT HUD",
    "top_left": "TOP-LEFT HUD",
    "bottom_right": "BOTTOM-RIGHT MFD",
    "upper_wide": "UPPER WIDE",
    "custom": "CUSTOM",
}
REGION_ORDER = ("top_right", "top_left", "bottom_right", "upper_wide", "custom")
DEFAULT_REGION = "top_right"
DEFAULT_CUSTOM = REGION_PRESETS["top_right"]
MIN_REGION_FRAC = 0.03


def clean_region(name) -> str:
    n = str(name or "").strip().lower()
    return n if n in REGION_LABELS else DEFAULT_REGION


def clean_custom(box) -> tuple:
    """Validate a custom (l, t, r, b) fraction box; fall back to the default box."""
    try:
        l, t, r, b = (float(x) for x in box)
    except Exception:
        return DEFAULT_CUSTOM
    l, t, r, b = (max(0.0, min(1.0, v)) for v in (l, t, r, b))
    if r - l < MIN_REGION_FRAC or b - t < MIN_REGION_FRAC:
        return DEFAULT_CUSTOM
    return (l, t, r, b)


def region_box(region: str, custom=None) -> tuple:
    region = clean_region(region)
    if region == "custom":
        return clean_custom(custom)
    return REGION_PRESETS[region]


def crop_bounds(width: int, height: int, region: str = DEFAULT_REGION, custom=None,
                origin=(0, 0)) -> tuple:
    """Pixel crop (left, top, right, bottom) for a monitor of width x height. origin shifts the box
    into virtual-desktop coordinates (mss monitors can start at negative x / y)."""
    l, t, r, b = region_box(region, custom)
    W, H = int(width), int(height)
    ox, oy = origin
    L = max(0, min(W - 1, int(round(l * W))))
    T = max(0, min(H - 1, int(round(t * H))))
    R = max(L + 1, min(W, int(round(r * W))))
    B = max(T + 1, min(H, int(round(b * H))))
    return (L + ox, T + oy, R + ox, B + oy)


# --------------------------------------------------------------------------- distance parsing
_NUM = r"\d+(?:[.,\u00a0 ]\d{3})*(?:[.,]\d+)?"
_DIST_RE = re.compile(
    r"(?<![\w.,])(" + _NUM + r")\s*(km|kms|kilometers|kilometres|m|meters|metres)\b(?!\s*/)",
    re.IGNORECASE)


def _to_float(num: str, unit_km: bool):
    s = num.replace("\u00a0", " ").strip()
    # thousands separators: 1,250 / 2 400 / 1.250 (dot + exactly 3 digits, and not a km decimal)
    m = re.fullmatch(r"(\d{1,3})([., ])(\d{3})(?:[., ](\d{3}))?", s)
    if m and (m.group(2) in (",", " ") or not unit_km or m.group(4)):
        return float("".join(g for g in m.groups() if g and g.isdigit()))
    s = s.replace(",", ".")
    try:
        return float(s)
    except ValueError:
        return None


def parse_distance_m(text: str):
    """First target distance in metres found in text, ignoring speeds (m/s, km/s). None if absent."""
    if not text:
        return None
    s = str(text)
    for m in _DIST_RE.finditer(s):
        unit = m.group(2).lower()
        km = unit.startswith("k")
        val = _to_float(m.group(1), km)
        if val is None:
            continue
        d = val * 1000.0 if km else val
        if 0 <= d <= 2_000_000:
            return d
    return None


# --------------------------------------------------------------------------- ship name matching
MANUFACTURERS = ("RSI", "AEGS", "AEGIS", "ANVL", "ANVIL", "DRAK", "DRAKE", "CRUS", "CRUSADER", "ORIG", "ORIGIN",
                 "MISC", "MRAI", "MIRAI", "ESPR", "ESPERIA", "CNOU", "XIAN", "AOPOA", "BANU", "VNCL", "VANDUUL",
                 "ARGO", "GRIN", "GREYCAT", "TMBL", "TUMBRIL", "KRIG", "KRUGER", "GAMA")
NOISE_WORDS = {
    "TARGET", "TARGETS", "TARGETING", "SHIELD", "SHIELDS", "HULL", "DIST", "DISTANCE", "SCM", "NAV", "MISSILE",
    "MISSILES", "LOCKED", "LOCK", "HOSTILE", "FRIENDLY", "NEUTRAL", "CRIMESTAT", "KM", "M", "MS", "S", "SPEED",
    "VEL", "VELOCITY", "SIGNATURE", "SIG", "IR", "EM", "CS", "SCAN", "SCANNING", "PING", "QT", "QUANTUM", "FUEL",
    "POWER", "WEAPONS", "WEAPON", "AMMO", "COUNTERMEASURES", "CM", "NOISE", "DECOY", "STATUS", "INFO", "NAME",
    "PILOT", "SHIP", "CLASS", "SIZE", "CARGO", "COMMS", "HAILING", "HAIL", "DOCKING", "DOCK", "PARTY", "ORG",
    "ALT", "ALTITUDE", "HDG", "HEADING", "GSAFE", "G", "ESP", "VTOL", "GEAR", "COUPLED", "DECOUPLED", "MASTER",
    "MODE", "FLIGHT", "READY", "ONLINE", "OFFLINE", "ON", "OFF", "SYSTEMS", "SYSTEM", "COMPONENT", "COMPONENTS",
    "THROTTLE", "BOOST", "AFTERBURNER", "AB", "MFD", "RADAR", "CONTACTS", "CONTACT", "UNKNOWN", "NONE",
}
_LETTER_FIX = str.maketrans({"1": "I", "0": "O", "5": "S", "8": "B", "|": "I", "!": "I", "$": "S", "@": "A"})


def _clean_token(tok: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", tok.upper())


def _letters(tok: str) -> str:
    return tok.translate(_LETTER_FIX)


def _line_tokens(line: str) -> list[str]:
    line = str(line or "").replace("_", " ").replace("-", " ")
    return [t for t in (_clean_token(x) for x in line.split()) if t]


def _catalog():
    import tactical_tools as tt
    rows = []
    for r in tt.SHIP_INTEL:
        rows.append((r[0], tt._norm(r[0]).upper()))
    for alias, target in tt._ALIASES.items():
        rows.append((target, tt._norm(alias).upper()))
    return rows


def _ratio(a: str, b: str) -> float:
    return difflib.SequenceMatcher(None, a, b).ratio()


def match_ship(line: str):
    """Best ship match in one OCR line -> (ship, score, manufacturer, kept tokens, i, j) or None."""
    toks = _line_tokens(line)
    if not toks:
        return None
    mfr = None
    kept = []
    for t in toks:
        lt = _letters(t)
        if lt in MANUFACTURERS and mfr is None:
            mfr = lt
            continue
        if lt in NOISE_WORDS or t in NOISE_WORDS:
            continue
        if re.fullmatch(r"[\d.,]+", t):
            continue
        kept.append(t)
    if not kept:
        return None
    cat = _catalog()
    best = None
    n = len(kept)
    for i in range(n):
        for j in range(i + 1, min(n, i + 4) + 1):
            span = kept[i:j]
            raw = " ".join(span)
            fixed = " ".join(_letters(t) for t in span)
            for cand_name, cand in cat:
                if not cand:
                    continue
                for probe in {raw, fixed}:
                    if len(probe.replace(" ", "")) < 3:
                        continue
                    sc = 1.0 if probe == cand else _ratio(probe, cand)
                    need = 0.8 if len(cand) <= 5 else 0.74
                    if sc >= need and (best is None or sc > best[1] + 1e-9 or
                                       (abs(sc - best[1]) < 1e-9 and len(cand) > best[3])):
                        best = (cand_name, sc, mfr, len(cand), i, j)
    if best is None:
        return None
    return (best[0], best[1], best[2], kept, best[4], best[5])


def _pilot_candidate(line: str):
    toks = _line_tokens(line)
    if not toks or len(toks) > 3:
        return None
    if any(_letters(t) in NOISE_WORDS or t in NOISE_WORDS for t in toks):
        return None
    if parse_distance_m(line) is not None or re.search(r"\d\s*(?:km|m)\s*/\s*s", str(line), re.IGNORECASE):
        return None
    joined = "".join(toks)
    if len(joined) < 3 or sum(c.isdigit() for c in joined) > len(joined) / 2:
        return None
    if match_ship(line) is not None:
        return None
    return " ".join(str(line).split())


def parse_target_ocr(text_or_lines) -> dict:
    """Noisy HUD / MFD OCR -> {"ship", "display", "manufacturer", "distance_m", "pilot", "lines", "found"}."""
    if text_or_lines is None:
        lines = []
    elif isinstance(text_or_lines, str):
        lines = text_or_lines.splitlines()
    else:
        lines = [str(x) for x in text_or_lines]
    lines = [l.strip() for l in lines if str(l).strip()]
    ship = None
    ship_idx = None
    ship_score = 0.0
    mfr = None
    raw_name = None
    for idx, line in enumerate(lines):
        m = match_ship(line)
        if m and m[1] > ship_score:
            ship, ship_score, mfr = m[0], m[1], m[2]
            ship_idx = idx
            raw_name = " ".join(m[3][m[4]:m[5]])
    dist = None
    order = list(range(len(lines)))
    if ship_idx is not None:
        order.sort(key=lambda k: (abs(k - ship_idx), k))
    for k in order:
        d = parse_distance_m(lines[k])
        if d is not None:
            dist = d
            break
    pilot = None
    if ship_idx is not None:
        for k in (ship_idx - 1, ship_idx + 1):
            if 0 <= k < len(lines):
                p = _pilot_candidate(lines[k])
                if p:
                    pilot = p
                    break
        if pilot is None:
            m = match_ship(lines[ship_idx])
            if m:
                kept, i, j = m[3], m[4], m[5]
                extra = kept[:i] + kept[j:]
                if extra and len(extra) <= 2 and not any(
                        (mm := match_ship(x)) is not None and mm[0] == ship for x in extra):
                    pilot = " ".join(extra)
    display = ship
    if ship and mfr:
        display = f"{mfr} {ship}"
    return {"ship": ship, "display": display, "ship_raw": raw_name, "manufacturer": mfr,
            "distance_m": dist, "pilot": pilot, "lines": lines,
            "found": bool(ship or dist is not None)}


# --------------------------------------------------------------------------- lock hysteresis
class TargetLock:
    """Holds the last good reading across transient OCR misses; clears after miss_limit misses in a row."""

    def __init__(self, miss_limit: int = 4):
        self.miss_limit = max(1, int(miss_limit))
        self.misses = 0
        self.ship = None
        self.display = None
        self.pilot = None
        self.distance_m = None
        self.locked = False
        self.seq = 0

    def update(self, parsed: dict | None) -> dict:
        parsed = parsed or {}
        hit = bool(parsed.get("ship")) or parsed.get("distance_m") is not None
        if hit:
            self.misses = 0
            new_ship = parsed.get("ship")
            if new_ship and self.ship and new_ship != self.ship:
                self.distance_m = None          # target swap: old range belongs to the old ship
                self.pilot = None
            if new_ship:
                self.ship = new_ship
                self.display = parsed.get("display") or new_ship
            if parsed.get("distance_m") is not None:
                self.distance_m = parsed.get("distance_m")
            if parsed.get("pilot"):
                self.pilot = parsed.get("pilot")
            self.locked = True
        elif self.locked:
            self.misses += 1
            if self.misses >= self.miss_limit:
                self.clear()
        self.seq += 1
        return self.snapshot()

    def clear(self):
        self.ship = self.display = self.pilot = self.distance_m = None
        self.locked = False
        self.misses = 0

    def snapshot(self) -> dict:
        return {"locked": self.locked, "ship": self.ship, "display": self.display, "pilot": self.pilot,
                "distance_m": self.distance_m, "misses": self.misses, "seq": self.seq}


# --------------------------------------------------------------------------- capture gate
def in_ship_mode(S: dict | None) -> bool:
    """True when telemetry says the player is seated in a ship (pilot or crew). Unknown -> False."""
    if not isinstance(S, dict) or not S:
        return False
    loco = S.get("actor.state.locomotion", S.get("actor.state.locomotionState"))
    if isinstance(loco, bool) or loco is None:
        name = ""
    elif isinstance(loco, (int, float)):
        name = {1: "ON_FOOT", 2: "EVA", 3: "SEATED"}.get(int(loco), "")
    else:
        name = str(loco).upper().replace("ACTOR_LOCOMOTION_STATE_", "")
    if name in ("ON_FOOT", "EVA"):
        return False
    if "SEATED" in name:
        return True
    ship = S.get("vehicle.state.name") or S.get("vehicle.state.class_name") or S.get("vehicle.state.className")
    return bool(ship) and not name


def should_capture(enabled: bool, overlay_open: bool, focused: bool, in_ship: bool) -> bool:
    return bool(enabled and overlay_open and focused and in_ship)


# --------------------------------------------------------------------------- capture + OCR
def _grab_region(region: str, custom=None):
    """Grab the Star Citizen monitor crop as a PIL RGB image. Raises RuntimeError when unavailable."""
    try:
        import mss
    except ImportError:
        raise RuntimeError("screen capture (mss) not available") from None
    from PIL import Image
    import oreocr
    with mss.mss() as sct:
        mon, _why = oreocr.pick_monitor(sct.monitors, "game", oreocr.game_window_rect())
        l, t, r, b = crop_bounds(mon["width"], mon["height"], region, custom, (mon["left"], mon["top"]))
        shot = sct.grab({"left": l, "top": t, "width": r - l, "height": b - t})
        return Image.frombytes("RGB", shot.size, shot.rgb)


def preprocess(img, scale: int = 2):
    """Upscale + grayscale + contrast stretch so small HUD text reads crisply."""
    from PIL import Image, ImageOps
    g = ImageOps.grayscale(img)
    g = ImageOps.autocontrast(g, cutoff=1)
    if scale and scale != 1:
        g = g.resize((g.width * scale, g.height * scale), Image.LANCZOS)
    return g.convert("RGB")


class OcrReader:
    """Lazily created OCR engine (oreocr.make_engine). Lives on the worker thread."""

    def __init__(self):
        self.engine = None
        self.error = None

    def available(self) -> bool:
        if self.engine is not None:
            return True
        if self.error is not None:
            return False
        try:
            import oreocr
            self.engine = oreocr.make_engine({"engine": "auto"})
            return True
        except Exception as e:
            self.error = str(e) or type(e).__name__
            return False

    def lines(self, img) -> list[str]:
        if not self.available():
            raise RuntimeError(self.error or "OCR unavailable")
        res = self.engine.lines(img)
        if asyncio.iscoroutine(res):
            res = asyncio.run(res)
        return [str(x) for x in (res or [])]


def read_once(region: str = DEFAULT_REGION, custom=None, reader: OcrReader | None = None,
              grab=None) -> dict:
    """One capture + OCR + parse. Never raises. Returns raw lines, parsed fields and elapsed ms."""
    t0 = time.monotonic()
    reader = reader or OcrReader()
    out = {"ok": False, "lines": [], "text": "", "parsed": parse_target_ocr([]), "ms": 0, "error": None,
           "region": clean_region(region)}
    try:
        img = (grab or _grab_region)(region, custom)
        lines = reader.lines(preprocess(img))
        parsed = parse_target_ocr(lines)
        if not parsed["found"]:
            from PIL import ImageOps
            inv = ImageOps.invert(preprocess(img).convert("L")).convert("RGB")
            lines2 = reader.lines(inv)
            p2 = parse_target_ocr(lines2)
            if p2["found"]:
                lines, parsed = lines2, p2
            elif lines2 and not lines:
                lines = lines2
        out.update(ok=True, lines=lines, text="\n".join(lines), parsed=parsed)
    except Exception as e:
        out["error"] = str(e) or type(e).__name__
    out["ms"] = int(round((time.monotonic() - t0) * 1000))
    return out


CREATE_NO_WINDOW = 0x08000000
WORKER_TIMEOUT_S = 20.0
WORKER_BACKOFF_S = (1.0, 2.0, 5.0, 10.0, 30.0)
HERE = Path(__file__).resolve().parent


def _fail(region, error, t0=None) -> dict:
    return {"ok": False, "lines": [], "text": "", "parsed": parse_target_ocr([]),
            "ms": 0 if t0 is None else int(round((time.monotonic() - t0) * 1000)),
            "error": error, "region": clean_region(region)}


def worker_command() -> list[str]:
    """Command that runs the headless OCR worker with the same interpreter as the dash."""
    return [sys.executable or "python", "-m", "target_ocr", "--worker"]


def worker_popen_kwargs() -> dict:
    kw = {"stdin": subprocess.PIPE, "stdout": subprocess.PIPE, "stderr": subprocess.DEVNULL,
          "cwd": str(HERE), "text": True, "encoding": "utf-8", "errors": "replace", "bufsize": 1}
    if sys.platform == "win32":
        kw["creationflags"] = CREATE_NO_WINDOW
    return kw


class OcrSubprocess:
    """Parent-side client for the headless `python -m target_ocr --worker` process.

    One request at a time (callers hold `io_lock`): write one JSON line, read one JSON line.
    A reader thread moves stdout lines into a queue so a hung worker can be timed out and killed
    (select() on pipes does not work on Windows)."""

    def __init__(self, popen=None, timeout: float = WORKER_TIMEOUT_S):
        self._popen = popen or subprocess.Popen
        self.timeout = float(timeout)
        self.proc = None
        self._lines: queue.Queue = queue.Queue()
        self._seq = 0
        self.io_lock = threading.Lock()
        self.starts = 0

    def alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def start(self):
        self.close()
        lines: queue.Queue = queue.Queue()
        self._lines = lines
        proc = self._popen(worker_command(), **worker_popen_kwargs())
        self.proc = proc
        try:   # tie the OCR worker to the Dash's job so it can't outlive the Dash (Windows)
            import apex_lifecycle
            apex_lifecycle.assign_to_job(proc.pid)
        except Exception:
            pass
        self.starts += 1

        def pump(stream=proc.stdout, q=lines):
            try:
                for line in iter(stream.readline, ""):
                    q.put(line)
            except Exception:
                pass
            finally:
                q.put(None)                      # EOF: worker exited
        threading.Thread(target=pump, name="target-ocr-pipe", daemon=True).start()
        hello = self._read_json(min(self.timeout, 15.0))
        if not isinstance(hello, dict) or hello.get("event") != "ready":
            self.close()
            raise RuntimeError("OCR worker did not start")

    def _read_json(self, timeout: float):
        deadline = time.monotonic() + timeout
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                raise TimeoutError("OCR worker timed out")
            try:
                line = self._lines.get(timeout=left)
            except queue.Empty:
                raise TimeoutError("OCR worker timed out") from None
            if line is None:
                raise EOFError("OCR worker exited")
            line = line.strip()
            if not line:
                continue
            try:
                return json.loads(line)
            except ValueError:
                continue                         # ignore stray non-JSON output

    def request(self, region: str, custom=None) -> dict:
        if not self.alive():
            raise EOFError("OCR worker not running")
        self._seq += 1
        rid = self._seq
        msg = {"id": rid, "cmd": "read", "region": clean_region(region),
               "custom": list(clean_custom(custom)) if custom is not None else None}
        try:
            self.proc.stdin.write(json.dumps(msg) + "\n")
            self.proc.stdin.flush()
        except Exception as e:
            raise EOFError(f"OCR worker pipe closed ({type(e).__name__})") from None
        deadline = time.monotonic() + self.timeout
        while True:
            res = self._read_json(max(0.01, deadline - time.monotonic()))
            if isinstance(res, dict) and res.get("id") == rid:
                res.pop("id", None)
                return res

    def close(self):
        proc, self.proc = self.proc, None
        if proc is None:
            return
        try:
            if proc.poll() is None:
                try:
                    proc.stdin.write(json.dumps({"cmd": "quit"}) + "\n")
                    proc.stdin.flush()
                except Exception:
                    pass
                try:
                    proc.stdin.close()
                except Exception:
                    pass
                try:
                    proc.wait(timeout=2.0)
                except Exception:
                    try:
                        proc.terminate()
                        proc.wait(timeout=2.0)
                    except Exception:
                        try:
                            proc.kill()
                        except Exception:
                            pass
        finally:
            for s in (getattr(proc, "stdin", None), getattr(proc, "stdout", None)):
                try:
                    if s is not None:
                        s.close()
                except Exception:
                    pass


class TargetOcrWorker:
    """Background capture + OCR loop (~2 Hz). Calls gate() -> bool before every automatic capture and
    on_result(lock_snapshot, raw_result) after each processed reading (from the worker thread).

    By default capture + OCR run in a dedicated subprocess (see module docstring). Passing `grab` or
    `reader` switches to the in-process path used by unit tests. `isolate=False` forces in-process."""

    def __init__(self, gate=None, on_result=None, hz: float = 2.0, region: str = DEFAULT_REGION,
                 custom=None, miss_limit: int = 4, grab=None, reader: OcrReader | None = None,
                 isolate: bool | None = None, popen=None, timeout: float = WORKER_TIMEOUT_S,
                 backoff=WORKER_BACKOFF_S):
        self.gate = gate or (lambda: False)
        self.on_result = on_result
        self.hz = max(0.2, min(5.0, float(hz or 2.0)))
        self.region = clean_region(region)
        self.custom = clean_custom(custom)
        self.lock = TargetLock(miss_limit)
        self.grab = grab
        self.reader = reader if reader is not None else (None if isolate is not False and grab is None else OcrReader())
        if isolate is None:
            isolate = grab is None and reader is None
        self.isolate = bool(isolate)
        if not self.isolate and self.reader is None:
            self.reader = OcrReader()
        self.last_raw = None
        self.last_error = None
        self.captures = 0
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread = None
        self._lock = threading.Lock()
        self._sub = OcrSubprocess(popen=popen, timeout=timeout) if self.isolate else None
        self._backoff = tuple(backoff) or (1.0,)
        self._failures = 0
        self._retry_at = 0.0
        self.worker_restarts = 0
        if self.isolate:
            atexit.register(self.stop)

    # ---- subprocess lifecycle
    @property
    def worker_pid(self):
        sub = self._sub
        return sub.proc.pid if sub is not None and sub.alive() else None

    def _ensure_sub(self):
        """Return a live subprocess client, or None (with last_error set) while backing off."""
        sub = self._sub
        if sub.alive():
            return sub
        if sub.proc is not None:                 # died since last request
            sub.close()
            self._note_failure("OCR worker exited")
        if self._stop.is_set():
            self.last_error = "OCR stopped"
            return None
        now = time.monotonic()
        if now < self._retry_at:
            return None
        try:
            sub.start()
        except Exception as e:
            self._note_failure(f"OCR worker failed to start: {e}")
            return None
        if self._stop.is_set():                  # stop() raced with startup
            sub.close()
            return None
        if self._failures:
            self.worker_restarts += 1
        return sub

    def _note_failure(self, why: str):
        idx = min(self._failures, len(self._backoff) - 1)
        self._retry_at = time.monotonic() + float(self._backoff[idx])
        self._failures += 1
        self.last_error = why

    def _remote_read(self, region, custom) -> dict:
        t0 = time.monotonic()
        sub = self._sub
        with sub.io_lock:
            client = self._ensure_sub()
            if client is None:
                return _fail(region, self.last_error or "OCR worker unavailable", t0)
            try:
                res = client.request(region, custom)
            except Exception as e:
                client.close()
                self._note_failure(str(e) or type(e).__name__)
                return _fail(region, self.last_error, t0)
        if not isinstance(res, dict):
            return _fail(region, "OCR worker sent an invalid reply", t0)
        self._failures = 0
        res.setdefault("region", clean_region(region))
        res.setdefault("parsed", parse_target_ocr(res.get("lines") or []))
        res.setdefault("ok", False)
        res.setdefault("lines", [])
        res.setdefault("ms", int(round((time.monotonic() - t0) * 1000)))
        res.setdefault("error", None)
        return res

    def _read(self, region, custom) -> dict:
        if self.isolate:
            return self._remote_read(region, custom)
        return read_once(region, custom, self.reader, self.grab)

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="target-ocr", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        self._wake.set()
        sub = self._sub
        if sub is not None:
            # don't block the GUI thread behind a long OCR request: close without waiting for io_lock
            try:
                sub.close()
            except Exception:
                pass

    def stop_process(self):
        """Terminate the OCR subprocess but keep the loop thread alive (OCR toggled off).
        The next gated read or TEST SNAP starts a fresh worker."""
        sub = self._sub
        if sub is not None:
            sub.close()

    def set_region(self, region, custom=None):
        with self._lock:
            self.region = clean_region(region)
            if custom is not None:
                self.custom = clean_custom(custom)
        self.lock.clear()

    def step(self) -> dict | None:
        """One gated automatic read (used by the loop and by tests)."""
        try:
            ok = bool(self.gate())
        except Exception:
            ok = False
        if not ok:
            return None
        with self._lock:
            region, custom = self.region, self.custom
        res = self._read(region, custom)
        self.captures += 1
        self.last_raw = res
        if not res.get("ok"):
            self.last_error = res.get("error")
            return res                         # capture/OCR failure is not a "target lost" miss
        self.last_error = None
        snap = self.lock.update(res["parsed"])
        if self.on_result:
            try:
                self.on_result(snap, res)
            except Exception:
                pass
        return res

    def snap_once(self) -> dict:
        """Explicit TEST SNAP: capture regardless of focus / mode gates."""
        with self._lock:
            region, custom = self.region, self.custom
        res = self._read(region, custom)
        self.last_raw = res
        return res

    def _run(self):
        period = 1.0 / self.hz
        while not self._stop.is_set():
            t0 = time.monotonic()
            try:
                self.step()
            except Exception as e:
                self.last_error = str(e)
            wait = max(0.05, period - (time.monotonic() - t0))
            self._wake.wait(wait)
            self._wake.clear()


def worker_main(stdin=None, stdout=None) -> int:
    """Headless subprocess: JSON-lines request/response, single-threaded, owns mss + the OCR engine."""
    stdin = stdin or sys.stdin
    stdout = stdout or sys.stdout
    reader = OcrReader()

    def emit(obj):
        stdout.write(json.dumps(obj) + "\n")
        stdout.flush()

    emit({"event": "ready", "pid": os.getpid()})
    for line in stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        if not isinstance(msg, dict):
            continue
        if msg.get("cmd") == "quit":
            break
        if msg.get("cmd") != "read":
            continue
        region = clean_region(msg.get("region"))
        custom = msg.get("custom")
        try:
            res = read_once(region, custom, reader, None)
        except Exception as e:                   # read_once already guards; belt and braces
            res = _fail(region, str(e) or type(e).__name__)
        res["id"] = msg.get("id")
        try:
            emit(res)
        except Exception:
            break
    return 0


if __name__ == "__main__":
    if "--worker" in sys.argv[1:]:
        sys.exit(worker_main())


def fmt_km(m) -> str:
    if m is None:
        return "—"
    return f"{m / 1000:.1f} km" if m >= 1000 else f"{int(round(m))} m"


def status_text(res: dict | None) -> str:
    """1-line TEST SNAP / live status, English source (UI translates the fixed phrases)."""
    if not res:
        return "OCR: idle"
    if not res.get("ok"):
        return "OCR unavailable"
    p = res.get("parsed") or {}
    ms = res.get("ms", 0)
    if not p.get("found"):
        return f"OCR: no target text found ({ms}ms)"
    bits = []
    if p.get("display"):
        bits.append(p["display"])
    if p.get("distance_m") is not None:
        bits.append(fmt_km(p["distance_m"]))
    return "OCR: " + " · ".join(bits) + f" ({ms}ms)"


# --------------------------------------------------------------------------- relative velocity / closure rate
class ClosureTracker:
    """Smoothed relative velocity from Target OCR distance samples over time.

    Sign convention (pilot readout): POSITIVE = closing, NEGATIVE = opening, in m/s.
    Uses a least-squares slope over a short rolling window, drops single-sample outliers
    (OCR misreads) and resets on a target switch or a jump larger than ``jump_m``.
    """

    def __init__(self, window_s: float = 4.0, deadband_ms: float = 8.0, jump_m: float = 5000.0,
                 outlier_m: float = 1500.0):
        from collections import deque
        self.window_s = float(window_s)
        self.deadband = float(deadband_ms)
        self.jump_m = float(jump_m)
        self.outlier_m = float(outlier_m)
        self.samples = deque()
        self.target_key = None
        self._pending_outlier = None

    def reset(self):
        self.samples.clear()
        self._pending_outlier = None

    def add(self, t: float, distance_m, target_key=None) -> bool:
        """Add a sample. Returns True if it was accepted."""
        try:
            d = None if distance_m is None else float(distance_m)
        except (TypeError, ValueError):
            d = None
        if target_key is not None and self.target_key is not None and target_key != self.target_key:
            self.reset()                      # target switch: old range belongs to the old ship
        if target_key is not None:
            self.target_key = target_key
        if d is None or d < 0 or d != d:
            return False
        t = float(t)
        if self.samples and t <= self.samples[-1][0]:
            return False
        if self.samples:
            gap = abs(d - self.samples[-1][1])
            if gap > self.jump_m:
                self.reset()                  # teleport / new lock far away
            elif gap > self.outlier_m and len(self.samples) >= 2:
                # one wild OCR read is ignored; two in a row means the range really changed
                if self._pending_outlier is None:
                    self._pending_outlier = d
                    return False
                self.reset()
        self._pending_outlier = None
        self.samples.append((t, d))
        while len(self.samples) > 2 and t - self.samples[0][0] > self.window_s:
            self.samples.popleft()
        return True

    def slope(self):
        """d(distance)/dt in m/s (negative = closing), or None with too little data."""
        pts = list(self.samples)
        if len(pts) < 2 or pts[-1][0] - pts[0][0] < 0.4:
            return None
        n = len(pts)
        mt = sum(p[0] for p in pts) / n
        md = sum(p[1] for p in pts) / n
        den = sum((p[0] - mt) ** 2 for p in pts)
        if den <= 0:
            return None
        return sum((p[0] - mt) * (p[1] - md) for p in pts) / den

    def closure_mps(self):
        """Relative velocity, positive = closing."""
        s = self.slope()
        return None if s is None else -s

    def state(self) -> str:
        c = self.closure_mps()
        if c is None:
            return "—"
        if c >= self.deadband:
            return "CLOSING"
        if c <= -self.deadband:
            return "OPENING"
        return "HOLDING"

    def distance(self):
        return self.samples[-1][1] if self.samples else None

    def readout(self) -> dict:
        c = self.closure_mps()
        st = self.state()
        if c is None:
            text = "— m/s"
        elif st == "HOLDING":
            text = f"{c:+.0f} m/s HOLDING"
        else:
            text = f"{c:+.0f} m/s {st}"
        return {"closure_mps": None if c is None else round(c, 1), "closure_state": st,
                "closure_text": text, "distance_m": self.distance()}


def closing_beep_due(closure_mps, distance_m, locked: bool, last_beep_t, now: float,
                     enabled: bool = True, min_mps: float = 20.0, combat_range_m: float = 10000.0,
                     cooldown_s: float = 1.5) -> bool:
    """True when the closing beep should fire: enabled, locked target, closing faster than
    ``min_mps``, within combat range, and outside the cooldown."""
    if not enabled or not locked or closure_mps is None:
        return False
    if closure_mps <= min_mps:
        return False
    if distance_m is None or distance_m > combat_range_m:
        return False
    if last_beep_t is not None and now - last_beep_t < cooldown_s:
        return False
    return True
