"""Apex Dash - Wave 1 local helpers (pure logic, no Qt).

Clean-room helpers for the local / solo features:
  * ATC departure reminder decision
  * auto-reflow of hidden dashboard panels
  * nearest QT-jumpable marker to the active NAV target
  * keybind clash detection + "press a key to inspect"
  * adaptive ship-control ordering

Side-effect free except the small JSON helpers, so it is easy to unit test.
Local state lives in native_dash.json (already git-ignored) under the "wave1" key.
"""
from __future__ import annotations

import json
import math
import os
from pathlib import Path

HERE = Path(__file__).resolve().parent


# --------------------------------------------------------------------------- small JSON helpers
def read_json(path) -> dict:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def write_json_atomic(path, data: dict) -> bool:
    path = Path(path)
    tmp = path.with_name(path.name + ".tmp")
    try:
        tmp.write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
        return True
    except Exception:
        try:
            tmp.unlink()
        except Exception:
            pass
        return False


def load_section(path, key: str = "wave1") -> dict:
    sec = read_json(path).get(key)
    return dict(sec) if isinstance(sec, dict) else {}


def save_section(path, patch: dict, key: str = "wave1") -> bool:
    """Merge patch into prefs[key] without touching any other key in the file."""
    data = read_json(path)
    sec = data.get(key) if isinstance(data.get(key), dict) else {}
    sec = dict(sec)
    sec.update(patch or {})
    data[key] = sec
    return write_json_atomic(path, data)


# --------------------------------------------------------------------------- 1. ATC departure reminder
ATC_REMINDER_DEFAULT = True


def _truthy(v):
    if v is None:
        return None
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return bool(v)
    s = str(v).strip().upper()
    if s in ("TRUE", "1", "YES", "ON"):
        return True
    if s in ("FALSE", "0", "NO", "OFF", ""):
        return False
    return None


def ship_on_ground(is_landed=None, gear=None, speed=None, location_text: str = "") -> bool:
    """Best effort: is the ship landed / gear down / in a hangar (i.e. about to depart)?"""
    if _truthy(is_landed) is True:
        return True
    g = str(gear or "").upper()
    if "DEPLOYED" in g and "UNDEPLOYED" not in g and "RETRACTED" not in g:
        return True
    if "HANGAR" in str(location_text or "").upper():
        return True
    try:
        if speed is not None and float(speed) < 1.0 and _truthy(is_landed) is not False:
            return True
    except (TypeError, ValueError):
        pass
    return False


def atc_decision(enabled: bool, on_ground: bool) -> str:
    """-> 'remind' (show the departure banner, hold the ATC call), 'toast' (send + quick note) or 'send'."""
    if not enabled:
        return "send"
    return "remind" if on_ground else "toast"


# --------------------------------------------------------------------------- 3. panel visibility / reflow
PANELS = (
    ("power", "POWER / SYSTEMS"),
    ("compass", "COMPASS"),
    ("status", "STATUS LIGHTS"),
    ("combat", "COMBAT LOG"),
    ("navcard", "NAV / LOCATION CARD"),
    ("controls", "UTILITY / CONTROLS"),
)
PANEL_IDS = tuple(p[0] for p in PANELS)
COLUMN_STRETCH = {"left": 24, "middle": 50, "right": 26}


def clean_hidden(hidden) -> list:
    if not isinstance(hidden, (list, tuple, set)):
        return []
    hs = set(hidden)
    return [p for p in PANEL_IDS if p in hs]


def toggle_hidden(hidden, panel: str) -> list:
    cur = clean_hidden(hidden)
    if panel not in PANEL_IDS:
        return cur
    if panel in cur:
        cur.remove(panel)
    else:
        cur.append(panel)
    return [p for p in PANEL_IDS if p in cur]


def column_plan(hidden, view: str = "FLIGHT") -> dict:
    """Which columns are fully hidden for this view, and the stretch each visible column gets.

    Hidden columns collapse and the remaining ones share the full width in proportion to their
    original stretch. Never hides every column."""
    h = set(clean_hidden(hidden))
    view = (view or "FLIGHT").upper()
    cols = {"left": False, "middle": False, "right": False}
    if view in ("FLIGHT", "MINING", "NAV"):
        cols["left"] = "power" in h
    if view in ("FLIGHT", "MINING"):
        cols["right"] = "controls" in h
    visible = [c for c, hid in cols.items() if not hid]
    total = sum(COLUMN_STRETCH[c] for c in visible) or 1
    stretch = {c: (0 if cols[c] else round(100 * COLUMN_STRETCH[c] / total)) for c in cols}
    return {"hidden_columns": cols, "stretch": stretch, "hidden_panels": sorted(h)}


def center_hidden(hidden, view: str = "FLIGHT") -> set:
    """Center-column panels hidden in this view (only the flight deck has these sub-panels)."""
    if (view or "").upper() != "FLIGHT":
        return set()
    return set(clean_hidden(hidden)) & {"compass", "status", "combat", "navcard"}


# --------------------------------------------------------------------------- 4. nearest QT marker
QT_TYPES = {
    "outpost", "security outpost", "colonial outpost", "derelict outpost", "abandoned outpost",
    "mining base", "landing zone", "spaceport", "distribution center", "orbital station",
    "underground facility", "onyx facility", "forward operating base", "comm array",
    "planetary alignment facility", "prison", "colonial bunker", "asteroidbase", "orbital laser platform",
}


def is_qt_marker(poi: dict) -> bool:
    t = str((poi or {}).get("type") or "").strip().lower()
    name = str((poi or {}).get("name") or "").upper()
    if t in QT_TYPES:
        return True
    return name.startswith("OM-") or name.startswith("OM ") or "ORBITAL MARKER" in name


def _hav_m(lat1, lon1, lat2, lon2, radius):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dl = math.radians(lon2 - lon1)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * radius * math.asin(min(1.0, math.sqrt(a)))


def _bearing(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dl = math.radians(lon2 - lon1)
    y = math.sin(dl) * math.cos(p2)
    x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return (math.degrees(math.atan2(y, x)) + 360.0) % 360.0


def nearest_qt_marker(target, pois, radius_m: float = 1_000_000.0, body_key=None, same_spot_m: float = 150.0):
    """Nearest QT-jumpable marker to target ({lat, lon, name?}), excluding the target itself.

    -> {"name", "type", "distance_m", "distance_km", "bearing_deg", "lat", "lon"} or None."""
    if not isinstance(target, dict) or not pois:
        return None
    try:
        tlat, tlon = float(target["lat"]), float(target["lon"])
    except (KeyError, TypeError, ValueError):
        return None
    bk = body_key or target.get("body_key")
    tname = str(target.get("name") or "").strip().upper()
    best = None
    for p in pois:
        if not isinstance(p, dict) or not is_qt_marker(p):
            continue
        if bk and p.get("body_key") and p.get("body_key") != bk:
            continue
        try:
            plat, plon = float(p["lat"]), float(p["lon"])
        except (KeyError, TypeError, ValueError):
            continue
        d = _hav_m(tlat, tlon, plat, plon, radius_m)
        if d <= same_spot_m:
            continue                      # the target itself (or a marker on top of it)
        if tname and str(p.get("name") or "").strip().upper() == tname and d <= 2000.0:
            continue
        if best is None or d < best[0]:
            best = (d, p, plat, plon)
    if best is None:
        return None
    d, p, plat, plon = best
    return {"name": str(p.get("name") or "?"), "type": p.get("type"), "distance_m": d,
            "distance_km": d / 1000.0, "bearing_deg": _bearing(plat, plon, tlat, tlon),
            "lat": plat, "lon": plon}


def fmt_qt_hint(near) -> str:
    if not near:
        return ""
    km = near["distance_km"]
    dist = f"{km:.1f}" if km < 100 else f"{km:.0f}"
    return f"QT: {near['name']} ({dist} km · HDG {int(round(near['bearing_deg'])) % 360:03d}°)"


class PoiIndex:
    """Lazy, cached reader of the local StarMap POI database (poi_db/*.json|csv, else poi_cache.json)."""

    def __init__(self, base_dir=HERE):
        self.base = Path(base_dir)
        self._rows = None
        self._stamp = None

    def _files(self):
        files = []
        d = self.base / "poi_db"
        if d.is_dir():
            files = sorted(f for f in d.iterdir() if f.is_file() and f.suffix.lower() in (".json", ".csv"))
        return files or [self.base / "poi_cache.json"]

    def rows(self) -> list:
        files = self._files()
        stamp = tuple((str(f), f.stat().st_mtime if f.exists() else 0) for f in files)
        if self._rows is not None and stamp == self._stamp:
            return self._rows
        rows: list = []
        try:
            import verseguide as vg
            for f in files:
                if f.exists():
                    rows += vg.normalize_poi_rows(vg._rows(vg._read_poi_file(f)))
        except Exception:
            rows = []
        self._rows, self._stamp = rows, stamp
        return rows

    def body_radius(self, body_key, fallback=None) -> float:
        try:
            import verseguide as vg
            if body_key and body_key in vg._BODY_TABLE:
                return float(vg._BODY_TABLE[body_key][1])
        except Exception:
            pass
        try:
            return float(fallback)
        except (TypeError, ValueError):
            return 1_000_000.0

    def body_key_of(self, name):
        try:
            import verseguide as vg
            return vg.body_key(name)
        except Exception:
            return None


def nav_qt_hint(vg_snap, index: PoiIndex):
    """Nearest QT marker for the active target in a VerseGuide snapshot (or None)."""
    if not isinstance(vg_snap, dict):
        return None
    route = vg_snap.get("route") or {}
    to = route.get("to") or {}
    if not route.get("active") and not vg_snap.get("active_poi_id"):
        return None
    if to.get("lat_deg") is None or to.get("lon_deg") is None:
        return None
    spot = vg_snap.get("spot") or {}
    body = route.get("body_name") or vg_snap.get("body") or spot.get("body_name")
    bk = index.body_key_of(body) if body else None
    if not bk:
        bk = spot.get("map_body") or vg_snap.get("map_body") or None
    if body and not bk:
        return None
    radius = index.body_radius(bk, spot.get("radius_m"))
    target = {"lat": to.get("lat_deg"), "lon": to.get("lon_deg"), "name": to.get("name")}
    rows = index.rows()
    if bk:
        rows = [r for r in rows if r.get("body_key") == bk]
    return nearest_qt_marker(target, rows, radius, bk)


# --------------------------------------------------------------------------- 5a. keybind clashes
_MOD_ALIASES = {
    "lctrl": "lctrl", "ctrl": "lctrl", "control": "lctrl", "leftctrl": "lctrl",
    "rctrl": "rctrl", "rightctrl": "rctrl",
    "lalt": "lalt", "alt": "lalt", "leftalt": "lalt",
    "ralt": "ralt", "altgr": "ralt", "rightalt": "ralt",
    "lshift": "lshift", "shift": "lshift", "leftshift": "lshift",
    "rshift": "rshift", "rightshift": "rshift",
}
_MOD_ORDER = ("lctrl", "rctrl", "lshift", "rshift", "lalt", "ralt")
_KEY_ALIASES = {"escape": "esc", "return": "enter", "del": "delete", "ins": "insert", "pgup": "pageup",
                "pgdn": "pagedown", "spacebar": "space"}


def normalize_combo(combo) -> str:
    """'LAlt + F5' / 'alt+f5' -> 'lalt+f5' (modifiers in a fixed order). '' for unbound."""
    if combo is None:
        return ""
    if isinstance(combo, (list, tuple)):
        parts = [str(c) for c in combo]
    else:
        s = str(combo).strip().lower()
        if not s or s in ("none", "null", "unbound"):
            return ""
        parts = ["+"] if s == "+" else [p for p in s.replace(" ", "").split("+") if p]
        if s.endswith("++"):
            parts.append("+")
    mods, keys = [], []
    for p in parts:
        p = p.strip().lower()
        if p.startswith("kb_"):
            p = p[3:]
        if p in _MOD_ALIASES:
            m = _MOD_ALIASES[p]
            if m not in mods:
                mods.append(m)
        else:
            keys.append(_KEY_ALIASES.get(p, p))
    mods.sort(key=_MOD_ORDER.index)
    return "+".join(mods + keys)


def load_keybinds(path=None) -> dict:
    """keybinds.json -> {bind_name: {"keys", "hold", "note"}}. Missing / unreadable -> {}."""
    data = read_json(path or (HERE / "keybinds.json"))
    binds = data.get("binds") if isinstance(data.get("binds"), dict) else {}
    out = {}
    for name, b in binds.items():
        if str(name).startswith("_") or not isinstance(b, dict):
            continue
        out[name] = {"keys": b.get("keys"), "hold": bool(b.get("hold")), "note": str(b.get("note") or "")}
    return out


def _label(name: str, b: dict) -> str:
    note = (b.get("note") or "").strip()
    return note or name.replace("_", " ").upper()


def find_clashes(binds: dict) -> list:
    """Groups of Dash binds that share the same key combo.

    Tap vs hold on the same key is how the power keys work (F5 tap = up, F5 hold = max), so a group is a
    real clash only when two or more binds share the key with the same press type.
    -> [{"combo", "actions": [labels], "binds": [names], "kind": "clash"|"tap_hold"}]"""
    groups: dict = {}
    for name, b in (binds or {}).items():
        b = b if isinstance(b, dict) else {"keys": b}
        combo = normalize_combo(b.get("keys"))
        if combo:
            groups.setdefault(combo, []).append((name, b))
    out = []
    for combo, items in groups.items():
        if len(items) < 2:
            continue
        holds = [bool(b.get("hold")) for _, b in items]
        kind = "clash" if (holds.count(True) > 1 or holds.count(False) > 1) else "tap_hold"
        out.append({"combo": combo, "binds": [n for n, _ in items],
                    "actions": [_label(n, b) + (" (hold)" if b.get("hold") else "") for n, b in items],
                    "kind": kind})
    out.sort(key=lambda g: (g["kind"] != "clash", g["combo"]))
    return out


def actions_for_key(binds: dict, combo) -> list:
    want = normalize_combo(combo)
    if not want:
        return []
    out = []
    for name, b in (binds or {}).items():
        b = b if isinstance(b, dict) else {"keys": b}
        if normalize_combo(b.get("keys")) == want:
            out.append({"bind": name, "label": _label(name, b), "hold": bool(b.get("hold"))})
    return out


def qt_combo(key_text: str, ctrl=False, alt=False, shift=False, altgr=False) -> str:
    """Build a keybinds-style combo from a Qt key event (key text already mapped to a name)."""
    parts = []
    if ctrl:
        parts.append("lctrl")
    if shift:
        parts.append("lshift")
    if altgr:
        parts.append("ralt")
    elif alt:
        parts.append("lalt")
    k = (key_text or "").strip().lower()
    if k and k not in ("ctrl", "alt", "shift", "altgr", "control", "meta"):
        parts.append(k)
    return normalize_combo("+".join(parts)) if parts else ""


# --------------------------------------------------------------------------- 5b. adaptive controls
ADAPTIVE_DEFAULT = False


def record_tap(counts, button_id: str) -> dict:
    c = dict(counts or {})
    c[button_id] = int(c.get(button_id, 0) or 0) + 1
    return c


def adaptive_order(default_ids: list, counts, enabled: bool) -> list:
    ids = list(default_ids)
    if not enabled or not counts:
        return ids
    pos = {b: i for i, b in enumerate(ids)}
    return sorted(ids, key=lambda b: (-int((counts or {}).get(b, 0) or 0), pos[b]))

