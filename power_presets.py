"""Per-ship Power Level Presets for the Apex MFD (pure logic, no Qt).

Storage: power_presets.json in the app root (next to betty.json / keybinds.json). It is user data and is
never shipped in the update zip.

    {
      "step_delay_ms": 60,
      "ships": {
        "DEFAULT": {"1": {...slot...}, "2": {...}, "3": {...}},
        "RSI CONSTELLATION CENTAURUS MK5": {"1": {...}, ...}
      }
    }

A slot is {"label": "CMBT", "wpn": {"mode": "max"|"pips"|"off", "pips": 0..12}, "eng": {...}, "shld": {...}}.
Ships without their own entry use DEFAULT.
"""
from __future__ import annotations

import copy
import json
import re
from pathlib import Path

HERE = Path(__file__).resolve().parent
PRESETS_FILE = HERE / "power_presets.json"
DEFAULT_KEY = "DEFAULT"
SLOTS = ("1", "2", "3")
SYSTEMS = ("wpn", "eng", "shld")
MAX_PIPS = 12
MAX_LABEL = 8
DEFAULT_STEP_DELAY_MS = 60
MIN_STEP_DELAY_MS, MAX_STEP_DELAY_MS = 20, 2000
QUICK_LABELS = ("CMBT", "NAV", "SHLD", "RUN", "STLH", "MINE")

# system -> (power telemetry field, bind prefix, grpc on action, grpc off action)
SYSTEM_INFO = {
    "wpn": ("weapons", "power_weapons", "v_power_set_weapons_on", "v_power_set_weapons_off"),
    "eng": ("engines", "power_engines", "v_power_set_thrusters_on", "v_power_set_thrusters_off"),
    "shld": ("shieldGenerators", "power_shields", "v_power_set_shields_on", "v_power_set_shields_off"),
}

BUILTIN_DEFAULTS = {
    "1": {"label": "CMBT", "wpn": {"mode": "max", "pips": MAX_PIPS},
          "eng": {"mode": "pips", "pips": 3}, "shld": {"mode": "pips", "pips": 4}},
    "2": {"label": "NAV", "wpn": {"mode": "pips", "pips": 1},
          "eng": {"mode": "max", "pips": MAX_PIPS}, "shld": {"mode": "pips", "pips": 3}},
    "3": {"label": "SHLD", "wpn": {"mode": "pips", "pips": 1},
          "eng": {"mode": "pips", "pips": 3}, "shld": {"mode": "max", "pips": MAX_PIPS}},
}


def normalize_ship(name) -> str:
    """'RSI_Constellation_Centaurus_Mk5' -> 'RSI CONSTELLATION CENTAURUS MK5'. Empty / missing -> DEFAULT."""
    s = re.sub(r"[\s_]+", " ", str(name or "")).strip().upper()
    return s or DEFAULT_KEY


def clean_label(label) -> str:
    return re.sub(r"\s+", " ", str(label or "")).strip().upper()[:MAX_LABEL]


def clean_system(v) -> dict:
    if not isinstance(v, dict):
        v = {}
    mode = str(v.get("mode") or "pips").lower()
    if mode not in ("pips", "max", "off"):
        mode = "pips"
    try:
        pips = int(v.get("pips", 0))
    except (TypeError, ValueError):
        pips = 0
    return {"mode": mode, "pips": max(0, min(MAX_PIPS, pips))}


def clean_slot(v, fallback: dict) -> dict:
    if not isinstance(v, dict):
        return copy.deepcopy(fallback)
    out = {"label": clean_label(v.get("label", fallback.get("label", "")))}
    for s in SYSTEMS:
        out[s] = clean_system(v.get(s)) if s in v else copy.deepcopy(fallback[s])
    return out


def clean_step_delay(v) -> int:
    try:
        ms = int(v)
    except (TypeError, ValueError):
        return DEFAULT_STEP_DELAY_MS
    return max(MIN_STEP_DELAY_MS, min(MAX_STEP_DELAY_MS, ms))


class PowerPresets:
    def __init__(self, path: Path | str | None = None):
        self.path = Path(path) if path else PRESETS_FILE
        self.data = self._empty()
        self.load()

    @staticmethod
    def _empty() -> dict:
        return {"step_delay_ms": DEFAULT_STEP_DELAY_MS, "ships": {DEFAULT_KEY: copy.deepcopy(BUILTIN_DEFAULTS)}}

    def load(self) -> dict:
        data = self._empty()
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw = {}
        if isinstance(raw, dict):
            data["step_delay_ms"] = clean_step_delay(raw.get("step_delay_ms", DEFAULT_STEP_DELAY_MS))
            ships = raw.get("ships")
            if isinstance(ships, dict):
                for name, slots in ships.items():
                    key = normalize_ship(name)
                    if not isinstance(slots, dict):
                        continue
                    base = data["ships"].get(DEFAULT_KEY, BUILTIN_DEFAULTS)
                    data["ships"][key] = {k: clean_slot(slots.get(k), base.get(k, BUILTIN_DEFAULTS[k])) for k in SLOTS}
        self.data = data
        return data

    def save(self) -> bool:
        try:
            tmp = self.path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(self.data, indent=2) + "\n", encoding="utf-8")
            tmp.replace(self.path)
            return True
        except OSError:
            return False

    @property
    def step_delay_ms(self) -> int:
        return clean_step_delay(self.data.get("step_delay_ms", DEFAULT_STEP_DELAY_MS))

    def has_ship(self, ship) -> bool:
        key = normalize_ship(ship)
        return key != DEFAULT_KEY and key in self.data["ships"]

    def scope_key(self, ship) -> str:
        """The entry a ship reads from: its own if saved, else DEFAULT."""
        key = normalize_ship(ship)
        return key if self.has_ship(key) else DEFAULT_KEY

    def slots_for(self, ship, scope: str | None = None) -> dict:
        key = DEFAULT_KEY if scope == DEFAULT_KEY else (normalize_ship(ship) if scope == "ship" and normalize_ship(ship) != DEFAULT_KEY
                                                        else self.scope_key(ship))
        slots = self.data["ships"].get(key) or self.data["ships"][DEFAULT_KEY]
        dflt = self.data["ships"][DEFAULT_KEY]
        return {k: clean_slot(slots.get(k), dflt.get(k, BUILTIN_DEFAULTS[k])) for k in SLOTS}

    def slot(self, ship, n, scope: str | None = None) -> dict:
        return self.slots_for(ship, scope)[str(n)]

    def set_slot(self, ship, n, slot: dict, scope: str | None = None, save: bool = True) -> dict:
        """Save a slot. scope 'ship' writes the ship's own entry (created as a copy of what it currently
        reads, so the other slots keep their values); scope 'DEFAULT' or no ship writes DEFAULT."""
        n = str(n)
        key = normalize_ship(ship)
        if scope == DEFAULT_KEY or key == DEFAULT_KEY:
            key = DEFAULT_KEY
        ships = self.data["ships"]
        if key not in ships:
            ships[key] = copy.deepcopy(ships[DEFAULT_KEY])
        ships[key][n] = clean_slot(slot, BUILTIN_DEFAULTS.get(n, BUILTIN_DEFAULTS["1"]))
        if save:
            self.save()
        return ships[key][n]

    def reset_ship(self, ship, save: bool = True) -> None:
        key = normalize_ship(ship)
        if key != DEFAULT_KEY:
            self.data["ships"].pop(key, None)
            if save:
                self.save()


def build_sequence(slot: dict, power: dict | None = None) -> list[dict]:
    """Ordered list of dispatch messages for recalling a slot.

    power: {"wpn": True/False/None, "eng": ..., "shld": ...} current per-system power state.
    Each message is {"type": "key", "bind": ...} (pip binds, same as the left-panel buttons) or
    {"type": "action", "action_name": ..., "fallback_bind": ...} (explicit set-on / set-off, gRPC with key fallback).
    """
    power = power or {}
    seq: list[dict] = []
    for s in SYSTEMS:
        if not isinstance((slot or {}).get(s), dict):
            continue                        # system not specified in this slot: leave it alone
        cfg = clean_system(slot.get(s))
        _, prefix, on_act, off_act = SYSTEM_INFO[s]
        state = power.get(s)
        if cfg["mode"] == "off":
            if state is not False:          # already off -> skip; on or unknown -> explicit OFF (idempotent)
                seq.append({"type": "action", "action_name": off_act, "fallback_bind": prefix + "_off"})
            continue
        if state is not True:               # off or unknown -> explicit ON (idempotent) before setting pips
            seq.append({"type": "action", "action_name": on_act, "fallback_bind": prefix + "_on"})
        if cfg["mode"] == "max":
            seq.append({"type": "key", "bind": prefix + "_max"})
        else:
            seq.append({"type": "key", "bind": prefix + "_min"})
            seq += [{"type": "key", "bind": prefix + "_up"}] * cfg["pips"]
    return seq


def slot_summary(slot: dict) -> str:
    parts = []
    for s in SYSTEMS:
        c = clean_system(slot.get(s))
        parts.append(f"{s.upper()} " + ("OFF" if c["mode"] == "off" else "MAX" if c["mode"] == "max" else str(c["pips"])))
    return " · ".join(parts)
