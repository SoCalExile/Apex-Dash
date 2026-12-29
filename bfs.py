"""Blue-Force Squadron (BFS): org wingman heartbeats, relative range / bearing and separation alarm.

Pure helpers (no Qt) shared by the native dash, the bridge and the tests.
Positions ride on the Org Relay as `pos` [x, y, z] (metres, same frame) and/or
`lat` / `lon` / `alt_m` / `body` (planet-local, from passive SC 5.0 / NAV telemetry).
"""
from __future__ import annotations

import math
import struct
import time

BFS_TTL_S = 30.0
SEP_DEFAULT_KM = 1.35
SEP_MIN_KM, SEP_MAX_KM, SEP_STEP_KM = 1.0, 3.0, 0.1
SEP_COOLDOWN_S = 12.0
CRITICAL_PCT = 25.0


def _num(v):
    try:
        if v is None or isinstance(v, bool):
            return None
        f = float(v)
        return f if math.isfinite(f) else None
    except (TypeError, ValueError):
        return None


def clamp_sep_km(v, default=SEP_DEFAULT_KM) -> float:
    f = _num(v)
    if f is None:
        return default
    return round(max(SEP_MIN_KM, min(SEP_MAX_KM, f)), 2)


def clean_pos(v):
    if isinstance(v, dict):
        v = [v.get("x"), v.get("y"), v.get("z")]
    if not isinstance(v, (list, tuple)) or len(v) < 3:
        return None
    xyz = [_num(c) for c in v[:3]]
    return xyz if all(c is not None for c in xyz) else None


def _pct(v):
    x = _num(v)
    return None if x is None else max(0.0, min(100.0, x))


def clean_member(body: dict, callsign: str = "", uid: str = "") -> dict:
    """Normalise one heartbeat payload."""
    body = body if isinstance(body, dict) else {}
    lat, lon = _num(body.get("lat")), _num(body.get("lon"))
    mode = str(body.get("mode") or "").upper().replace("VEHICLE_MASTER_MODE_", "")[:12]
    hdg = _num(body.get("hdg"))
    return {
        "uid": str(uid or body.get("uid") or "")[:64],
        "callsign": str(body.get("callsign") or callsign or "Pilot")[:40],
        "ship": str(body.get("ship") or "")[:40],
        "pos": clean_pos(body.get("pos")),
        "lat": lat if lat is not None and -90 <= lat <= 90 else None,
        "lon": lon if lon is not None and -180 <= lon <= 180 else None,
        "alt_m": _num(body.get("alt_m")),
        "body": str(body.get("body") or "")[:60],
        "hdg": None if hdg is None else hdg % 360.0,
        "shields_pct": _pct(body.get("shields_pct")),
        "hull_pct": _pct(body.get("hull_pct")),
        "mode": mode,
        "locked": bool(body.get("locked")),
        "downed": bool(body.get("downed")),
    }


def _gc(lat1, lon1, lat2, lon2, radius_m):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dl = math.radians(lon2 - lon1)
    h = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * radius_m * math.asin(min(1.0, math.sqrt(h)))


def _bearing(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dl = math.radians(lon2 - lon1)
    y = math.sin(dl) * math.cos(p2)
    x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return math.degrees(math.atan2(y, x)) % 360.0


def relative(own: dict | None, mate: dict | None, radius_m: float = 1_000_000.0):
    """(distance_m, relative bearing deg) from ownship to mate, or (None, None)."""
    own, mate = own or {}, mate or {}
    dist = brg = None
    a, b = clean_pos(own.get("pos")), clean_pos(mate.get("pos"))
    if a and b:
        dx, dy, dz = b[0] - a[0], b[1] - a[1], b[2] - a[2]
        dist = math.sqrt(dx * dx + dy * dy + dz * dz)
        brg = math.degrees(math.atan2(dx, dy)) % 360.0 if (dx or dy) else None
    elif None not in (own.get("lat"), own.get("lon"), mate.get("lat"), mate.get("lon")):
        ba, bb = str(own.get("body") or "").lower(), str(mate.get("body") or "").lower()
        if ba and bb and ba != bb:
            return None, None
        surf = _gc(own["lat"], own["lon"], mate["lat"], mate["lon"], radius_m)
        dz = (_num(mate.get("alt_m")) or 0.0) - (_num(own.get("alt_m")) or 0.0)
        dist = math.hypot(surf, dz)
        brg = _bearing(own["lat"], own["lon"], mate["lat"], mate["lon"]) if surf > 0.5 else None
    if brg is not None and own.get("hdg") is not None:
        brg = (brg - float(own["hdg"])) % 360.0
    return dist, brg


def fmt_range(m) -> str:
    if m is None:
        return "— km"
    if m < 1000:
        return f"{int(round(m))} m"
    return f"{m / 1000:.1f} km"


def fmt_rel(dist_m, brg) -> str:
    s = fmt_range(dist_m)
    if brg is not None:
        s += f" · {int(round(brg)) % 360:03d}°"
    return s


def build_rows(own: dict | None, members: list, threshold_km: float = SEP_DEFAULT_KM) -> dict:
    """Rows for the BFS board + separation summary.

    A row is separated when it is beyond the threshold; ownship is separated when the nearest
    live wingman is beyond the threshold. Downed wingmen never trigger the alarm."""
    thr_km = clamp_sep_km(threshold_km)
    thr_m = thr_km * 1000.0
    rows = []
    for m in members or []:
        if not isinstance(m, dict):
            continue
        row = dict(m)
        if m.get("distance_m") is not None:          # demo / pre-computed rows
            dist, brg = _num(m.get("distance_m")), _num(m.get("rel_bearing_deg"))
        else:
            dist, brg = relative(own, m)
        row["distance_m"], row["rel_bearing_deg"] = dist, brg
        row["range_text"] = fmt_rel(dist, brg)
        down = bool(m.get("downed"))
        row["separated"] = bool(not down and dist is not None and dist > thr_m)
        sh, hu = _num(m.get("shields_pct")), _num(m.get("hull_pct"))
        if down:
            badge, kind = "DOWN", "down"
        elif m.get("locked"):
            badge, kind = "LOCKED", "locked"
        elif (sh is not None and sh <= CRITICAL_PCT) or (hu is not None and hu <= CRITICAL_PCT):
            badge, kind = "CRITICAL", "critical"
        else:
            badge, kind = (m.get("mode") or "—"), "mode"
        row["badge"], row["badge_kind"] = badge, kind
        rows.append(row)
    rows.sort(key=lambda r: (r["distance_m"] is None, r["distance_m"] if r["distance_m"] is not None else 0))
    live = [r["distance_m"] for r in rows if not r.get("downed") and r["distance_m"] is not None]
    nearest = min(live) if live else None
    own_sep = bool(nearest is not None and nearest > thr_m)
    sep = any(r["separated"] for r in rows) or own_sep
    return {"rows": rows, "separated": sep, "own_separated": own_sep, "nearest_m": nearest,
            "threshold_km": thr_km}


class SeparationAlarm:
    """Rate-limited trigger: True at most once per cooldown while separated."""

    def __init__(self, cooldown_s: float = SEP_COOLDOWN_S):
        self.cooldown_s = float(cooldown_s)
        self.last = None

    def update(self, separated: bool, enabled: bool = True, now: float | None = None) -> bool:
        now = time.monotonic() if now is None else now
        if not separated:
            self.last = None          # re-arm so a fresh separation alarms immediately
            return False
        if not enabled:
            return False
        if self.last is None or now - self.last >= self.cooldown_s:
            self.last = now
            return True
        return False


def _wav(samples, rate=22050) -> bytes:
    data = b"".join(struct.pack("<h", int(max(-1.0, min(1.0, s)) * 32000)) for s in samples)
    return (b"RIFF" + struct.pack("<I", 36 + len(data)) + b"WAVEfmt " +
            struct.pack("<IHHIIHH", 16, 1, 1, rate, rate * 2, 2, 16) + b"data" + struct.pack("<I", len(data)) + data)


def separation_wav() -> bytes:
    """Two-tone descending alarm (short, crisp)."""
    rate = 22050
    out = []
    for freq, dur in ((1175.0, 0.13), (0.0, 0.04), (880.0, 0.2)):
        n = int(rate * dur)
        for i in range(n):
            env = min(1.0, i / 80.0, (n - i) / 200.0)
            out.append(0.0 if not freq else 0.55 * env * math.sin(2 * math.pi * freq * i / rate))
    return _wav(out, rate)


def closing_wav() -> bytes:
    """Soft short closing beep."""
    rate = 22050
    n = int(rate * 0.07)
    out = []
    for i in range(n):
        env = min(1.0, i / 60.0, (n - i) / 300.0)
        out.append(0.35 * env * math.sin(2 * math.pi * 1568.0 * i / rate))
    return _wav(out, rate)


def play(data: bytes) -> bool:
    """Async, never blocks, never raises, silent off Windows."""
    try:
        import apex
        return bool(apex.play_wav_bytes(data, 80))
    except Exception:
        return False


def demo_members() -> list:
    """Sample orgmates for probe / demo mode (distances relative to ownship)."""
    return [
        {"callsign": "Vanguard", "ship": "Anvil F7C Hornet", "distance_m": 620, "rel_bearing_deg": 35,
         "shields_pct": 92, "hull_pct": 100, "mode": "SCM", "locked": False, "downed": False},
        {"callsign": "Wraith", "ship": "Aegis Gladius", "distance_m": 840, "rel_bearing_deg": 318,
         "shields_pct": 64, "hull_pct": 88, "mode": "SCM", "locked": True, "downed": False},
        {"callsign": "Kestrel", "ship": "Drake Cutlass Black", "distance_m": 1180, "rel_bearing_deg": 142,
         "shields_pct": 18, "hull_pct": 71, "mode": "SCM", "locked": False, "downed": False},
        {"callsign": "Nomad-7", "ship": "MISC Freelancer", "distance_m": 1640, "rel_bearing_deg": 210,
         "shields_pct": 80, "hull_pct": 95, "mode": "NAV", "locked": False, "downed": False},
    ]


def demo_snapshot() -> dict:
    return {"ok": True, "demo": True, "ttl_s": BFS_TTL_S, "members": demo_members(), "own": {"hdg": 247.0}}
