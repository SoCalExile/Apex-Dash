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


# ------------------------------------------------------------------ bare x, y, z triples (NB-98)
# StarMap (https://starmap.space/api/docs.php, "Coordinates") lists every surface location as
# XCoord / YCoord / ZCoord in KILOMETRES relative to the centre of its planet/moon, in the body's own
# rotating frame (lon = atan2(y, x)), e.g. "-842.841, -350.728, 408.189" on Nyx I (radius 1000 km).
# /showlocation x/y/z are METRES. A bare triple is told apart by its distance from the centre:
# near the body's radius in km -> km; near it in metres -> metres; billions of metres -> system frame.
_TRIPLE_NUM = r"[-+−]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?"
_TRIPLE_RX = re.compile(
    r"^\s*[\(\[]?\s*(?:x\s*[:=]?\s*)?(" + _TRIPLE_NUM + r")\s*(?:km|m)?\s*[,;/]?\s+"
    r"(?:y\s*[:=]?\s*)?(" + _TRIPLE_NUM + r")\s*(?:km|m)?\s*[,;/]?\s+"
    r"(?:z\s*[:=]?\s*)?(" + _TRIPLE_NUM + r")\s*(?:km|m)?\s*[\)\]]?\s*$", re.I)
_TRIPLE_RX_COMMA = re.compile(
    r"^\s*[\(\[]?\s*(?:x\s*[:=]?\s*)?(" + _TRIPLE_NUM + r")\s*(?:km|m)?\s*[,;/]\s*"
    r"(?:y\s*[:=]?\s*)?(" + _TRIPLE_NUM + r")\s*(?:km|m)?\s*[,;/]\s*"
    r"(?:z\s*[:=]?\s*)?(" + _TRIPLE_NUM + r")\s*(?:km|m)?\s*[\)\]]?\s*$", re.I)
LOCAL_MIN_RATIO = 0.5        # entered radius / body radius: below this the point is deep inside the body
LOCAL_MAX_RATIO = 2.5          # same as DEEP_SPACE_FACTOR: farther out = left the body


def parse_xyz_triple(text) -> tuple | None:
    """Bare 'x, y, z' (also spaces / semicolons, brackets, 'x: .. y: .. z: ..' without a Coordinates line)
    -> (x, y, z) as typed, or None. Two-number lat/lon text is never a triple."""
    if not isinstance(text, str):
        return None
    t = text.strip()
    if not t or len(t) > 200:
        return None
    m = _TRIPLE_RX_COMMA.match(t) or _TRIPLE_RX.match(t)
    if not m:
        return None
    vals = tuple(_num(g.replace("\u2212", "-")) for g in m.groups())
    return None if any(v is None for v in vals) else vals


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
    a = abs(m)
    if a < 1000:
        return f"{m:,.0f} m"
    if a < 100_000:
        return f"{m / 1000:,.1f} km"
    if a < 1_000_000:
        return f"{m / 1000:,.0f} km"
    if a < 1_000_000_000:
        return f"{m / 1_000_000:,.1f} Mm"
    return f"{m / 1_000_000_000:,.2f} Gm"


def fmt_eta(s) -> str:
    if s is None or not math.isfinite(s) or s < 0:
        return "—"
    s = int(round(s))
    if s >= 3600:
        return f"{s // 3600}h{(s % 3600) // 60:02d}m"
    return f"{s // 60}:{s % 60:02d}"


# ------------------------------------------------------------------ clipboard (read; written only by the /showlocation paste)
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


def write_clipboard_text(text) -> bool:
    """Put text on the Windows clipboard (CF_UNICODETEXT). Used only by the /showlocation paste and to
    restore what was there before it. Returns False if the clipboard couldn't be opened."""
    if sys.platform != "win32":
        return False
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    user32.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
                                       ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.HWND,
                                       wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID]
    user32.CreateWindowExW.restype = wintypes.HWND
    user32.DestroyWindow.argtypes = [wintypes.HWND]
    user32.DestroyWindow.restype = wintypes.BOOL
    user32.OpenClipboard.argtypes = [wintypes.HWND]
    user32.OpenClipboard.restype = wintypes.BOOL
    user32.EmptyClipboard.argtypes = []
    user32.EmptyClipboard.restype = wintypes.BOOL
    user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
    user32.SetClipboardData.restype = wintypes.HANDLE
    user32.CloseClipboard.argtypes = []
    user32.CloseClipboard.restype = wintypes.BOOL
    kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
    kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalUnlock.restype = wintypes.BOOL
    kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalFree.restype = wintypes.HGLOBAL
    data = (str(text) + "\0").encode("utf-16-le")
    hwnd = user32.CreateWindowExW(0, "STATIC", None, 0, 0, 0, 0, 0, None, None, None, None)   # hidden owner
    try:
        opened = False
        for _ in range(10):
            if user32.OpenClipboard(hwnd):
                opened = True
                break
            time.sleep(0.02)
        if not opened:
            return False
        try:
            if not user32.EmptyClipboard():
                return False
            h = kernel32.GlobalAlloc(0x0002, len(data))          # GMEM_MOVEABLE
            if not h:
                return False
            p = kernel32.GlobalLock(h)
            if not p:
                kernel32.GlobalFree(h)
                return False
            ctypes.memmove(p, data, len(data))
            kernel32.GlobalUnlock(h)
            if not user32.SetClipboardData(13, h):                # CF_UNICODETEXT; the system owns h now
                kernel32.GlobalFree(h)
                return False
            return True
        finally:
            user32.CloseClipboard()
    finally:
        if hwnd:
            user32.DestroyWindow(hwnd)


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



# ------------------------------------------------------------------ 3D / deep-space pins (NB-64)
# /showlocation x/y/z are metres in the zone's own frame: centred on the planet/moon while you are
# in its zone, centred on the star (system frame) out in open space. Straight-line 3D distances are
# only meaningful between two points captured in the SAME frame, so every fix / pin remembers its
# frame ("body:<key>" or "sys:<system>").
DEEP_SPACE_FACTOR = 2.5          # farther than 2.5x the body radius from its centre = left the body
DEEP_SPACE_MIN_M = 5_000_000.0   # no known body: farther than 5,000 km from the origin = deep space
SPACE_ROUTE_M = 2_500_000.0      # straight-line legs longer than 2,500 km use 3D guidance
QT_CUE_M = 10_000_000.0          # farther than 10 Mm from a pin on a body = suggest a QT jump
TREND_MIN_M = 50.0               # distance change between pings below this = holding
_SPACE_WORDS = {"space", "deepspace", "openspace"}
_BODY_SYSTEM = {}
for _k in _BODY_TABLE:
    if _k.startswith("nyx") or _k == "delamar":
        _BODY_SYSTEM[_k] = "nyx"
    elif _k.startswith("ellis"):
        _BODY_SYSTEM[_k] = "ellis"
    elif _k in {"pyro1", "monox", "bloom", "pyro4", "pyro5", "ignis", "vatra", "adir", "fairo",
                "fuego", "vuur", "terminus"}:
        _BODY_SYSTEM[_k] = "pyro"
    else:
        _BODY_SYSTEM[_k] = "stanton"


def system_of(name) -> str | None:
    """Star system of a zone / body name: 'Nyx' -> 'nyx', 'Stanton2_Daymar' -> 'stanton', 'Nyx I' -> 'nyx'."""
    if not name:
        return None
    n = _norm_body(name)
    if n in _SYSTEMS:
        return n
    if n.endswith("system") and n[:-6] in _SYSTEMS:
        return n[:-6]
    for t in [t.lower() for t in re.split(r"[^A-Za-z0-9]+", str(name)) if t]:
        if t in _SYSTEMS:
            return t
        m = re.match(r"([a-z]+)\d", t)
        if m and m.group(1) in _SYSTEMS:
            return m.group(1)
    bk = body_key(name)
    return _BODY_SYSTEM.get(bk) if bk else None


def is_system_zone(name) -> bool:
    """True for a zone that is the system root / open space ('Nyx', 'Stanton', 'Space'), not a planet/moon."""
    if not name:
        return False
    n = _norm_body(name)
    if n in _SYSTEMS or n in _SPACE_WORDS:
        return True
    return n.endswith("system") and n[:-6] in _SYSTEMS


def xyz_of(d) -> tuple | None:
    if not isinstance(d, dict):
        return None
    vals = tuple(_num(d.get(k)) for k in ("x", "y", "z"))
    return None if any(v is None for v in vals) else vals


def is_deep_space(zone, radius_m) -> bool:
    """Deep space = system-root / open-space zone, or a 3D radius far beyond the zone body's orbital range."""
    r = _num(radius_m)
    if is_system_zone(zone):
        return True
    bk = body_key(zone)
    if bk and bk in _BODY_TABLE:
        return bool(r is not None and r > DEEP_SPACE_FACTOR * float(_BODY_TABLE[bk][1]))
    if r is None:
        return False
    if body_from_radius(r):
        return False                      # no zone, but the radius matches a planet/moon surface
    return r > DEEP_SPACE_MIN_M


def coord_frame(zone, radius_m, deep=None) -> str | None:
    """Coordinate frame of a /showlocation point: 'body:<key>' (planet/moon centred) or 'sys:<system>'/'sys:?'."""
    deep = is_deep_space(zone, radius_m) if deep is None else bool(deep)
    if is_system_zone(zone):
        return "sys:" + (system_of(zone) or "?")
    bk = body_key(zone)
    if bk:
        return "body:" + bk
    if not zone:
        guess = body_from_radius(radius_m)
        if guess and not deep:
            return "body:" + guess
    if deep:
        return "sys:" + (system_of(zone) or "?")
    if zone:
        return "zone:" + _norm_body(zone)
    return None


def frames_match(a, b) -> bool:
    """Same frame, or two system frames where at least one system is unknown."""
    if not a or not b:
        return False
    if a == b:
        return True
    return a.startswith("sys:") and b.startswith("sys:") and "sys:?" in (a, b)


def dist_3d(a, b) -> float:
    return math.sqrt((b[0] - a[0]) ** 2 + (b[1] - a[1]) ** 2 + (b[2] - a[2]) ** 2)


def fmt_signed_dist(m) -> str:
    if m is None:
        return "—"
    return ("+" if m > 0 else "-" if m < 0 else "") + fmt_dist(abs(m))


def annotate_point(d: dict, zone=None) -> dict:
    """Add zone / deep_space / frame to a fix or POI that has x, y, z (in place)."""
    xyz = xyz_of(d)
    if xyz is None:
        d.pop("deep_space", None)
        d.pop("frame", None)
        return d
    z = zone if zone is not None else (d.get("zone") or d.get("body"))
    r = math.sqrt(xyz[0] ** 2 + xyz[1] ** 2 + xyz[2] ** 2)
    if z:
        d["zone"] = str(z)[:64]
    d["deep_space"] = is_deep_space(z, r)
    fr = coord_frame(z, r, d["deep_space"])
    if fr:
        d["frame"] = fr
    else:
        d.pop("frame", None)
    return d


# ------------------------------------------------------------------ system-frame /showlocation (SC 5.0)
# Since 5.0, /showlocation on some bodies (seen on Nyx I) copies STAR-SYSTEM coordinates with no Zone
# line, e.g. "Coordinates: x:6468548153.80 y:-3793813014.84 z:-14327.48". Treating those as planet
# centred gave lat ~0 / lon ~-30 and snapped the dead-reckoned marker back on every fix. A system-frame
# point within SYS_FIX_RANGE body radii of a known body is converted into that body's own rotating
# frame (the StarMap body-fixed x/y/z the POI database and PlanetFab maps use: lon = atan2(y, x)) with
# the community formula (Valalol/Star-Citizen-Navigation backend.py, Murphy's ArkNav):
#   rotation state = (0.1 / RotationSpeed_h * (now - 2020-01-01 UTC) + RotationAdjustment) mod 360 deg
#   local = Rz(-state) * (p - body centre)
# Body centres / rotation: https://starmap.space/api/v4/oc/ (XCoord/YCoord/ZCoord m, RotationSpeedX
# h per turn, RotationAdjustmentX deg); radii come from _BODY_TABLE. Bodies whose data is suspect
# (non-identity orientation such as Delamar, misplaced Pyro IV) are left out.
ROT_REF_EPOCH = 1577836800.0     # 2020-01-01T00:00:00Z
SYS_FIX_RANGE = DEEP_SPACE_FACTOR
_BODY_ORBIT = {
    # key: (system, centre x, y, z [m, system frame], rotation period [h], rotation adjustment [deg])
    "aberdeen": ("stanton", 12905757636, 40955550, 0, 2.5999999, 288.98119758),  # Updated Alpha 4.1
    "adir": ("pyro", -3815641311.4, -42729093564, 0, 2.3699999, 281.86974173),  # Updated Alpha 4.1
    "arccorp": ("stanton", 18587664740, -22151916920, 0, 3.1099999, 178.71797477),  # Updated Alpha 4.1
    "arial": ("stanton", 12892673308, -31476128, 0, 5.51000023, 23.73834708),  # Updated Alpha 4.1
    "bloom": ("pyro", -16103894579.6, 7587938798.8, 0, 5.0300002, 199.58337361),  # Updated Alpha 4.0.2
    "calliope": ("stanton", 22398369308, 37168840679, 0, 4.59000015, 204.33501764),  # Updated Alpha 4.1
    "cellin": ("stanton", -18987611119, -2709009661, 0, 4.44999981, 30.53055167),  # Updated Alpha 4.1
    "clio": ("stanton", 22476728221, 37091020074, 0, 3.25, 15.42009895),  # Updated Alpha 4.1
    "crusader": ("stanton", -18962176000, -2664960000, 0, 5.0999999, 242.31134234),  # Updated Alpha 3.24.2
    "daymar": ("stanton", -18930539540, -2610158765, 0, 2.48000002, 117.48224842),  # Updated Alpha 4.1
    "euterpe": ("stanton", 22488109736, 37081123565, 0, 4.28000021, 162.55387469),  # Updated Alpha 4.1
    "fairo": ("pyro", -3946435046.9, -42879838720.2, 0, 5.0799999, 354.57655996),  # Updated Alpha 4.1
    "fuego": ("pyro", -3780112370.1, -42827196064.9, 0, 0, 255.33180248),  # Updated Alpha 4.1
    "hurston": ("stanton", 12850457093, 0, 0, 2.48000002, 117.48148217),  # Updated Alpha 4.1
    "ignis": ("pyro", -3965335404.7, -42774798744.9, 0, 3.4400001, 340.61587147),  # Updated Alpha 4.1
    "ita": ("stanton", 12830194716, 114913608, 0, 4.8499999, 233.81845321),  # Updated Alpha 4.1
    "lyria": ("stanton", 18703607170, -22121650134, 0, 6.42999983, 175.38340832),  # Updated Alpha 4.1
    "magda": ("stanton", 12792686359, -74464581, 0, 1.94000006, 207.21681739),  # Updated Alpha 4.1
    "microtech": ("stanton", 22462085252, 37185744964, 0, 4.11999999, 221.62092679),  # Updated Alpha 4.7
    "monox": ("pyro", 6057267168.1, -8724931116.6, 0, 3.1099999, 178.71904159),  # Updated Alpha 4.0.2
    "nyx1": ("nyx", 6469339219.763, -3794425469.167, 0, 2.48, 117.37874734),  # Updated Alpha 5.0
    "nyx2": ("nyx", -3591210930.5393, 9866771446.5951, 0, 0, 0),  # Updated Alpha 4.19.0
    "nyx3": ("nyx", -29109694335.707, -24425930756.452, 0, 0, 0),  # Updated Alpha 4.4.0
    "pyro1": ("pyro", -7920920853, -2386976476.4, 0, 2.4200001, 346.83225418),  # Updated Alpha 4.0.2
    "pyro5": ("pyro", -3912426734.5, -42758732597.6, 0, 5.0999999, 260.16523749),  # Updated Alpha 4.0.2
    "terminus": ("pyro", -48118273944.4, 48503131770.8, 0, 2.8699999, 126.30462392),  # Updated Alpha 4.0.2
    "vatra": ("pyro", -3889837194.4, -42688068412.1, 0, 3.4200001, 320.65210406),  # Updated Alpha 4.1
    "vuur": ("pyro", -4049992263.4, -42648947302.3, 0, 5.1599998, 112.76680388),  # Updated Alpha 4.1
    "wala": ("stanton", 18379649310, -22000466768, 0, 6.32000017, 24.84138903),  # Updated Alpha 4.1
    "yela": ("stanton", -19022916799, -2613996152, 0, 1.8200005, 2.20521092),  # Updated Alpha 4.10.3
}


# Per-body correction (deg) added to the rotation state. Nyx I: starmap.space's RotationAdjustment
# (117.37874734) put a landed fix at Shubin Operations SIO-397 (2026-12-28 18:45 ET, settled estimate
# lat 20.1460 lon 158.8053) 6.636 deg west of the POI (StarMap Longitude360 165.4414, the frame Dash
# POIs use). Lowering the rotation state by 6.636 deg moves the longitude east onto the outpost.
_ROT_CALIBRATION_DEG = {
    "nyx1": -6.63602492,
}


def body_rotation_deg(key, t: float) -> float:
    """Rotation state (deg) of a body at unix time t, including any per-body calibration."""
    _s, _x, _y, _z, hours, adj = _BODY_ORBIT[key]
    rate = (0.1 / hours) if hours else 0.0          # 360 / (hours * 3600) deg/s
    return (rate * (t - ROT_REF_EPOCH) + adj + _ROT_CALIBRATION_DEG.get(key, 0.0)) % 360.0


def system_to_body(x, y, z, t: float | None = None, system=None, prefer=None) -> dict | None:
    """System-frame x/y/z (m) -> body-fixed fix {body_key, body, zone, x, y, z, lat, lon, radius_m,
    alt_m, rot_deg} for the known body it lies on/near, or None (unknown body / open space / ambiguous)."""
    vals = tuple(_num(v) for v in (x, y, z))
    if any(v is None for v in vals):
        return None
    px, py, pz = vals
    cands = []
    for k, (sysn, cx, cy, cz, _h, _a) in _BODY_ORBIT.items():
        if system and sysn != system:
            continue
        R = float(_BODY_TABLE[k][1])
        d = math.sqrt((px - cx) ** 2 + (py - cy) ** 2 + (pz - cz) ** 2)
        if d <= SYS_FIX_RANGE * R:
            cands.append((d / R, k))
    if not cands:
        return None
    cands.sort()
    keys = [k for _r, k in cands]
    if prefer in keys:
        key = prefer
    else:
        if len({_BODY_ORBIT[k][0] for k in keys}) > 1:
            return None                      # same numbers fit bodies in two systems: don't guess
        key = keys[0]
    t = time.time() if t is None else float(t)
    _s, cx, cy, cz, _h, _a = _BODY_ORBIT[key]
    rot = body_rotation_deg(key, t)
    th = math.radians(-rot)
    dx, dy, dz = px - cx, py - cy, pz - cz
    lx = dx * math.cos(th) - dy * math.sin(th)
    ly = dx * math.sin(th) + dy * math.cos(th)
    ll = xyz_to_ll(lx, ly, dz)
    disp = body_display(key)
    return {"x": lx, "y": ly, "z": dz, **ll, "alt_m": ll["radius_m"] - float(_BODY_TABLE[key][1]),
            "body": disp, "zone": disp, "body_key": key, "rot_deg": rot, "kind": "xyz",
            "sys_xyz": [px, py, pz], "converted_from": "sys:" + _BODY_ORBIT[key][0]}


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


# ------------------------------------------------------------------ Guide Me cues + nearest QT (NB-61)
BEHIND_DEG = 150.0            # |turn| at or beyond this = the target is behind you
QT_TYPES = {
    "outpost", "security outpost", "colonial outpost", "derelict outpost", "abandoned outpost",
    "mining base", "landing zone", "spaceport", "distribution center", "orbital station",
    "underground facility", "onyx facility", "forward operating base", "comm array",
    "planetary alignment facility", "prison", "colonial bunker", "asteroidbase", "orbital laser platform",
}


def is_qt_marker(poi: dict) -> bool:
    """True for StarMap POIs a pilot can quantum-travel to (QT-jumpable markers + orbital markers)."""
    t = str((poi or {}).get("type") or "").strip().lower()
    name = str((poi or {}).get("name") or "").upper()
    if t in QT_TYPES:
        return True
    return name.startswith("OM-") or name.startswith("OM ") or "ORBITAL MARKER" in name


def steer_cue(instruction, delta_deg) -> dict:
    """Inline Guide Me steering cue from the base instruction + signed turn (negative = left).

    -> {"cue": "left"|"right"|"on_course"|"behind"|"arrived"|"bearing", "turn_deg": int|None,
        "cue_text": "TURN LEFT 36°" | "TURN RIGHT 12°" | "ON COURSE" | "BEHIND YOU" | "ARRIVED" | ...}
    English text; the UI translates the words and keeps the degrees."""
    ins = str(instruction or "").strip().upper()
    d = _num(delta_deg)
    turn = None if d is None else int(round(abs(d)))
    if ins == "ARRIVED":
        return {"cue": "arrived", "turn_deg": 0, "cue_text": "ARRIVED"}
    if ins == "ON COURSE":
        return {"cue": "on_course", "turn_deg": turn, "cue_text": "ON COURSE"}
    if ins in ("TURN LEFT", "TURN RIGHT"):
        if d is not None and abs(d) >= BEHIND_DEG:
            return {"cue": "behind", "turn_deg": turn, "cue_text": "BEHIND YOU"}
        txt = ins if turn is None else f"{ins} {turn}°"
        return {"cue": "left" if ins == "TURN LEFT" else "right", "turn_deg": turn, "cue_text": txt}
    return {"cue": "bearing", "turn_deg": None, "cue_text": ins}


def nearest_qt_marker(target: dict, pois, radius_m: float, same_spot_m: float = 150.0) -> dict | None:
    """QT-jumpable marker closest to target ({lat, lon, name?}) on the same body, excluding the target itself.

    -> {"id", "name", "type", "lat", "lon", "distance_m", "distance_text", "bearing_deg"} or None.
    bearing_deg = heading to fly FROM the marker TO the target after dropping out of quantum."""
    if not isinstance(target, dict) or not pois:
        return None
    tlat, tlon = _num(target.get("lat")), _num(target.get("lon"))
    if tlat is None or tlon is None:
        return None
    tname = str(target.get("name") or "").strip().upper()
    best = None
    for q in pois:
        if not isinstance(q, dict) or not is_qt_marker(q):
            continue
        plat, plon = _num(q.get("lat")), _num(q.get("lon"))
        if plat is None or plon is None:
            continue
        d = gc_distance_m(tlat, tlon, plat, plon, radius_m)
        if d <= same_spot_m:
            continue
        if tname and str(q.get("name") or "").strip().upper() == tname and d <= 2000.0:
            continue
        if best is None or d < best[0]:
            best = (d, q, plat, plon)
    if best is None:
        return None
    d, q, plat, plon = best
    return {"id": q.get("id"), "name": str(q.get("name") or "?"), "type": q.get("type"),
            "lat": plat, "lon": plon, "distance_m": round(d, 1), "distance_text": fmt_dist(d),
            "bearing_deg": round(gc_bearing_deg(plat, plon, tlat, tlon), 1)}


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
        self.wall_clock = time.time      # rotation of system-frame fixes needs real UTC
        self.held_fixes = 0              # system-frame fixes we could not place (dead reckoning kept)
        self._held_log_t = 0.0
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
        self.ping_note = ""          # e.g. "CHAT DIDN'T OPEN · AUTO POS PAUSED" (shown in the NAV status line)
        # 3D guidance trend (closing / opening between consecutive pings)
        self._d3 = {"key": None, "fix": None, "cur": None, "prev": None, "cur_t": None, "prev_t": None}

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
            if p.get("zone"):
                out[-1]["zone"] = str(p["zone"])[:64]
            annotate_point(out[-1], out[-1].get("zone") or out[-1].get("body"))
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

    def fix_deep_space(self) -> bool:
        return bool(self.fix and self.fix.get("deep_space"))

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
        if pos and self.fix_deep_space():
            return f"SPACE PIN {n}"
        if pos:
            return f"POI {n} ({pos['lat']:.2f}, {pos['lon']:.2f})"
        return f"POI {n}"

    def place_xyz_triple(self, xyz, body_hint=None) -> tuple[dict | None, str | None]:
        """Bare x, y, z -> POI fields {lat, lon, x, y, z (metres, body frame), body, zone, alt_m, units}.
        Returns (fields, None) or (None, error text)."""
        x, y, z = xyz
        r = math.sqrt(x * x + y * y + z * z)
        typed = f"{x:g}, {y:g}, {z:g}"
        if r <= 0:
            return None, "Those x, y, z are all zero (the centre of the planet) - nothing saved"
        bk = body_key(body_hint) if body_hint else None
        bk = bk or self.current_body_key()
        # star-system coordinates (metres, billions): convert onto the body they sit on
        if r > DEEP_SPACE_MIN_M * 4:
            conv = system_to_body(x, y, z, t=self.wall_clock(), prefer=bk)
            if conv:
                k = conv["body_key"]
                return {"lat": conv["lat"], "lon": conv["lon"], "x": conv["x"], "y": conv["y"], "z": conv["z"],
                        "body": body_display(k), "zone": body_display(k), "alt_m": conv["alt_m"],
                        "units": "system m"}, None
            return None, (f"{typed} look like star-system coordinates, but not near a planet or moon Dash knows - "
                          "nothing saved")
        if not bk or bk not in _BODY_TABLE:
            # no known body: guess only when the distance from the centre fits exactly one body
            fits = []
            for k, (_d, R, _a) in _BODY_TABLE.items():
                for mult in (1000.0, 1.0):
                    if LOCAL_MIN_RATIO <= r * mult / R <= 1.12:
                        fits.append(k)
            fits = sorted(set(fits))
            if len(fits) == 1:
                bk = fits[0]
            else:
                where = f" (fits {', '.join(body_display(k) for k in fits)})" if fits else ""
                return None, (f"Can't tell which planet or moon {typed} is on{where} - PING LOC on that body first, "
                              "then add the pin again. Nothing saved")
        R = float(_BODY_TABLE[bk][1])
        disp = body_display(bk)
        if LOCAL_MIN_RATIO <= r * 1000.0 / R <= LOCAL_MAX_RATIO:
            mult, units = 1000.0, "km"
        elif LOCAL_MIN_RATIO <= r / R <= LOCAL_MAX_RATIO:
            mult, units = 1.0, "m"
        else:
            return None, (f"{typed} is {r:,.1f} from the centre, which doesn't fit {disp} "
                          f"(radius {R / 1000:,.0f} km) - nothing saved. Use x, y, z in km (StarMap) or "
                          f"/showlocation x/y/z, or lat, lon")
        xm, ym, zm = x * mult, y * mult, z * mult
        ll = xyz_to_ll(xm, ym, zm)
        return {"lat": ll["lat"], "lon": ll["lon"], "x": xm, "y": ym, "z": zm, "body": disp, "zone": disp,
                "alt_m": ll["radius_m"] - R, "units": units}, None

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
        placed_note = None
        tri = parse_xyz_triple(str(coords)) if coords is not None and str(coords).strip() else None
        if tri is not None:
            f, err = self.place_xyz_triple(tri, poi_body)
            if f is None:
                return False, err, None
            p = {"lat": f["lat"], "lon": f["lon"], "x": f["x"], "y": f["y"], "z": f["z"], "zone": f["zone"]}
            poi_body = f["body"]
            placed_note = (f"{f['body']} lat {f['lat']:.4f}, lon {f['lon']:.4f}, alt {f['alt_m']:,.0f} m"
                           f" (x, y, z in {f['units']})")
        elif coords is not None and str(coords).strip():
            c = parse_coords(str(coords))
            if c is None:
                return False, ("Couldn't read those coordinates - nothing saved. Use lat, lon (e.g. -10.3, 93.0), "
                               "x, y, z (e.g. -842.841, -350.728, 408.189), /showlocation x/y/z or a SCAR code "
                               "like 12T-NF47 / G"), None
            p = {"lat": c["lat"], "lon": c["lon"]}
            if c["kind"] == "xyz":
                p.update({"x": c["x"], "y": c["y"], "z": c["z"]})
                poi_body = poi_body or c.get("body")
                if c.get("body"):
                    p["zone"] = c["body"]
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
            if self.fix and (self.est == {"lat": self.fix["lat"], "lon": self.fix["lon"]} or self.fix_deep_space()):
                p.update({k: self.fix[k] for k in ("x", "y", "z") if self.fix.get(k) is not None})
                if self.fix.get("zone") or self.fix.get("body"):
                    p["zone"] = self.fix.get("zone") or self.fix.get("body")
                if self.fix_deep_space() and xyz_of(self.fix) and not poi_body:
                    poi_body = self.fix.get("body") or self.fix.get("zone")
        poi = {"id": uuid.uuid4().hex[:10], "name": name or self._auto_name(),
               "body": poi_body or self.current_body(), **p, "created_at": self.clock()}
        annotate_point(poi, poi.get("zone") or (poi.get("body") if xyz_of(poi) else None))
        self.pois.append(poi)
        if len(self.pois) > MAX_POIS:
            self.pois = self.pois[-MAX_POIS:]
        if body.get("target", True):
            self.active_poi_id = poi["id"]
        self.save_pois()
        self._touch()
        return True, f"Saved {poi['name']}" + (f" on {placed_note}" if placed_note else ""), poi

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
        for k in ("sys_xyz", "converted_from", "rot_deg"):     # system-frame fix converted to the body
            if c.get(k) is not None:
                self.fix[k] = c[k]
        if xyz_of(self.fix):
            self.fix["zone"] = c.get("zone") or body
            annotate_point(self.fix, self.fix["zone"])
        else:
            self.fix["deep_space"] = False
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
        c, how = self.resolve_frame(c)
        if how == "hold":
            return False
        self.apply_fix(c, "clipboard")
        return True

    def resolve_frame(self, c: dict) -> tuple[dict, str]:
        """Place a /showlocation x/y/z fix. Returns (fix, how):
        'as-is'     body-centred (zone line or radius matches a body) - unchanged behaviour
        'converted' star-system coords on/near a known body -> that body's surface lat/lon/alt
        'space'     genuine deep space (system frame, not near a body we know) - unchanged behaviour
        'hold'      system coords while telemetry says we're at a body we have no data for:
                    dropped so the marker keeps dead reckoning instead of snapping to a bogus spot."""
        if not isinstance(c, dict) or xyz_of(c) is None:
            return c, "as-is"
        zone = c.get("zone") or c.get("body")
        if zone and not is_system_zone(zone):
            return c, "as-is"
        r = _num(c.get("radius_m"))
        if not is_deep_space(zone, r):
            return c, "as-is"
        tele_key = body_key(self.tele_body)
        system = system_of(zone) if zone else None
        system = system or (system_of(self.tele_body) if self.tele_body else None)
        try:
            conv = system_to_body(c["x"], c["y"], c["z"], t=self.wall_clock(), system=system, prefer=tele_key)
        except Exception as e:                       # never let a bad conversion kill the NAV loop
            log.warning("NAV: system-frame conversion failed: %s", e)
            conv = None
        if conv:
            log.info("NAV: system-frame fix -> %s lat %.4f lon %.4f alt %.0f m",
                     conv["body"], conv["lat"], conv["lon"], conv["alt_m"])
            return {**c, **conv}, "converted"
        if (tele_key and tele_key in _BODY_TABLE and tele_key not in _BODY_ORBIT and self.est
                and not self.fix_deep_space()):
            self.held_fixes += 1
            now = self.clock()
            if now - self._held_log_t > 300:
                self._held_log_t = now
                log.warning("NAV: system-frame fix near %s but no body data to convert it; "
                            "keeping dead reckoning", self.tele_body)
            return c, "hold"
        return c, "space"

    def ingest_pasted(self, text) -> tuple[bool, str]:
        c = parse_showlocation(text) if isinstance(text, str) else None
        if c is None:
            ll = parse_latlon(text) if isinstance(text, str) else None
            if ll is None:
                return False, "No /showlocation coordinates found in that text"
            c = {**ll, "radius_m": (self.fix or {}).get("radius_m"), "body": None}
        else:
            c, how = self.resolve_frame(c)
            if how == "hold":
                return False, "System coordinates for a body Dash has no data for; position not changed"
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
        bk = self.current_body_key()
        known = _BODY_TABLE[bk][1] if bk in _BODY_TABLE else None
        r = (self.fix or {}).get("radius_m")
        if known:
            if r and known * 0.85 <= r <= known * 1.35:
                return float(r)
            return float(known)
        if r and 1000 < r <= 20_000_000:
            return float(r)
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
        """Cycle or set optional AUTO POS interval (0=OFF, 30s, 60s). Defaults to OFF."""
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
        if val > 0:
            self.ping_note = ""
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
            fxyz = xyz_of(self.fix)
            spot["deep_space"] = self.fix_deep_space()
            if fxyz:
                spot["xyz"] = [round(q, 2) for q in fxyz]
                spot["xyz_text"] = "   ".join(f"{a} {fmt_dist(q)}" for a, q in zip("XYZ", fxyz))
                if self.fix.get("zone"):
                    spot["zone"] = self.fix["zone"]
                if self.fix.get("frame"):
                    spot["frame"] = self.fix["frame"]
            if spot["deep_space"]:
                spot["scar"] = None
            v["spot.deep_space"] = spot["deep_space"]
            if fxyz:
                v["spot.xyz"] = spot["xyz"]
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
            txyz = xyz_of(tgt)
            route["to"]["deep_space"] = bool(tgt.get("deep_space"))
            if tgt.get("deep_space"):
                route["to"]["scar"] = None
            if txyz:
                route["to"]["xyz"] = [round(q, 2) for q in txyz]
            v["route.to.deep_space"] = route["to"]["deep_space"]
            if txyz:
                v["route.to.xyz"] = route["to"]["xyz"]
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
                sc = steer_cue(cue, delta)
                guide.update(sc)
                v["guide.cue_text"] = sc["cue_text"]
                v["guide.cue"] = sc["cue"]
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
        g3 = self._guide_3d(tgt, pos) if tgt else None
        if g3 is not None:
            guide, route, bearing = g3
            for k in [k for k in v if k.startswith("guide.") and k != "guide.heading_deg"] + \
                    ["route.distance_text"]:
                v.pop(k, None)
            v["guide.state"] = guide["state"]
            if guide.get("instruction"):
                v["guide.instruction"] = guide["instruction"]
            if guide.get("color"):
                v["guide.color"] = guide["color"]
            if guide.get("cue"):
                v["guide.cue"] = guide["cue"]
                v["guide.cue_text"] = guide["cue_text"]
            v["guide.arrived"] = bool(guide.get("arrived"))
            v["guide.on_course"] = bool(guide.get("on_course"))
            v["guide.mode"] = "3d"
            v["guide.trend"] = guide.get("trend")
            if guide.get("delta_dist_text"):
                v["guide.delta_dist_text"] = guide["delta_dist_text"]
            if guide.get("distance_text"):
                v["guide.distance_text"] = guide["distance_text"]
                v["route.distance_text"] = guide["distance_text"]
            if guide.get("bearing_deg") is not None:
                v["guide.bearing_deg"] = guide["bearing_deg"]
            if guide.get("eta_s") is not None:
                v["guide.eta_text"] = guide["eta_text"]
            if guide.get("note"):
                v["guide.note"] = guide["note"]
            if bearing is not None:
                route["heading_deg"] = bearing
            if guide.get("distance_text"):
                route["distance_text"] = guide["distance_text"]
        elif guide.get("state") in ("steer", "arrived"):
            guide["mode"] = "surface"
            guide.setdefault("trend", None)
            v["guide.mode"] = "surface"
        if pos:
            status = f"FIX · {body + ' ' if body else ''}({int(pos['age_s'])}s ago)"
            if pos["estimated"]:
                status += " ~EST"
            if self.body_changed():
                status += " · BODY CHANGED, PING AGAIN"
            state = "fix"
        else:
            status, state = "READY · HIT PING LOC", "ready"
        if getattr(self, "ping_note", ""):
            status = f"{self.ping_note} · {status}"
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
            q["deep_space"] = bool(p.get("deep_space"))
            if q["deep_space"]:
                q["scar"] = None
            d3 = self._poi_dist_3d(p)
            if d3 is not None:
                q["distance_m"], q["distance_mode"] = d3, "3d"
                q["distance_text"] = fmt_dist(d3)
            elif pos and self._frames_differ(p):
                q.pop("distance_m", None)
                q.pop("distance_text", None)      # other body / other frame: surface distance is meaningless
                q["distance_mode"] = "other_frame"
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
            "nearest_qt": None if (g3 is not None and (self.fix_deep_space() or bool((tgt or {}).get("deep_space"))
                                                     or not guide.get("frame_match", True)))
            else self.nearest_qt(tgt, pos),
            "qt_markers": self.qt_markers(),
        }

    # ------------------------------------------------------------ 3D / deep-space guidance (NB-64)
    def _frames_differ(self, p) -> bool:
        """True when POI p and the current fix both have x/y/z but were captured in different frames."""
        if not self.fix or xyz_of(p) is None or xyz_of(self.fix) is None:
            return False
        ff, pf = self.fix.get("frame"), p.get("frame")
        if not ff or not pf:
            return False
        return not frames_match(ff, pf)

    def _poi_dist_3d(self, p):
        """Straight-line distance to saved POI p when 3D applies (deep space / other body / > 2,500 km)."""
        fxyz, pxyz = xyz_of(self.fix), xyz_of(p)
        if not fxyz or not pxyz or not frames_match(self.fix.get("frame"), p.get("frame")):
            return None
        d = dist_3d(fxyz, pxyz)
        if p.get("deep_space") or self.fix_deep_space() or d > SPACE_ROUTE_M:
            return d
        pbk = body_key(p.get("body"))
        fbk = self.current_body_key()
        if pbk and fbk and pbk != fbk:
            return d
        return None

    def _trend_3d(self, key, d, t):
        """Compare straight-line distance across consecutive pings -> (trend, delta_m, dt_s)."""
        st = self._d3
        fix_id = (self.pings, (self.fix or {}).get("t"))
        if st["key"] != key:
            st.update({"key": key, "fix": fix_id, "cur": d, "prev": None, "cur_t": t, "prev_t": None})
        elif st["fix"] != fix_id:
            st.update({"fix": fix_id, "prev": st["cur"], "prev_t": st["cur_t"], "cur": d, "cur_t": t})
        else:
            st["cur"] = d
        if st["prev"] is None:
            return None, None, None
        delta = st["cur"] - st["prev"]
        dt = (st["cur_t"] - st["prev_t"]) if st["cur_t"] is not None and st["prev_t"] is not None else None
        if abs(delta) < TREND_MIN_M:
            return "steady", delta, dt
        return ("closing" if delta < 0 else "opening"), delta, dt

    def _guide_3d(self, tgt, pos):
        """3D guidance (guide, route, bearing) or None to keep the surface great-circle guide."""
        if not tgt or not self.fix:
            return None
        fxyz, txyz = xyz_of(self.fix), xyz_of(tgt)
        if not fxyz or not txyz:
            return None
        fdeep, tdeep = self.fix_deep_space(), bool(tgt.get("deep_space"))
        ff, tf = self.fix.get("frame"), tgt.get("frame")
        same_frame = frames_match(ff, tf)
        tbk = body_key(tgt.get("body")) if not tdeep else None
        if not tbk and not tdeep:
            tbk = body_key(tgt.get("zone"))
        fbk = body_key(self.fix.get("zone") or self.fix.get("body")) if not fdeep else None
        if not fbk and not fdeep:
            fbk = self.current_body_key()
        cross_body = bool(tbk and fbk and tbk != fbk) or bool(tbk and fdeep and not same_frame) or \
            bool(fbk and tdeep and not same_frame)
        d = dist_3d(fxyz, txyz) if same_frame else None
        same_body = bool(fbk and tbk and fbk == tbk)
        use3d = fdeep or tdeep or cross_body or (d is not None and d > SPACE_ROUTE_M and not same_body)
        if not use3d:
            return None
        if not same_frame and not (fdeep or tdeep or cross_body):
            return None
        route = {"active": True, "to": {"name": tgt["name"], "lat_deg": tgt["lat"], "lon_deg": tgt["lon"],
                                       "scar": None if tdeep else to_scar(tgt["lat"], tgt["lon"]),
                                       "deep_space": tdeep, "xyz": [round(q, 2) for q in txyz]},
                 "body_name": tgt.get("body")}
        tbody = body_display(tbk) if tbk else None
        if not pos:
            guide = {"state": "nofix", "note": "HIT PING LOC TO FIX POSITION", "mode": "3d", "trend": None,
                     "scar": route["to"]["scar"]}
            return guide, route, None
        base = {"mode": "3d", "xyz": [round(q, 2) for q in txyz], "from_xyz": [round(q, 2) for q in fxyz],
                "deep_space": tdeep, "scar": route["to"]["scar"], "heading_deg": self.hdg,
                "trend": None, "delta_dist_m": None, "delta_dist_text": None, "dist_3d_m": None,
                "frame_match": same_frame}
        if d is None:
            # different coordinate frames (e.g. planet-local pin vs a system-space fix): no straight-line distance
            if tdeep:
                cue = "DEEP SPACE PIN · QT TOWARD IT, THEN PING LOC"
            elif tbody:
                cue = f"QT TO {tbody.upper()} · THEN PING LOC"
            else:
                cue = "OTHER AREA · QT CLOSER, THEN PING LOC"
            guide = {**base, "state": "steer", "instruction": cue, "cue": "qt" if tbody and not tdeep else "space",
                     "cue_text": cue, "color": "#ffb62e", "bearing_deg": None, "delta_deg": None,
                     "distance_m": None, "distance_text": None, "on_course": False, "arrived": False,
                     "eta_s": None, "eta_text": fmt_eta(None)}
            return guide, route, None
        dx, dy, dz = txyz[0] - fxyz[0], txyz[1] - fxyz[1], txyz[2] - fxyz[2]
        horiz = math.hypot(dx, dy)
        brg = math.degrees(math.atan2(dy, dx)) % 360.0 if horiz > 1e-6 else None
        elev = math.degrees(math.atan2(dz, horiz))
        trend, delta, dt = self._trend_3d(str(tgt.get("id")), d, self.fix.get("t"))
        arrived = d < ARRIVE_M
        dtxt = fmt_dist(d)
        far_qt = bool(tbody and not tdeep and (cross_body or d > QT_CUE_M))
        if arrived:
            cue, col, state = "ARRIVED", "#3dff9a", "arrived"
        elif trend == "opening":
            cue, col, state = f"WRONG WAY · {fmt_signed_dist(delta)}", "#ff6a4d", "steer"
        elif trend == "closing":
            cue, col, state = f"CLOSING · {dtxt}", "#3dff9a", "steer"
        elif far_qt:
            cue, col, state = f"QT TO {tbody.upper()} · {dtxt}", "#ffb62e", "steer"
        elif tdeep or fdeep:
            cue, col, state = f"DEEP SPACE · {dtxt}", "#ffb62e", "steer"
        else:
            cue, col, state = f"STRAIGHT LINE · {dtxt}", "#ffb62e", "steer"
        eta = None
        if not arrived:
            if self.spd and 0.5 < self.spd <= QT_SPEED_MS:
                eta = d / self.spd
            elif trend == "closing" and dt and dt >= 2.0 and delta:
                eta = d / (-delta / dt)
        guide = {**base, "state": state, "instruction": cue, "cue_text": cue, "color": col,
                 "cue": "arrived" if arrived else ("qt" if cue.startswith("QT TO") else "space"),
                 "bearing_deg": None if brg is None else round(brg, 1),
                 "elevation_deg": round(elev, 1), "delta_deg": None,
                 "distance_m": d, "dist_3d_m": d, "distance_text": dtxt,
                 "vector_m": [round(dx, 1), round(dy, 1), round(dz, 1)],
                 "trend": trend, "delta_dist_m": delta,
                 "delta_dist_text": None if delta is None else fmt_signed_dist(delta),
                 "on_course": trend == "closing" or arrived, "arrived": arrived,
                 "eta_s": eta, "eta_text": fmt_eta(eta)}
        if far_qt:
            guide["qt_to"] = tbody
        return guide, route, guide["bearing_deg"]

    def _qt_pool(self):
        bk = self.current_body_key()
        if not bk:
            tgt = self.active_poi()
            bk = body_key((tgt or {}).get("body")) if tgt else None
        if not bk:
            return None, []
        return bk, [q for q in (self._poi_by_body.get(bk) or []) if is_qt_marker(q)]

    def _qt_radius(self, bk) -> float:
        R = self.radius()
        if R == FALLBACK_RADIUS_M and bk in _BODY_TABLE:
            R = float(_BODY_TABLE[bk][1])
        return R

    def qt_markers(self, limit: int = 80) -> list[dict]:
        """QT-jumpable StarMap markers of the current body (for the NAV map)."""
        bk, pool = self._qt_pool()
        return [{"id": q["id"], "name": q["name"], "type": q.get("type"), "lat": q["lat"], "lon": q["lon"]}
                for q in pool[:limit]]

    def nearest_qt(self, tgt=None, pos=None) -> dict | None:
        """Nearest QT jump point to the active target, plus how far that jump point is from the ship."""
        tgt = tgt if tgt is not None else self.active_poi()
        if not tgt:
            return None
        bk, pool = self._qt_pool()
        tbk = body_key(tgt.get("body")) if tgt.get("body") else None
        if tbk and bk and tbk != bk:
            return None                      # target is on another body
        if not pool:
            return None
        near = nearest_qt_marker({"lat": tgt["lat"], "lon": tgt["lon"], "name": tgt.get("name")},
                                 pool, self._qt_radius(bk))
        if near is None:
            return None
        if pos:
            d = gc_distance_m(pos["lat"], pos["lon"], near["lat"], near["lon"], self._qt_radius(bk))
            near["from_ship_m"] = round(d, 1)
            near["from_ship_text"] = fmt_dist(d)
            near["ship_bearing_deg"] = round(gc_bearing_deg(pos["lat"], pos["lon"], near["lat"], near["lon"]), 1)
        near["scar"] = to_scar(near["lat"], near["lon"])
        return near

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


PING_TEXT = "/showlocation"
PING_FIX_TIMEOUT_S = 3.0      # how long to wait for the game to put coordinates on the clipboard
PING_KEEP_S = 1.0             # leave the coordinates there this long (other clipboard readers) before restoring
PING_MISS_NOTE = "CHAT DIDN'T OPEN · AUTO POS PAUSED"


async def send_showlocation_ex(keys, vg=None, *, sleep=None, clip_read=None, clip_write=None,
                               fix_timeout: float = PING_FIX_TIMEOUT_S, keep_s: float = PING_KEEP_S) -> dict:
    """Run /showlocation WITHOUT typing letters (Spooner's way): save the clipboard text, put
    "/showlocation" on the clipboard, open chat, Ctrl+V, Enter, wait for the coordinates the game copies
    back, feed them to NAV, then restore the saved clipboard text. If chat doesn't open, the only keys
    the ship can see are Enter, LCtrl and V - never N / I / O.

    Returns {"ok", "text", "sent" (keys went out), "fix" (new coordinates came back), "miss" (sent, no fix)}."""
    from keysender import paste_chat_line, game_focused, chat_clip_lock
    async with chat_clip_lock():          # never overlap an emote paste on the clipboard
        sleep = sleep or asyncio.sleep
        rd = clip_read or read_clipboard_text
        wr = clip_write or write_clipboard_text
        res = {"ok": False, "text": "", "sent": False, "fix": False, "miss": False}
        if keys is None or not getattr(keys, "active", False):
            res["text"] = "POS FIX needs keypress fallback active while Star Citizen is focused"
            return res
        if getattr(keys, "dry_run", False):
            ok, text, _ = await paste_chat_line(keys, sleep=sleep)
            res.update(ok=ok, text=text)
            return res
        if not getattr(keys, "platform_ok", False):
            res["text"] = "POS FIX only works on Windows"
            return res
        ok, fg = await game_focused(keys)          # cheap check before touching the clipboard
        if not ok:
            res["text"] = f"not sent: {keys.process} is not the focused window (focused: {fg or 'unknown'})"
            return res
        saved = await asyncio.to_thread(rd)
        restore = saved if isinstance(saved, str) and saved and saved != PING_TEXT else None

        async def put_back():
            if restore is not None:
                if vg is not None:
                    vg._last_clip = restore             # an old copied fix must not be re-read as a new one
                await asyncio.to_thread(wr, restore)

        wrote = await asyncio.to_thread(wr, PING_TEXT)
        if not wrote or (await asyncio.to_thread(rd)) != PING_TEXT:
            if (await asyncio.to_thread(rd)) != saved:
                await put_back()
            res["text"] = "not sent: the clipboard is busy, try again"
            return res
        ok, text, sent = await paste_chat_line(keys, sleep=sleep)
        res["sent"] = sent
        got = None
        if ok:
            waited = 0.0
            while waited < fix_timeout:
                await sleep(0.1)
                waited += 0.1
                t = await asyncio.to_thread(rd)
                if t and t != PING_TEXT:
                    got = t
                    break
        if got is not None:
            if parse_showlocation(got) is None:   # something else wrote the clipboard: leave it alone
                res.update(text="no fix: the clipboard changed but held no coordinates", miss=bool(sent))
                return res
            if vg is not None:
                vg.ingest_clipboard(got)          # deduped with the clipboard watcher
                vg.ping_note = ""
            res.update(ok=True, fix=True, text="/showlocation pasted · position fix received")
            if restore is not None:
                await sleep(keep_s)
                if (await asyncio.to_thread(rd)) == got:   # only if nothing else replaced it meanwhile
                    await put_back()
            return res
        if (await asyncio.to_thread(rd)) == PING_TEXT:
            await put_back()
        if not ok:
            res.update(text=text, miss=bool(sent))
            return res
        res.update(miss=True, text="no fix: chat didn't open (no coordinates came back from /showlocation)")
        return res


async def send_showlocation(keys, vg=None, **kw) -> tuple[bool, str]:
    """(ok, text) wrapper of send_showlocation_ex for the manual POS FIX."""
    r = await send_showlocation_ex(keys, vg, **kw)
    return bool(r["ok"]), str(r["text"])
