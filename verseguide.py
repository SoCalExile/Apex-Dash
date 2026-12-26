"""Standalone NAV for Apex Dynamics Flight Dash (works alongside VerseGuide Desktop).

Star Citizen's /showlocation chat command copies the player's position to the
Windows clipboard, e.g.

    Coordinates: x:-123456.78 y:234567.89 z:-34567.89
    Zone: Stanton2_Daymar

Apex Dash reads that clipboard text **read-only** (OpenClipboard ->
GetClipboardData(CF_UNICODETEXT) -> GlobalLock -> copy -> GlobalUnlock ->
CloseClipboard). It never clears, empties or rewrites the clipboard, so
VerseGuide Desktop keeps picking up exactly the same /showlocation pings.

Between pings the position is dead-reckoned from the ship's live telemetry
(heading + speed) on the sphere of the body; every new ping snaps it back to
the exact fix. Custom POIs (saved here, or pasted as VerseGuide "lat, lon" or
/showlocation x/y/z, or a SCAR grid code) live in nav_pois.json and give great-circle steering.

Dash no longer connects to VerseGuide Desktop's Local API (port 2950): that API
only accepts the signed VerseMFD app. The class keeps its old name/API so
bridge.py and the NAV views stay compatible.
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import re
import sys
import threading
import time
import uuid
from pathlib import Path

log = logging.getLogger("verseguide")

VERSION = "2.0"
DEFAULTS = {"enabled": True, "host": "127.0.0.1", "port": 2950, "client_id": "", "token": ""}
OVERLAYS = ("route", "guide", "card")
CLIP_POLL_S = 0.35
FALLBACK_RADIUS_M = 300_000.0
QT_SPEED_MS = 2000.0          # faster than this = quantum travel: hold the estimate
ARRIVE_M = 500.0
ON_COURSE_DEG = 4.0
MAX_POIS = 500

I_HDG = "vehicle.state.flight.instruments.heading"
I_SPD = "vehicle.state.flight.instruments.speed"
I_ALT = "vehicle.state.flight.instruments.altitude"


def _num(v):
    if isinstance(v, bool):
        return None
    try:
        v = float(v)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


# ------------------------------------------------------------------ parsing
_N = r"[-+]?(?:\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:[.,]\d+)?|[.,]\d+)(?:[eE][-+]?\d+)?"


def _f(s: str):
    s = s.strip()
    if "," in s and "." not in s:
        if s.count(",") == 1 and len(s.rsplit(",", 1)[1]) != 3:
            s = s.replace(",", ".")      # decimal comma
        else:
            s = s.replace(",", "")      # thousands separators
    else:
        s = s.replace(",", "")
    return _num(s)


_XYZ = {a: re.compile(r"(?<![A-Za-z])" + a + r"\s*[:=]\s*(" + _N + ")", re.I) for a in "xyz"}
_BODY = re.compile(r"^\s*(?:zone|planet|moon|body|location)\s*[:=]\s*(.+?)\s*$", re.I | re.M)

_LL_PAIR = re.compile(
    r"^\s*(?:lat(?:itude)?\s*[:=]?\s*)?(" + _N + r")\s*(?:°|º|deg)?\s*([NSns])?\s*(?:[,;/]|\s)\s*"
    r"(?:lon(?:gitude)?\s*[:=]?\s*)?(" + _N + r")\s*(?:°|º|deg)?\s*([EWew])?\s*$")
_LL_LAT = re.compile(r"lat(?:itude)?\s*[:=]?\s*(" + _N + r")\s*(?:°|º)?\s*([NSns])?", re.I)
_LL_LON = re.compile(r"lon(?:gitude)?\s*[:=]?\s*(" + _N + r")\s*(?:°|º)?\s*([EWew])?", re.I)


def xyz_to_ll(x: float, y: float, z: float) -> dict:
    r = math.sqrt(x * x + y * y + z * z)
    if r <= 0:
        raise ValueError("zero coordinates")
    return {"lat": math.degrees(math.asin(max(-1.0, min(1.0, z / r)))),
            "lon": math.degrees(math.atan2(y, x)), "radius_m": r}


def parse_showlocation(text) -> dict | None:
    """Parse /showlocation clipboard text -> {x, y, z, lat, lon, radius_m, body, kind:'xyz'} or None."""
    if not isinstance(text, str) or not text.strip():
        return None
    vals = {}
    for a, rx in _XYZ.items():
        m = rx.search(text)
        if not m:
            return None
        v = _f(m.group(1))
        if v is None:
            return None
        vals[a] = v
    try:
        ll = xyz_to_ll(vals["x"], vals["y"], vals["z"])
    except ValueError:
        return None
    body = None
    m = _BODY.search(text)
    if m:
        body = m.group(1).strip()[:64] or None
    return {**vals, **ll, "body": body, "kind": "xyz"}


def parse_latlon(text) -> dict | None:
    """Parse a pasted lat/lon ('-10.3, 93.0', '-10.3° 93.0°', '-10.3°S 93.0°E', 'lat: -10.3 lon: 93')."""
    if not isinstance(text, str):
        return None
    t = text.strip()
    if not t or len(t) > 200:
        return None
    lat = lon = None
    ml, mo = _LL_LAT.search(t), _LL_LON.search(t)
    if ml and mo:
        lat, lon = _f(ml.group(1)), _f(mo.group(1))
        hs_lat, hs_lon = ml.group(2), mo.group(2)
    else:
        m = _LL_PAIR.match(t)
        if not m:
            return None
        lat, lon = _f(m.group(1)), _f(m.group(3))
        hs_lat, hs_lon = m.group(2), m.group(4)
    if lat is None or lon is None:
        return None
    if hs_lat and hs_lat.upper() == "S":
        lat = -abs(lat)
    if hs_lon and hs_lon.upper() == "W":
        lon = -abs(lon)
    if not (-90.0 <= lat <= 90.0) or not (-360.0 <= lon <= 360.0):
        return None
    lon = ((lon + 180.0) % 360.0) - 180.0
    return {"lat": lat, "lon": lon, "kind": "latlon"}


def parse_coords(text) -> dict | None:
    """/showlocation x/y/z first, else lat/lon, else a SCAR grid code (centre of its cell)."""
    return parse_showlocation(text) or parse_latlon(text) or parse_scar(text)


# ------------------------------------------------------------------ SCAR (Star Citizen Area Reference)
# SCAR was created by Murphy of the Murphy Exploration Group; formula published by
# VerseGuide at https://verseguide.com/tools/scar (verseguide-scar.mjs). Latitude north
# positive, longitude east positive (-180..180).
_SCAR_BANDS = "CDEFGHJKLMNPQRSTUVWX"          # 20 bands, -80..+80, 8 deg each (per the SCAR spec)
_SCAR_A24 = "ABCDEFGHJKLMNPQRSTUVWXYZ"        # sector letters (skip I, O)
_SCAR_ROWS = "ABCDEFGHJKLMNPQR"               # 16 sector rows per band, south -> north
_SCAR_LAST = "ABCDEFGHJKLM0NPQRSTUVWXYZ"      # 5x5 last-letter grid, W->E, N->S, centre '0'
_SCAR_EPS = 1e-9


def _scar_mod(n, m):
    return ((n % m) + m) % m


def _scar_norm_lon(lon):
    return ((lon + 180.0) % 360.0) - 180.0


def _scar_parts(lat: float, lon: float):
    """Return (zone, band, easting, northing, quad, keypad, last) or None."""
    lat, lon = _num(lat), _num(lon)
    if lat is None or lon is None or not -90.0 <= lat <= 90.0:
        return None
    lon = _scar_norm_lon(lon)
    shifted = (lon - 180.0 if lon >= 180.0 else lon) + 180.0
    zone = max(1, min(60, int(math.floor(shifted / 6.0)) + 1))
    if abs(lat) <= 80.0:
        band = _SCAR_BANDS[max(0, min(19, int(math.floor((lat + 80.0) / 8.0))))]
    elif lat > 0:
        band = "Y" if lon < 0 else "Z"
    else:
        band = "A" if lon < 0 else "B"
    mlon = _scar_mod(lon + 180.0, 360.0)
    if abs(lat) == 90.0:
        x = 1
    else:
        x = int(math.floor(mlon / 0.5)) + 1
    pick = _scar_mod(x, 24) or 24
    east = _SCAR_A24[pick - 1]
    if abs(lat) > 80.0:
        idx = _scar_mod(int(math.floor(((lat - 80.0) if lat > 0 else (lat + 90.0)) / 0.5)), 24)
    else:
        idx = _scar_mod(int(math.floor((lat + 80.0) / 0.5)), 16)
    north = _SCAR_A24[idx]
    f_lat = _scar_mod((lat + 90.0) / 0.5, 1.0)
    f_lon = _scar_mod(mlon / 0.5, 1.0)
    lat_high, lon_high = f_lat >= 0.5, f_lon >= 0.5
    quad = (1 if not lon_high else 2) if lat_high else (3 if not lon_high else 4)
    ke = int(math.floor(6.0 * (f_lon - 0.5 if lon_high else f_lon)))
    kn = int(math.floor(6.0 * (f_lat - 0.5 if lat_high else f_lat)))
    ke, kn = min(ke, 2), min(kn, 2)
    keypad = (2 - kn) * 3 + ke + 1
    de = int(math.floor(_scar_mod((lon + 180.0) * 60.0, 5.0))) % 5
    dn = int(math.floor(_scar_mod((lat + 90.0) * 60.0, 5.0))) % 5
    last = _SCAR_LAST[(4 - dn) * 5 + de]
    return zone, band, east, north, quad, keypad, last


def to_scar(lat: float, lon: float) -> str | None:
    """SCAR designation of a lat/lon, e.g. to_scar(42.55, -113.73) == '12T-NF47 / G'."""
    p = _scar_parts(lat, lon)
    if p is None:
        return None
    zone, band, east, north, quad, keypad, last = p
    return f"{zone:02d}{band}-{east}{north}{quad}{keypad} / {last}"


_SCAR_RX = re.compile(
    r"^\s*(\d{1,2})\s*([A-Z])"
    r"(?:\s*-?\s*([A-Z])\s*([A-Z])"
    r"(?:\s*([1-4])"
    r"(?:\s*([1-9])"
    r"(?:\s*(?:/|\s)\s*([A-Z0]))?)?)?)?\s*$")


def parse_scar_parts(code) -> dict | None:
    """Parse a SCAR code (full or partial, any spacing, case-insensitive) -> parts dict or None."""
    if not isinstance(code, str) or not code.strip() or len(code) > 40:
        return None
    m = _SCAR_RX.match(code.upper().replace("\u2212", "-"))
    if not m:
        return None
    zone = int(m.group(1))
    band = m.group(2)
    if not 1 <= zone <= 60 or band not in "ABCDEFGHJKLMNPQRSTUVWXYZ":
        return None
    east, north, quad, keypad, last = m.group(3), m.group(4), m.group(5), m.group(6), m.group(7)
    if last == "O":
        last = "0"
    if last is not None and last not in _SCAR_LAST:
        return None
    if east is not None:
        col_set = _SCAR_A24[:12] if zone % 2 else _SCAR_A24[12:]
        if east not in col_set:
            return None
        if band in "CDEFGHJKLMNPQRSTUVWX":
            if north not in _SCAR_ROWS:
                return None
        elif north not in _SCAR_A24[:20]:
            return None
    return {"zone": zone, "band": band, "east": east, "north": north,
            "quad": int(quad) if quad else None, "keypad": int(keypad) if keypad else None, "last": last}


def from_scar(code: str) -> tuple[float, float] | None:
    """Centre (lat, lon) of the cell named by a SCAR code ('12T-NF47 / G', '12T-NF47/G',
    '12T-NF47 G', '12t nf47 g', or partial '12T-NF47', '12T-NF4', '12T-NF', '12T')."""
    p = parse_scar_parts(code)
    if p is None:
        return None
    zone, band = p["zone"], p["band"]
    lon0 = -180.0 + (zone - 1) * 6.0
    if band in _SCAR_BANDS:
        lat0, lat_h = -80.0 + _SCAR_BANDS.index(band) * 8.0, 8.0
    elif band in "YZ":
        lat0, lat_h = 80.0, 10.0
    else:
        lat0, lat_h = -90.0, 10.0
    if p["east"] is None:
        return lat0 + lat_h / 2.0, _scar_norm_lon(lon0 + 3.0)
    col_set = _SCAR_A24[:12] if zone % 2 else _SCAR_A24[12:]
    lon = lon0 + col_set.index(p["east"]) * 0.5
    if band in _SCAR_BANDS:
        lat = lat0 + _SCAR_ROWS.index(p["north"]) * 0.5
    else:
        lat = lat0 + _SCAR_A24.index(p["north"]) * 0.5
    size = 0.5
    if p["quad"] is not None:
        q = p["quad"]
        size = 0.25
        if q in (1, 2):
            lat += 0.25
        if q in (2, 4):
            lon += 0.25
    if p["keypad"] is not None:
        k = p["keypad"] - 1
        lat += (2 - k // 3) * (0.25 / 3.0)
        lon += (k % 3) * (0.25 / 3.0)
        size = 0.25 / 3.0
    if p["last"] is not None:
        i = _SCAR_LAST.index(p["last"])
        lat += (4 - i // 5) / 60.0
        lon += (i % 5) / 60.0
        size = 1.0 / 60.0
    return lat + size / 2.0, _scar_norm_lon(lon + size / 2.0)


def parse_scar(text) -> dict | None:
    """SCAR code -> {lat, lon, kind:'scar', scar} at the centre of the named cell, or None."""
    ll = from_scar(text) if isinstance(text, str) else None
    if ll is None:
        return None
    return {"lat": ll[0], "lon": ll[1], "kind": "scar", "scar": to_scar(*ll)}


# ------------------------------------------------------------------ sphere math
def gc_distance_m(lat1, lon1, lat2, lon2, radius) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dl = math.radians(lon2 - lon1)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2.0 * radius * math.asin(min(1.0, math.sqrt(a)))


def gc_bearing_deg(lat1, lon1, lat2, lon2) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dl = math.radians(lon2 - lon1)
    y = math.sin(dl) * math.cos(p2)
    x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return math.degrees(math.atan2(y, x)) % 360.0


def angle_diff(a, b) -> float:
    """a - b wrapped to (-180, 180]."""
    return ((a - b + 540.0) % 360.0) - 180.0


def move_along(lat, lon, heading_deg, dist_m, radius):
    """Destination point after travelling dist_m along heading on a sphere of given radius."""
    if radius <= 0 or dist_m == 0:
        return lat, lon
    d = dist_m / radius
    p1, l1, th = math.radians(lat), math.radians(lon), math.radians(heading_deg)
    p2 = math.asin(max(-1.0, min(1.0, math.sin(p1) * math.cos(d) + math.cos(p1) * math.sin(d) * math.cos(th))))
    l2 = l1 + math.atan2(math.sin(th) * math.sin(d) * math.cos(p1), math.cos(d) - math.sin(p1) * math.sin(p2))
    return math.degrees(p2), ((math.degrees(l2) + 180.0) % 360.0) - 180.0


def vgm_dist_moved(est, fix, radius) -> bool:
    """True once dead reckoning moved the estimate more than 5 m from the last fix."""
    return gc_distance_m(fix["lat"], fix["lon"], est["lat"], est["lon"], radius) > 5.0


def fmt_dist(m) -> str:
    if m is None:
        return "—"
    if m < 1000:
        return f"{m:,.0f} m"
    if m < 100_000:
        return f"{m / 1000:,.1f} km"
    return f"{m / 1000:,.0f} km"


def fmt_eta(s) -> str:
    if s is None or not math.isfinite(s) or s < 0:
        return "—"
    s = int(round(s))
    if s >= 3600:
        return f"{s // 3600}h{(s % 3600) // 60:02d}m"
    return f"{s // 60}:{s % 60:02d}"


# ------------------------------------------------------------------ clipboard (READ-ONLY)
def read_clipboard_text():
    """Return the Windows clipboard text, or None. Strictly read-only: opens, copies the
    CF_UNICODETEXT string, closes. Never empties or writes the clipboard."""
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    user32.OpenClipboard.argtypes = [wintypes.HWND]
    user32.OpenClipboard.restype = wintypes.BOOL
    user32.CloseClipboard.argtypes = []
    user32.CloseClipboard.restype = wintypes.BOOL
    user32.IsClipboardFormatAvailable.argtypes = [wintypes.UINT]
    user32.IsClipboardFormatAvailable.restype = wintypes.BOOL
    user32.GetClipboardData.argtypes = [wintypes.UINT]
    user32.GetClipboardData.restype = wintypes.HANDLE
    kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalUnlock.restype = wintypes.BOOL
    CF_UNICODETEXT = 13
    opened = False
    for _ in range(3):                      # another app may hold it briefly; just try again
        if user32.OpenClipboard(None):
            opened = True
            break
        time.sleep(0.01)
    if not opened:
        return None
    try:
        if not user32.IsClipboardFormatAvailable(CF_UNICODETEXT):
            return ""
        h = user32.GetClipboardData(CF_UNICODETEXT)
        if not h:
            return None
        p = kernel32.GlobalLock(h)
        if not p:
            return None
        try:
            return ctypes.wstring_at(p)
        finally:
            kernel32.GlobalUnlock(h)
    finally:
        user32.CloseClipboard()


def _body_from_state(state: dict):
    parts = []
    for idx in range(8):
        pre = f"actor.state.location.hierarchy.{idx}."
        name = None
        for k in ("displayName", "display_name", "id"):
            v = state.get(pre + k)
            if v:
                name = str(v)
                break
        if not name:
            break
        parts.append(name)
    if not parts:
        return None
    # SC 5.0 hierarchy is System > Star > Planet > Moon > Outpost: pick deepest known planet/moon first
    for p in reversed(parts):
        k = body_key(p)
        if k and k in _BODY_TABLE:
            return _BODY_TABLE[k][0]
    for p in reversed(parts):
        if _norm_body(p) not in _SYSTEMS and not _norm_body(p).endswith("system"):
            return p
    return parts[-1]


def _norm_body(b):
    return re.sub(r"[^a-z0-9]", "", str(b or "").lower())


# ------------------------------------------------------------------ body names
# Canonical body keys shared by the POI database (StarMap planet names), /showlocation
# "Zone:" strings (e.g. Stanton2_Daymar, Stanton2b) and PlanetFab map file names.
_BODY_TABLE = {
    # key: (display, radius_m, aliases...)
    "hurston": ("Hurston", 1_000_000, ("stanton1",)),
    "arial": ("Arial", 344_500, ("stanton1a",)),
    "aberdeen": ("Aberdeen", 274_000, ("stanton1b",)),
    "magda": ("Magda", 340_830, ("stanton1c",)),
    "ita": ("Ita", 325_000, ("stanton1d",)),
    "crusader": ("Crusader", 7_450_000, ("stanton2",)),
    "cellin": ("Cellin", 260_000, ("stanton2a",)),
    "daymar": ("Daymar", 295_000, ("stanton2b",)),
    "yela": ("Yela", 313_000, ("stanton2c",)),
    "arccorp": ("ArcCorp", 800_000, ("stanton3",)),
    "lyria": ("Lyria", 223_000, ("stanton3a",)),
    "wala": ("Wala", 283_000, ("stanton3b",)),
    "microtech": ("microTech", 1_000_000, ("stanton4",)),
    "calliope": ("Calliope", 240_000, ("stanton4a",)),
    "clio": ("Clio", 337_170, ("stanton4b",)),
    "euterpe": ("Euterpe", 213_000, ("stanton4c",)),
    "pyro1": ("Pyro I", 411_700, ("pyro1", "pyroi")),
    "monox": ("Monox", 529_500, ("pyro2", "pyroii")),
    "bloom": ("Bloom", 413_900, ("pyro3", "pyroiii")),
    "pyro4": ("Pyro IV", 321_400, ("pyro4", "pyroiv")),
    "pyro5": ("Pyro V", 7_812_300, ("pyro5", "pyrov")),
    "ignis": ("Ignis", 393_170, ("pyro5a",)),
    "vatra": ("Vatra", 365_810, ("pyro5b",)),
    "adir": ("Adir", 431_000, ("pyro5c",)),
    "fairo": ("Fairo", 392_240, ("pyro5d",)),
    "fuego": ("Fuego", 465_670, ("pyro5e",)),
    "vuur": ("Vuur", 452_830, ("pyro5f",)),
    "terminus": ("Terminus", 285_000, ("pyro6", "pyrovi")),
    "delamar": ("Delamar", 65_000, ()),
    "nyx1": ("Nyx I", 1_000_000, ("nyxi", "nyx1")),
    "nyx2": ("Nyx II", 300_000, ("nyxii", "nyx2")),
    "nyx3": ("Nyx III", 300_000, ("nyxiii", "nyx3")),
    "ellis3": ("Ellis III", 1_000_000, ("ellis3", "ellisiii")),
}
_BODY_ALIAS: dict = {}
for _k, (_disp, _r, _al) in _BODY_TABLE.items():
    for _a in (_k, _disp) + tuple(_al):
        _BODY_ALIAS[_norm_body(_a)] = _k
_SYSTEMS = {"stanton", "pyro", "nyx", "ellis", "sol", "terra", "magnus", "odin", "castra"}


def body_key(name) -> str | None:
    """Canonical body key for a body / zone / file name, or None.
    'Daymar' -> 'daymar', 'Stanton2_Daymar' -> 'daymar', 'Stanton2b' -> 'daymar',
    'microTech' -> 'microtech', 'Nyx I' -> 'nyx1', 'Pyro III' -> 'bloom'."""
    if not name:
        return None
    s = str(name)
    whole = _norm_body(s)
    if whole in _BODY_ALIAS:
        return _BODY_ALIAS[whole]
    toks = [t for t in re.split(r"[^A-Za-z0-9]+", s) if t]
    # also split CamelCase-ish joins like 'Stanton2bDaymar' is not needed; zones use '_'
    hits = []
    for t in toks:
        k = _BODY_ALIAS.get(_norm_body(t))
        if k:
            hits.append(k)
    if hits:
        # 'Stanton2_Daymar': the moon name beats the parent planet code
        named = [k for t, k in zip([t for t in toks if _BODY_ALIAS.get(_norm_body(t))], hits)
                 if _norm_body(t) in {_norm_body(k), _norm_body(_BODY_TABLE[k][0])}]
        return (named or hits)[-1]
    # 'Stanton 2b' / 'Pyro 5a': join a system word with the following code
    for i in range(len(toks) - 1):
        if toks[i].lower() in _SYSTEMS:
            k = _BODY_ALIAS.get(_norm_body(toks[i] + toks[i + 1]))
            if k:
                return k
    return None


def body_display(key) -> str | None:
    return _BODY_TABLE[key][0] if key in _BODY_TABLE else (str(key) if key else None)


def body_from_radius(radius_m) -> str | None:
    """Guess the body from the /showlocation distance to its centre (only when unambiguous)."""
    r = _num(radius_m)
    if not r or r <= 0:
        return None
    cands = []
    for k, (_d, R, _a) in _BODY_TABLE.items():
        if R * 0.97 <= r <= R * 1.12:       # surface .. ~low orbit / mountains
            cands.append((abs(math.log(r / R)), k))
    if not cands:
        return None
    cands.sort()
    if len(cands) > 1 and cands[1][0] - cands[0][0] < 0.01:
        return None                          # e.g. Hurston vs microTech (both 1000 km)
    return cands[0][1]


# ------------------------------------------------------------------ POI database (StarMap)
# SkylarkerCompass downloads https://starmap.space/api/v4/pois/ (locations, lat + lon) and
# /api/v4/oc (bodies). StarMap's API is free, read-only JSON; it asks clients to cache.
POI_DB_URL = "https://starmap.space/api/v4/pois/"
POI_DB_UA = "ApexDash-NAV/2.0 (personal Star Citizen dashboard)"
POI_DB_SOURCE = "starmap.space"
NEARBY_RADIUS_M = 25_000.0
NEARBY_FALLBACK_N = 5
NEARBY_MAX = 12
MAP_POIS_RADIUS_M = 120_000.0   # StarMap POIs drawn on the tactical NAV map
MAP_POIS_MAX = 40
TRAIL_MAX = 120              # breadcrumb ring buffer
TRAIL_MIN_M = 150.0          # append a breadcrumb after moving this far
AUTOPING_CHOICES = (0, 30, 60)


def _fetch_json(url: str, timeout: float = 30.0):
    import urllib.request
    req = urllib.request.Request(url, headers={"User-Agent": POI_DB_UA, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def _rows(data):
    if isinstance(data, dict):
        for k in ("pois", "results", "data", "locations"):
            if isinstance(data.get(k), list):
                return data[k]
        return [v for v in data.values() if isinstance(v, dict)]
    return data if isinstance(data, list) else []


def normalize_poi_rows(rows) -> list[dict]:
    """StarMap / user rows -> [{id:'db:<n>', name, type, body, body_key, system, lat, lon}].
    Rows without numeric lat/lon (space stations, asteroid bases) are skipped. Never invents coords."""
    out, seen = [], set()
    for i, e in enumerate(rows or []):
        if not isinstance(e, dict):
            continue
        low = {str(k).strip().lower(): v for k, v in e.items()}
        lat = _num(low.get("latitude", low.get("lat")))
        # StarMap: the planet-local frame shared by /showlocation x/y/z (lon = atan2(y, x)) and by
        # PlanetFab maps is Longitude360 (0..360) - 180. StarMap's "Longitude" field is offset by
        # 180 deg from that frame, so only use it (minus 180) when Longitude360 is absent.
        l360 = _num(low.get("longitude360"))
        if l360 is not None:
            lon = l360                      # wrapped to -180..180 below
        elif _num(low.get("longitude")) is not None and ("poiname" in low or "planet" in low):
            lon = _num(low.get("longitude")) + 180.0      # StarMap-style row without Longitude360
        else:
            lon = _num(low.get("lon", low.get("lng", low.get("longitude"))))   # user file: Dash/VerseGuide frame
        if lat is None or lon is None or not -90.0 <= lat <= 90.0:
            continue
        lon = ((lon + 180.0) % 360.0) - 180.0
        planet = low.get("planet", low.get("body", low.get("objectcontainer")))
        bk = body_key(planet)
        name = str(low.get("poiname", low.get("name", "")) or "").strip()
        if not bk or not name:
            continue
        life = str(low.get("lifecycle") or "active").lower()
        if life not in ("active", ""):
            continue
        pid = "db:" + str(low.get("item_id") or low.get("id") or low.get("guid") or i + 1)
        if pid in seen:
            pid = f"{pid}-{i}"
        seen.add(pid)
        typ = str(low.get("type") or "").strip() or None
        out.append({"id": pid, "name": name[:64], "type": typ, "body": body_display(bk), "body_key": bk,
                    "system": low.get("system") or None, "lat": lat, "lon": lon})
    return out


def _read_poi_file(path: Path):
    if path.suffix.lower() == ".csv":
        import csv
        with path.open("r", encoding="utf-8-sig", newline="") as f:
            return list(csv.DictReader(f))
    return _rows(json.loads(path.read_text(encoding="utf-8-sig")))


# ------------------------------------------------------------------ PlanetFab map files
MAP_EXTS = (".png", ".jpg", ".jpeg", ".webp")
MAP_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}
# layer preference: colour maps first, then hill-shaded colour, then anything else usable
_LAYER_RANK = {"": 0, "color": 1, "colour": 1, "colorshaded": 2, "hillshade": 2, "shaded": 2, "hillshaded": 2,
               "biomeclasses": 5, "biome": 6}
_SKIP_LAYERS = ("height", "normal", "specular", "gloss", "ocean", "ice", "rock", "contour", "snow",
                "ecosystem", "climate", "temperature", "humidity", "density", "clouds")
_SYSTEM_TOKENS = {"stanton", "pyro", "nyx", "ellis", "sol", "crusader", "hurston", "arccorp", "microtech"} | {a for al in (v[2] for v in _BODY_TABLE.values()) for a in al
                                                   if a[:1] in "spne" and any(ch.isdigit() for ch in a)}


def _map_file_key(stem: str):
    """PlanetFab / user file stem -> (body_key, rank) or None.
    'cellin', 'Cellin_color', 'cellin_hillshade', 'stanton2a_cellin_8192x4096_color_shaded',
    'stanton_crusader_daymar_color' all resolve to their body."""
    s = stem.lower()
    s = re.sub(r"\d{3,5}x\d{3,5}", " ", s)
    if any(x in s for x in ("eckert4", "equalearth", "_disc", "disc_")):
        return None                          # not equirectangular
    toks = [t for t in re.split(r"[^a-z0-9]+", s) if t]
    if not toks:
        return None
    joined = "".join(toks)
    for bad in _SKIP_LAYERS:
        if bad in joined:
            return None
    # find the body: try the longest run of tokens that names a body, preferring later tokens
    body, used = None, set()
    for n in (3, 2, 1):
        for i in range(len(toks) - n, -1, -1):
            run = "".join(toks[i:i + n])
            k = _BODY_ALIAS.get(run)
            if k and not (n == 1 and toks[i] in ("color", "colour")):
                body, used = k, set(range(i, i + n))
                break
        if body:
            break
    if not body:
        return None
    rest = "".join(t for j, t in enumerate(toks) if j not in used and t not in _SYSTEM_TOKENS)
    if rest and rest not in _LAYER_RANK and not rest.startswith(("color", "colour")):
        return None
    rank = _LAYER_RANK.get(rest, 3)
    ext_rank = 0
    return body, rank * 10 + ext_rank


def scan_maps(maps_dir: Path) -> dict:
    """{body_key: Path} of equirectangular map images in maps_dir (recursive, best layer wins)."""
    best: dict = {}
    try:
        files = sorted(p for p in maps_dir.rglob("*") if p.is_file() and p.suffix.lower() in MAP_EXTS)
    except OSError:
        return {}
    root = maps_dir.resolve()
    for p in files:
        try:
            rp = p.resolve()
            rp.relative_to(root)
        except (OSError, ValueError):
            continue                         # symlink pointing outside maps/
        hit = _map_file_key(p.stem)
        if not hit:
            continue
        body, rank = hit
        rank += MAP_EXTS.index(p.suffix.lower()) * 0.1
        # a file in a subfolder may be named only by its layer; try the folder name too
        if body not in best or rank < best[body][0]:
            best[body] = (rank, rp)
    return {k: v[1] for k, v in best.items()}


class VerseGuide:
    """Standalone NAV engine (name kept for bridge.py compatibility)."""

    def __init__(self, config_path: Path | str, on_change=None, pois_path: Path | str | None = None,
                 clipboard_reader=None, clock=time.time):
        self.path = Path(config_path)
        self.pois_path = Path(pois_path) if pois_path else self.path.with_name("nav_pois.json")
        self.cfg = dict(DEFAULTS)
        self.on_change = on_change
        self.clock = clock
        self._clip_reader = clipboard_reader or read_clipboard_text
        self.load()
        self.values: dict = {}
        self.link = {"connected": True, "hint": "READY · HIT PING LOC", "more": "", "app": "Apex NAV", "state": "ready"}
        self.commands: list[str] = []
        self.live = True
        self.pairing = False
        self._stop = False
        self._task = None
        self._dirty = False
        self._rev = 0
        # fix / estimate
        self.fix = None            # {lat, lon, radius_m, x, y, z, body, t, source}
        self.est = None            # {lat, lon}
        self._est_t = None
        self._last_clip = None
        self.pings = 0
        self.clip_ok = None
        # telemetry
        self.hdg = None
        self.spd = None
        self.alt = None
        self.tele_body = None
        self._fix_body = None
        self.quantum = False
        # POIs
        self.pois: list[dict] = []
        self.active_poi_id = None
        self.load_pois()
        # POI database (nearby scanner) + PlanetFab maps
        self.base_dir = self.path.parent
        self.poi_db: list[dict] = []
        self._poi_by_body: dict = {}
        self.poi_db_info = {"count": 0, "source": None, "loaded": False}
        self._db_lock = threading.Lock()
        self._temp_target: dict | None = None      # unsaved target (nearby db POI or ad-hoc lat/lon)
        self._nearby_cache = (None, [])
        self._maps_cache = (None, {})
        self.load_poi_db()
        # breadcrumb trail + auto-ping (in memory only)
        self.trail: list = []
        self._trail_body = None
        self.autoping_s = 0

    # ------------------------------------------------------------ config (kept for compatibility)
    def load(self):
        try:
            data = json.loads(self.path.read_text(encoding="utf-8-sig"))
            if isinstance(data, dict):
                for k in DEFAULTS:
                    if k in data:
                        self.cfg[k] = data[k]
        except FileNotFoundError:
            pass
        except Exception as e:
            log.warning("verseguide.json unreadable (%s); using defaults", e)

    def save(self):
        pass

    def public_settings(self) -> dict:
        return {"enabled": True, "host": self.cfg.get("host", "127.0.0.1"), "port": self.cfg.get("port", 2950),
                "paired": False, "mode": "standalone"}

    def update_settings(self, body: dict) -> dict:
        return self.public_settings()

    # ------------------------------------------------------------ POIs
    def load_pois(self):
        try:
            data = json.loads(self.pois_path.read_text(encoding="utf-8-sig"))
        except FileNotFoundError:
            return
        except Exception as e:
            log.warning("nav_pois.json unreadable (%s)", e)
            return
        pois = data.get("pois") if isinstance(data, dict) else data
        out = []
        for p in pois or []:
            if not isinstance(p, dict):
                continue
            lat, lon = _num(p.get("lat")), _num(p.get("lon"))
            if lat is None or lon is None:
                continue
            out.append({"id": str(p.get("id") or uuid.uuid4().hex[:10]), "name": str(p.get("name") or "POI")[:48],
                        "body": p.get("body") or None, "lat": lat, "lon": lon,
                        **{k: _num(p.get(k)) for k in ("x", "y", "z") if _num(p.get(k)) is not None},
                        "created_at": p.get("created_at") or self.clock()})
        self.pois = out[:MAX_POIS]
        aid = data.get("active_poi_id") if isinstance(data, dict) else None
        self.active_poi_id = aid if any(p["id"] == aid for p in self.pois) else None

    def save_pois(self):
        try:
            tmp = self.pois_path.with_name(self.pois_path.name + ".tmp")
            tmp.write_text(json.dumps({"pois": self.pois, "active_poi_id": self.active_poi_id}, indent=2),
                           encoding="utf-8")
            os.replace(tmp, self.pois_path)
        except Exception as e:
            log.warning("could not save nav_pois.json: %s", e)

    def current_body(self):
        if self.fix and self.fix.get("body"):
            return self.fix["body"]
        return self.tele_body

    def current_body_key(self):
        """Canonical key of the body we're on: zone/body name first, else the fix radius."""
        for b in ((self.fix or {}).get("body"), self.tele_body):
            k = body_key(b)
            if k:
                return k
        if self.fix:
            return body_from_radius(self.fix.get("radius_m"))
        return None

    # ------------------------------------------------------------ POI database
    def _set_poi_db(self, rows, source):
        by = {}
        for q in rows:
            by.setdefault(q["body_key"], []).append(q)
        with self._db_lock:
            self.poi_db = rows
            self._poi_by_body = by
            self.poi_db_info = {"count": len(rows), "source": source, "loaded": bool(rows),
                                "bodies": len(by)}
        self._nearby_cache = (None, [])
        self._touch()

    def load_poi_db(self):
        """Local only (no network): user files in poi_db/ (*.json / *.csv) first, else poi_cache.json."""
        rows, sources = [], []
        d = self.base_dir / "poi_db"
        if d.is_dir():
            for f in sorted(d.iterdir()):
                if f.is_file() and f.suffix.lower() in (".json", ".csv"):
                    try:
                        got = normalize_poi_rows(_read_poi_file(f))
                    except Exception as e:
                        log.warning("poi_db/%s unreadable (%s)", f.name, e)
                        continue
                    if got:
                        rows += got
                        sources.append(f"poi_db/{f.name}")
        if rows:
            self._set_poi_db(rows, " + ".join(sources))
            return True
        cache = self.base_dir / "poi_cache.json"
        try:
            data = json.loads(cache.read_text(encoding="utf-8"))
            rows = normalize_poi_rows(_rows(data))
            if rows:
                self._set_poi_db(rows, POI_DB_SOURCE)
                return True
        except FileNotFoundError:
            pass
        except Exception as e:
            log.warning("poi_cache.json unreadable (%s)", e)
        self._set_poi_db([], None)
        return False

    def refresh_poi_db(self, fetch=None) -> tuple[bool, str]:
        """Download the StarMap location database and cache it as poi_cache.json (compact)."""
        fetch = fetch or _fetch_json
        try:
            data = fetch(POI_DB_URL)
        except Exception as e:
            self.load_poi_db()
            return False, f"POI database download failed ({type(e).__name__}); keeping local copy"
        raw = _rows(data)
        rows = normalize_poi_rows(raw)
        if not rows:
            return False, "POI database download looked empty; keeping local copy"
        keep = ("item_id", "System", "Planet", "PoiName", "Type", "Latitude", "Longitude", "Longitude360", "Lifecycle")
        compact = [{k: e.get(k) for k in keep} for e in raw if isinstance(e, dict)]
        try:
            cache = self.base_dir / "poi_cache.json"
            tmp = cache.with_name("poi_cache.json.tmp")
            tmp.write_text(json.dumps({"source": POI_DB_URL, "fetched_at": self.clock(), "pois": compact},
                                      ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
            os.replace(tmp, cache)
        except Exception as e:
            log.warning("could not write poi_cache.json: %s", e)
        if not self.load_poi_db():          # user files in poi_db/ still win
            self._set_poi_db(rows, POI_DB_SOURCE)
        n = self.poi_db_info["count"]
        return True, f"POI database: {n} POIs on {self.poi_db_info.get('bodies', 0)} bodies"

    def start_poi_db_autoload(self):
        """Background first download when nothing is cached; never blocks startup, fine offline."""
        if self.poi_db:
            return None
        t = threading.Thread(target=lambda: self.refresh_poi_db(), name="nav-poi-db", daemon=True)
        t.start()
        return t

    def nearby_pois(self, pos=None, radius_m: float = NEARBY_RADIUS_M, limit: int | None = None) -> list[dict]:
        pos = pos or self.position()
        bk = self.current_body_key()
        if not pos or not bk:
            return []
        pool = self._poi_by_body.get(bk) or []
        if not pool:
            return []
        R = self.radius()
        if R == FALLBACK_RADIUS_M and bk in _BODY_TABLE:
            R = float(_BODY_TABLE[bk][1])
        key = (bk, round(pos["lat"], 5), round(pos["lon"], 5), round(R), len(pool), id(pool))
        if self._nearby_cache[0] == key:
            return [{**q, "active": q["id"] == self.active_poi_id} for q in self._nearby_cache[1]]
        ranked = []
        for q in pool:
            d = gc_distance_m(pos["lat"], pos["lon"], q["lat"], q["lon"], R)
            ranked.append((d, q))
        ranked.sort(key=lambda t: t[0])
        within = [t for t in ranked if t[0] <= radius_m][:(limit or NEARBY_MAX)]
        pick = within if (within or limit) else ranked[:NEARBY_FALLBACK_N]
        out = []
        for d, q in pick:
            out.append({"id": q["id"], "name": q["name"], "type": q.get("type"), "body": q["body"],
                        "lat": q["lat"], "lon": q["lon"], "scar": to_scar(q["lat"], q["lon"]),
                        "dist_m": round(d, 1), "distance_text": fmt_dist(d),
                        "bearing_deg": round(gc_bearing_deg(pos["lat"], pos["lon"], q["lat"], q["lon"]), 1)})
        self._nearby_cache = (key, out)
        return [{**q, "active": q["id"] == self.active_poi_id} for q in out]

    # ------------------------------------------------------------ PlanetFab maps
    def maps_dir(self) -> Path:
        return self.base_dir / "maps"

    def maps(self) -> dict:
        d = self.maps_dir()
        try:
            sig = (d.stat().st_mtime_ns, tuple(sorted((str(p.relative_to(d)), p.stat().st_mtime_ns)
                                                     for p in d.rglob("*") if p.is_file())))
        except OSError:
            sig = None
        if sig != self._maps_cache[0] or sig is None:
            self._maps_cache = (sig, scan_maps(d) if sig is not None else {})
        return self._maps_cache[1]

    def map_for(self, body) -> Path | None:
        b = str(body or "")
        if not b or len(b) > 80 or ".." in b or "/" in b or chr(92) in b or chr(0) in b:
            return None
            return None
        k = body_key(b)
        return self.maps().get(k) if k else None

    def _auto_name(self):
        pos = self.position()
        n = len(self.pois) + 1
        if pos:
            return f"POI {n} ({pos['lat']:.2f}, {pos['lon']:.2f})"
        return f"POI {n}"

    def add_poi(self, body: dict) -> tuple[bool, str, dict | None]:
        body = body if isinstance(body, dict) else {}
        name = str(body.get("name") or "").strip()[:48]
        poi_body = str(body.get("body") or "").strip()[:64] or None
        coords = body.get("coords")
        src_id = body.get("id")
        if isinstance(src_id, str) and src_id.startswith("db:") and not (coords is not None and str(coords).strip()):
            q = self.db_poi(src_id)
            if q is None:
                return False, "no such nearby POI", None
            poi = {"id": uuid.uuid4().hex[:10], "name": name or q["name"][:48], "body": q["body"],
                   "lat": q["lat"], "lon": q["lon"], "created_at": self.clock()}
            self.pois.append(poi)
            if len(self.pois) > MAX_POIS:
                self.pois = self.pois[-MAX_POIS:]
            if body.get("target", False) or self.active_poi_id == src_id:
                self.active_poi_id = poi["id"]
                self._temp_target = None
            self.save_pois()
            self._touch()
            return True, f"Saved {poi['name']}", poi
        if coords is not None and str(coords).strip():
            c = parse_coords(str(coords))
            if c is None:
                return False, "Couldn't read those coordinates (use lat, lon, /showlocation x/y/z or a SCAR code like 12T-NF47 / G)", None
            p = {"lat": c["lat"], "lon": c["lon"]}
            if c["kind"] == "xyz":
                p.update({"x": c["x"], "y": c["y"], "z": c["z"]})
                poi_body = poi_body or c.get("body")
        elif body.get("lat") is not None and body.get("lon") is not None:
            lat, lon = _num(body.get("lat")), _num(body.get("lon"))
            if lat is None or lon is None or not -90 <= lat <= 90:
                return False, "bad lat/lon", None
            p = {"lat": lat, "lon": lon}
        else:
            pos = self.position()
            if not pos:
                return False, "No position yet — hit PING LOC first", None
            p = {"lat": pos["lat"], "lon": pos["lon"]}
            if self.fix and self.est == {"lat": self.fix["lat"], "lon": self.fix["lon"]}:
                p.update({k: self.fix[k] for k in ("x", "y", "z") if self.fix.get(k) is not None})
        poi = {"id": uuid.uuid4().hex[:10], "name": name or self._auto_name(),
               "body": poi_body or self.current_body(), **p, "created_at": self.clock()}
        self.pois.append(poi)
        if len(self.pois) > MAX_POIS:
            self.pois = self.pois[-MAX_POIS:]
        if body.get("target", True):
            self.active_poi_id = poi["id"]
        self.save_pois()
        self._touch()
        return True, f"Saved {poi['name']}", poi

    def set_target(self, pid) -> tuple[bool, str]:
        if pid in (None, "", "null"):
            self.active_poi_id = None
            self.save_pois()
            self._touch()
            return True, "Target cleared"
        pid = str(pid)
        if not any(p["id"] == pid for p in self.pois):
            return False, "no such POI"
        self.active_poi_id = pid
        self._temp_target = None
        self.save_pois()
        self._touch()
        return True, "Target set"

    def delete_poi(self, pid) -> tuple[bool, str]:
        pid = str(pid)
        n = len(self.pois)
        self.pois = [p for p in self.pois if p["id"] != pid]
        if len(self.pois) == n:
            return False, "no such POI"
        if self.active_poi_id == pid:
            self.active_poi_id = None
        self.save_pois()
        self._touch()
        return True, "POI deleted"

    def db_poi(self, pid):
        pid = str(pid or "")
        for q in self.poi_db:
            if q["id"] == pid:
                return q
        return None

    def target_request(self, body: dict) -> tuple[bool, str]:
        """POST /api/nav/target: {id} saved POI, {id: 'db:...'} nearby database POI (no save needed),
        {lat, lon, name?, body?} ad-hoc spot, or {id: null} to clear."""
        body = body if isinstance(body, dict) else {}
        pid = body.get("id")
        if isinstance(pid, str) and pid.startswith("db:"):
            q = self.db_poi(pid)
            if q is None:
                return False, "no such nearby POI"
            self._temp_target = {"id": q["id"], "name": q["name"], "body": q["body"], "lat": q["lat"],
                                 "lon": q["lon"], "db": True}
            self.active_poi_id = q["id"]
            self._touch()
            return True, f"Target: {q['name']}"
        if (pid in (None, "", "null")) and body.get("lat") is not None and body.get("lon") is not None:
            lat, lon = _num(body.get("lat")), _num(body.get("lon"))
            if lat is None or lon is None or not -90.0 <= lat <= 90.0 or not -360.0 <= lon <= 360.0:
                return False, "bad lat/lon"
            lon = ((lon + 180.0) % 360.0) - 180.0
            name = str(body.get("name") or "Target").strip()[:48] or "Target"
            self._temp_target = {"id": "tmp:target", "name": name,
                                 "body": str(body.get("body") or "").strip()[:64] or self.current_body(),
                                 "lat": lat, "lon": lon}
            self.active_poi_id = "tmp:target"
            self._touch()
            return True, f"Target: {name}"
        if pid in (None, "", "null"):
            self._temp_target = None
        return self.set_target(pid)

    def active_poi(self):
        if self._temp_target and self._temp_target["id"] == self.active_poi_id:
            return self._temp_target
        for p in self.pois:
            if p["id"] == self.active_poi_id:
                return p
        return None

    # ------------------------------------------------------------ fixes
    def _touch(self):
        self._dirty = True
        self._rev += 1

    def apply_fix(self, c: dict, source: str = "clipboard", t: float | None = None):
        t = self.clock() if t is None else t
        body = c.get("body")
        self.fix = {"lat": c["lat"], "lon": c["lon"], "radius_m": c.get("radius_m"),
                    "x": c.get("x"), "y": c.get("y"), "z": c.get("z"), "body": body, "t": t, "source": source,
                    "kind": c.get("kind", "xyz")}
        self.est = {"lat": c["lat"], "lon": c["lon"]}
        self._est_t = t
        self._fix_body = self.tele_body
        self.pings += 1
        self._trail_add(c["lat"], c["lon"])
        self._touch()

    def ingest_clipboard(self, text) -> bool:
        """Feed clipboard text (read-only copy). Deduplicates by string equality."""
        if text is None or text == self._last_clip:
            return False
        self._last_clip = text
        c = parse_showlocation(text)
        if c is None:
            return False
        self.apply_fix(c, "clipboard")
        return True

    def ingest_pasted(self, text) -> tuple[bool, str]:
        c = parse_showlocation(text) if isinstance(text, str) else None
        if c is None:
            ll = parse_latlon(text) if isinstance(text, str) else None
            if ll is None:
                return False, "No /showlocation coordinates found in that text"
            c = {**ll, "radius_m": (self.fix or {}).get("radius_m"), "body": None}
        self.apply_fix(c, "pasted")
        return True, f"Position set: {c['lat']:.4f}, {c['lon']:.4f}"

    def poll_clipboard(self) -> bool:
        try:
            text = self._clip_reader()
        except Exception as e:
            if self.clip_ok is not False:
                log.debug("clipboard read failed: %s", e)
            self.clip_ok = False
            return False
        self.clip_ok = True
        return self.ingest_clipboard(text)

    # ------------------------------------------------------------ telemetry / dead reckoning
    def update_telemetry(self, state: dict, t: float | None = None):
        if not isinstance(state, dict):
            return
        t = self.clock() if t is None else t
        hdg = _num(state.get(I_HDG))
        spd = _num(state.get(I_SPD))
        alt = _num(state.get(I_ALT))
        body = _body_from_state(state)
        changed = (hdg, spd, alt, body) != (self.hdg, self.spd, self.alt, self.tele_body)
        if body:
            self.tele_body = body
        # integrate the interval just ended with the heading/speed it was flown at
        if spd is not None and abs(spd) > QT_SPEED_MS:
            self._est_t = t          # quantum travel during this interval: hold the estimate
        else:
            self._advance(t)
        self.hdg = None if hdg is None else hdg % 360.0
        self.spd = None if spd is None else abs(spd)
        self.alt = alt
        if changed:
            self._touch()

    def body_changed(self) -> bool:
        return bool(self._fix_body and self.tele_body and _norm_body(self._fix_body) != _norm_body(self.tele_body))

    def radius(self) -> float:
        r = (self.fix or {}).get("radius_m")
        if r and r > 1000:
            return r
        return FALLBACK_RADIUS_M

    def _advance(self, t: float):
        if not self.fix or not self.est:
            self._est_t = t
            return
        last = self._est_t if self._est_t is not None else t
        dt = max(0.0, t - last)
        self._est_t = t
        if dt <= 0 or self.hdg is None or not self.spd or self.spd < 0.5:
            return
        if self.spd > QT_SPEED_MS or self.body_changed():
            return
        lat, lon = move_along(self.est["lat"], self.est["lon"], self.hdg, self.spd * dt, self.radius())
        if (lat, lon) != (self.est["lat"], self.est["lon"]):
            self.est = {"lat": lat, "lon": lon}
            if (self.fix or {}).get("source") != "demo":   # demo fixes jump back every second
                self._trail_add(lat, lon)
            self._touch()

    def position(self, t: float | None = None):
        if not self.fix or not self.est:
            return None
        t = self.clock() if t is None else t
        self._advance(t)
        moved = vgm_dist_moved(self.est, self.fix, self.radius())
        return {"lat": self.est["lat"], "lon": self.est["lon"], "age_s": max(0.0, t - self.fix["t"]),
                "estimated": moved}

    # ------------------------------------------------------------ breadcrumb trail / auto-ping
    def _trail_check_body(self):
        bk = self.current_body_key() or self.current_body()
        if self._trail_body is not None and bk is not None and bk != self._trail_body:
            if self.trail:
                self.trail = []
                self._touch()
        if bk is not None:
            self._trail_body = bk

    def _trail_add(self, lat, lon):
        self._trail_check_body()
        if self.trail:
            la, lo = self.trail[-1]
            if gc_distance_m(la, lo, lat, lon, self.radius()) < TRAIL_MIN_M:
                return
        self.trail.append([round(float(lat), 5), round(float(lon), 5)])
        if len(self.trail) > TRAIL_MAX:
            del self.trail[:len(self.trail) - TRAIL_MAX]
        self._touch()

    def clear_trail(self):
        self.trail = []
        self._touch()
        return True, "Track cleared"

    def seed_trail(self, pts, body=None):
        """Demo helper: replace the trail with the given (lat, lon) points."""
        out = []
        for q in pts or []:
            try:
                out.append([round(float(q[0]), 5), round(float(q[1]), 5)])
            except (TypeError, ValueError, IndexError):
                continue
        self.trail = out[-TRAIL_MAX:]
        if body is not None:
            self._trail_body = body_key(body) or body
        self._touch()

    def set_autoping(self, interval=None) -> tuple[bool, str]:
        """interval_s 0/30/60, or None to cycle OFF -> 30s -> 60s -> OFF."""
        bad = (False, "interval_s must be 0, 30 or 60")
        if interval is None:
            i = AUTOPING_CHOICES.index(self.autoping_s) if self.autoping_s in AUTOPING_CHOICES else 0
            val = AUTOPING_CHOICES[(i + 1) % len(AUTOPING_CHOICES)]
        else:
            if isinstance(interval, bool):
                return bad
            if isinstance(interval, float) and not interval.is_integer():
                return bad
            try:
                val = int(interval)
            except (TypeError, ValueError):
                return bad
            if val not in AUTOPING_CHOICES:
                return bad
        if val != self.autoping_s:
            self.autoping_s = val
            self._touch()
        return True, "Auto-ping off" if val == 0 else f"Auto-ping every {val}s"

    # ------------------------------------------------------------ snapshot
    def snapshot(self) -> dict:
        now = self.clock()
        pos = self.position(now)
        self._trail_check_body()
        body = self.current_body()
        v: dict = {}
        spot = None
        if pos:
            spot = {"lat_deg": pos["lat"], "lon_deg": pos["lon"], "body_name": body,
                    "alt_m": self.alt, "age_s": round(pos["age_s"], 1),
                    "source": "estimate" if pos["estimated"] else "fix",
                    "radius_m": self.radius(), "fix_source": self.fix.get("source"),
                    "scar": to_scar(pos["lat"], pos["lon"])}
            v["spot.lat_deg"] = pos["lat"]
            v["spot.lon_deg"] = pos["lon"]
            if body:
                v["spot.body_name"] = body
            if self.alt is not None:
                v["spot.alt_m"] = self.alt
            v["spot.source"] = spot["source"]
            v["spot.age_s"] = spot["age_s"]
        if self.hdg is not None:
            v["guide.heading_deg"] = self.hdg
        tgt = self.active_poi()
        guide = {"state": "idle"}
        route = {"active": False}
        bearing = None
        if tgt:
            route = {"active": True, "to": {"name": tgt["name"], "lat_deg": tgt["lat"], "lon_deg": tgt["lon"],
                                           "scar": to_scar(tgt["lat"], tgt["lon"])},
                     "body_name": tgt.get("body")}
            v["route.active"] = True
            v["route.to.name"] = tgt["name"]
            v["route.to.lat_deg"] = tgt["lat"]
            v["route.to.lon_deg"] = tgt["lon"]
            if tgt.get("body"):
                v["route.body_name"] = tgt["body"]
            if pos:
                R = self.radius()
                dist = gc_distance_m(pos["lat"], pos["lon"], tgt["lat"], tgt["lon"], R)
                brg = gc_bearing_deg(pos["lat"], pos["lon"], tgt["lat"], tgt["lon"])
                delta = angle_diff(brg, self.hdg) if self.hdg is not None else None
                if dist < ARRIVE_M:
                    cue, col = "ARRIVED", "#3dff9a"
                elif delta is None:
                    cue, col = f"BEARING {brg:03.0f}°", "#ffb62e"
                elif abs(delta) <= ON_COURSE_DEG:
                    cue, col = "ON COURSE", "#3dff9a"
                elif delta < 0:
                    cue, col = "TURN LEFT", "#ffb62e"
                else:
                    cue, col = "TURN RIGHT", "#ffb62e"
                eta = dist / self.spd if self.spd and 0.5 < self.spd <= QT_SPEED_MS else None
                bearing = brg
                guide = {"state": "arrived" if cue == "ARRIVED" else "steer", "instruction": cue, "color": col,
                         "scar": to_scar(tgt["lat"], tgt["lon"]),
                         "bearing_deg": brg, "delta_deg": delta, "distance_m": dist, "distance_text": fmt_dist(dist),
                         "on_course": cue in ("ON COURSE", "ARRIVED"), "arrived": cue == "ARRIVED",
                         "eta_s": eta, "eta_text": fmt_eta(eta), "heading_deg": self.hdg}
                route["heading_deg"] = brg
                route["distance_text"] = fmt_dist(dist)
                v["guide.state"] = guide["state"]
                v["guide.instruction"] = cue
                v["guide.color"] = col
                v["guide.bearing_deg"] = brg
                v["guide.on_course"] = guide["on_course"]
                v["guide.arrived"] = guide["arrived"]
                v["guide.distance_text"] = guide["distance_text"]
                v["route.distance_text"] = guide["distance_text"]
                if eta is not None:
                    v["guide.eta_text"] = guide["eta_text"]
                if delta is not None:
                    v["guide.delta_deg"] = delta
            else:
                guide = {"state": "nofix", "note": "HIT PING LOC TO FIX POSITION",
                         "scar": to_scar(tgt["lat"], tgt["lon"])}
                v["guide.note"] = guide["note"]
        if pos:
            status = f"FIX · {body + ' ' if body else ''}({int(pos['age_s'])}s ago)"
            if pos["estimated"]:
                status += " ~EST"
            if self.body_changed():
                status += " · BODY CHANGED, PING AGAIN"
            state = "fix"
        else:
            status, state = "READY · HIT PING LOC", "ready"
        link = {"connected": True, "hint": status, "more": "", "app": "Apex NAV (clipboard)", "state": state,
                "enabled": True, "paired": False, "pairing": False, "mode": "standalone",
                "clipboard": self.clip_ok}
        pois = []
        for p in self.pois:
            q = dict(p)
            q["active"] = p["id"] == self.active_poi_id
            q["scar"] = to_scar(p["lat"], p["lon"])
            if pos:
                q["distance_m"] = gc_distance_m(pos["lat"], pos["lon"], p["lat"], p["lon"], self.radius())
                q["distance_text"] = fmt_dist(q["distance_m"])
            pois.append(q)
        map_key = self.current_body_key() or body_key(body)
        map_ok = bool(map_key and map_key in self.maps())
        if map_ok and spot is not None:
            spot["map_body"] = map_key
        self.values = v
        return {
            "link": link,
            "settings": self.public_settings(),
            "values": dict(v),
            "spot": spot,
            "guide": guide,
            "route": route,
            "target_bearing_deg": bearing,
            "heading_deg": self.hdg,
            "overlays": {o: {"visible": None, "available": False} for o in OVERLAYS},
            "pois": pois,
            "active_poi_id": self.active_poi_id,
            "body": body,
            "mode": "standalone",
            "rev": self._rev,
            "nearby": self.nearby_pois(pos) if pos else [],
            "map_pois": self.nearby_pois(pos, MAP_POIS_RADIUS_M, MAP_POIS_MAX) if pos else [],
            "nearby_radius_m": NEARBY_RADIUS_M,
            "poi_db": dict(self.poi_db_info),
            "map_available": map_ok,
            "map_body": map_key,
            "trail": [list(q) for q in self.trail],
            "autoping_s": self.autoping_s,
            "mission_poi": self.mission_poi(),
        }

    def mission_poi(self) -> dict | None:
        """NB-49: latest Game.log mission objective marker as a NAV pin, only when its ZonePos is a real
        surface / low-orbit coordinate of the current body (0.5 R .. 1.5 R from the body centre)."""
        fn = getattr(self, "mission_marker_fn", None)
        if not callable(fn):
            return None
        try:
            mm = fn()
        except Exception:
            return None
        if not isinstance(mm, dict):
            return None
        try:
            x, y, z = float(mm["x"]), float(mm["y"]), float(mm["z"])
        except (KeyError, TypeError, ValueError):
            return None
        bk = self.current_body_key()
        if not bk or bk not in _BODY_TABLE:
            return None
        R = float(_BODY_TABLE[bk][1])
        d = math.sqrt(x * x + y * y + z * z)
        if d <= 0 or not (0.5 * R <= d <= 1.5 * R):
            return None
        ll = xyz_to_ll(x, y, z)
        return {"id": "mission_obj", "name": str(mm.get("label") or "").strip() or "MISSION OBJ",
                "body": _BODY_TABLE[bk][0], "lat": ll["lat"], "lon": ll["lon"],
                "scar": to_scar(ll["lat"], ll["lon"]), "ts_unix": mm.get("ts_unix")}

    # ------------------------------------------------------------ lifecycle
    def start(self):
        self._task = asyncio.ensure_future(self.run())
        return self._task

    async def stop(self):
        self._stop = True
        if self._task is not None:
            self._task.cancel()

    def reconnect(self, reset_backoff: bool = True):
        """Old CONNECT button: nothing to connect any more (standalone NAV)."""
        return None

    async def toggle_overlay(self, panel: str) -> tuple[bool, str]:
        return False, "Dash NAV is standalone now; use VerseGuide Desktop's own overlay hotkeys"

    async def run(self):
        """Read-only clipboard watcher. Never opens a socket to VerseGuide Desktop."""
        win = sys.platform == "win32" or self._clip_reader is not read_clipboard_text
        ticks = 0
        while not self._stop:
            try:
                if win:
                    if await asyncio.to_thread(self.poll_clipboard):
                        log.info("NAV: new /showlocation fix from clipboard")
                ticks += 1
                if self.fix and ticks % 3 == 0:
                    before = self._rev
                    self.position()
                    if self._rev == before:
                        self._touch()      # keep the fix age fresh in the UI (~1 Hz)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.debug("NAV loop: %s", e)
            await asyncio.sleep(CLIP_POLL_S)


async def send_showlocation(keys) -> tuple[bool, str]:
    """Type /showlocation into Star Citizen chat with the same safe path the emotes use
    (Enter, text, Enter; only while StarCitizen.exe is focused; dry-run types nothing)."""
    from keysender import send_chat_command
    import dashmodel as dm
    orig = dm.EMOTE_COMMANDS
    try:
        dm.EMOTE_COMMANDS = frozenset(set(orig) | {"showlocation"})
        ok, text = await send_chat_command(keys, "showlocation")
    finally:
        dm.EMOTE_COMMANDS = orig
    return ok, text.replace("emote ", "", 1) if ok else text
