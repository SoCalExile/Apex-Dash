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


# ----------------------------------------------------------------------------------------------
# Bridge-side preset pacing (added for the pip-drop fix).
#
# Both dashes (Edge nativedash.py and the Kindle web page) build the recall sequence themselves and
# send it to the bridge as individual key / action messages, step_delay_ms (60 ms) apart. The bridge
# therefore collects that burst, reorders it and replays it with safer timing, so neither dash has to
# be restarted or refreshed.
#
# Optional keys in power_presets.json (top level; defaults used when absent, the file is never rewritten):
#   "settle_after_hold_ms": 250   pause after every MIN / MAX hold (and after an ON/OFF switch)
#   "tap_gap_ms": 140             pause after every pip UP tap before the next key
#   "collect_ms": 350             silence that marks the end of a preset burst
# ----------------------------------------------------------------------------------------------
import asyncio
import logging
import time

_log = logging.getLogger("sc-dash")

DEFAULT_SETTLE_MS = 250
DEFAULT_TAP_GAP_MS = 140
DEFAULT_COLLECT_MS = 350

_PREFIX_TO_SYS = {info[1]: s for s, info in SYSTEM_INFO.items()}
_ON_OFF_ACTIONS = {}
for _s, (_f, _p, _on, _off) in SYSTEM_INFO.items():
    _ON_OFF_ACTIONS[_on] = (_s, "on")
    _ON_OFF_ACTIONS[_off] = (_s, "off")
    _ON_OFF_ACTIONS[_p + "_on"] = (_s, "on")
    _ON_OFF_ACTIONS[_p + "_off"] = (_s, "off")


def classify(msg: dict):
    """(system, kind) for a preset-related dash message, else None.
    kind is one of min / max / up / down (pip keys) or on / off (explicit power switches)."""
    if not isinstance(msg, dict):
        return None
    t = msg.get("type")
    if t == "key":
        bind = str(msg.get("bind") or "")
        try:
            if int(msg.get("times") or 1) != 1:
                return None
        except (TypeError, ValueError):
            return None
        for suffix in ("min", "max", "up", "down"):
            if bind.endswith("_" + suffix):
                sys_ = _PREFIX_TO_SYS.get(bind[: -(len(suffix) + 1)])
                if sys_:
                    return sys_, suffix
        if bind in _ON_OFF_ACTIONS:
            return _ON_OFF_ACTIONS[bind]
        return None
    if t == "action":
        for name in (str(msg.get("action_name") or "").strip(), str(msg.get("fallback_bind") or "").strip()):
            if name in _ON_OFF_ACTIONS:
                return _ON_OFF_ACTIONS[name]
        return None
    return None


def _msg_label(msg: dict) -> str:
    return str(msg.get("bind") or msg.get("fallback_bind") or msg.get("action_name") or "?")


def reorder_sequence(seq: list[dict]) -> list[dict]:
    """Group the burst per system and put MAX / OFF systems first, exact numbered (MIN + UPs) systems last.
    Order inside each group and the order of messages inside a system are kept."""
    groups: list[dict] = []
    for msg in seq:
        c = classify(msg)
        if c is None:
            groups.append({"sys": None, "msgs": [msg], "exact": False})
            continue
        sys_, kind = c
        if groups and groups[-1]["sys"] == sys_:
            g = groups[-1]
        else:
            g = {"sys": sys_, "msgs": [], "exact": False}
            groups.append(g)
        g["msgs"].append(msg)
        if kind in ("min", "up", "down"):
            g["exact"] = True
    first = [g for g in groups if not g["exact"]]
    last = [g for g in groups if g["exact"]]
    return [m for g in first + last for m in g["msgs"]]


def timing_from_file(path=None) -> dict:
    raw = {}
    try:
        raw = json.loads(Path(path or PRESETS_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raw = {}
    if not isinstance(raw, dict):
        raw = {}

    def ms(key, default, lo, hi):
        try:
            v = int(raw.get(key, default))
        except (TypeError, ValueError):
            v = default
        return max(lo, min(hi, v))
    return {"settle_ms": ms("settle_after_hold_ms", DEFAULT_SETTLE_MS, 0, 3000),
            "tap_gap_ms": ms("tap_gap_ms", DEFAULT_TAP_GAP_MS, 20, 3000),
            "collect_ms": ms("collect_ms", DEFAULT_COLLECT_MS, 100, 3000)}


class PresetPacer:
    """Collects a preset burst from the dashes, then replays it reordered and paced.

    feed() returns None when the message is not part of preset handling (caller presses it as before),
    or (ok, text) when the pacer took it (queued or ignored)."""

    def __init__(self, sender, timing_loader=timing_from_file, sleep=None, clock=None):
        self._sender = sender                  # async (msg) -> (ok, text)
        self._timing_loader = timing_loader
        self._sleep = sleep or asyncio.sleep
        self._clock = clock or time.monotonic
        self.buf: list[dict] = []
        self.collecting = False
        self.running = False
        self.seen_systems: set = set()
        self.cur_sys = None
        self._collect_task = None
        self._run_task = None
        self.last_plan: list[dict] = []

    @property
    def busy(self) -> bool:
        return self.collecting or self.running

    def _is_restart(self, sys_, kind) -> bool:
        """A dash cancels its previous recall when a preset is pressed again, so a MIN/MAX/OFF for a
        system that already appeared (or a second MIN/MAX for the current one) starts a new burst."""
        if kind in ("min", "max", "off"):
            if sys_ in self.seen_systems and (sys_ != self.cur_sys or kind != "off"):
                return True
            if sys_ == self.cur_sys and any((classify(m) or (None, None))[1] in ("min", "max")
                                            for m in self.buf if (classify(m) or (None,))[0] == sys_):
                return True
        return False

    async def feed(self, msg: dict):
        c = classify(msg)
        if self.running:
            if c is not None:
                _log.info("power preset: ignored %s (a preset is still being applied)", _msg_label(msg))
                return True, "ignored: a power preset is still being applied"
            return None
        if not self.collecting:
            if c is not None and c[1] in ("min", "max"):
                self._begin(msg, c)
                return True, "queued for power preset"
            return None
        # collecting
        if c is None:
            await self._flush()                # unrelated key: finish the preset first, keep order
            return None
        sys_, kind = c
        if kind == "on" and sys_ in self.seen_systems and sys_ != self.cur_sys:
            _log.info("power preset: new press while collecting, dropping %d earlier step(s)", len(self.buf))
            self.buf = []
            self.seen_systems = set()
            self.cur_sys = None
        elif self._is_restart(sys_, kind):
            # keep an ON switch that opened the new burst (sent just before its MIN/MAX)
            prev = classify(self.buf[-1]) if self.buf else None
            keep = [self.buf[-1]] if prev == (sys_, "on") else []
            _log.info("power preset: new press while collecting, dropping %d earlier step(s)", len(self.buf) - len(keep))
            self.buf = keep
            self.seen_systems = set()
            self.cur_sys = None
        self.buf.append(dict(msg))
        self.seen_systems.add(sys_)
        self.cur_sys = sys_
        self._arm_collect()
        return True, "queued for power preset"

    def _begin(self, msg, c):
        self.collecting = True
        self.buf = [dict(msg)]
        self.seen_systems = {c[0]}
        self.cur_sys = c[0]
        self._arm_collect()

    def _arm_collect(self):
        if self._collect_task is not None:
            self._collect_task.cancel()
        self._collect_task = asyncio.ensure_future(self._collect_wait(self.timing()["collect_ms"]))

    def timing(self) -> dict:
        try:
            return self._timing_loader()
        except Exception:
            return {"settle_ms": DEFAULT_SETTLE_MS, "tap_gap_ms": DEFAULT_TAP_GAP_MS, "collect_ms": DEFAULT_COLLECT_MS}

    async def _collect_wait(self, collect_ms):
        try:
            await asyncio.sleep(collect_ms / 1000.0)
        except asyncio.CancelledError:
            return
        self._collect_task = None
        if self.collecting:
            self._start_run()

    async def _flush(self):
        if self._collect_task is not None:
            self._collect_task.cancel()
            self._collect_task = None
        if self.collecting:
            task = self._start_run()
            if task is not None:
                await task

    def _start_run(self):
        seq, self.buf = self.buf, []
        self.collecting = False
        self.running = True
        self._run_task = asyncio.ensure_future(self._run(seq))
        return self._run_task

    async def _run(self, seq):
        try:
            plan = reorder_sequence(seq)
            self.last_plan = plan
            tm = self.timing()
            _log.info("power preset: applying %d step(s): %s -> %s (settle %d ms after holds, %d ms after taps)",
                      len(plan), " ".join(_msg_label(m) for m in seq), " ".join(_msg_label(m) for m in plan),
                      tm["settle_ms"], tm["tap_gap_ms"])
            for i, m in enumerate(plan):
                try:
                    ok, text = await self._sender(m)
                except Exception as e:  # never leave the lock stuck
                    ok, text = False, f"{type(e).__name__}: {e}"
                if not ok:
                    _log.warning("power preset: step %s failed: %s", _msg_label(m), text)
                if i == len(plan) - 1:
                    break
                c = classify(m)
                kind = c[1] if c else None
                if kind in ("up", "down"):
                    gap = tm["tap_gap_ms"]
                elif kind in ("min", "max", "on", "off"):
                    gap = tm["settle_ms"]
                else:
                    gap = tm["tap_gap_ms"]
                if gap > 0:
                    await self._sleep(gap / 1000.0)
            _log.info("power preset: done")
        finally:
            self.running = False
