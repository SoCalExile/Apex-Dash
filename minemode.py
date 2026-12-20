"""MINE layout follows the game's mining-mode key (read-only input watching, like the ping bind).

The 4.10 LIVE telemetry schema (sc_telemetry_4.10.201.48085) has no operator-mode / mining-mode /
salvage-mode field, so the dashboard cannot read the current ship mode from the feed. It follows
the key instead.

On most ships the Mining Operator Mode bind (actionmaps v_toggle_mining_mode, default M, or
v_set_mining_mode; keyboard, mouse or joystick, double-tap binds included) toggles normal ↔ mining.
On ships listed in ore_config.json minemode.cycles (the Gatac Hyun, matched by vehicle name), the
same key is a 3-step cycle: normal → mining → salvage → normal. The MINE screen is shown only in
mining; salvage uses the SHIP layout. A separate salvage-mode bind (v_toggle_salvage_mode /
v_set_salvage_mode) that is not the same key as M jumps directly to salvage (or back to normal).
Scan mode is tracked on the same operator-mode slot and is mutually exclusive with mining, salvage
and normal: v_toggle_scan_mode (default V) and v_set_scan_mode jump to scan (or back to normal).
A physical bind may be 1-tap scan and 2-tap mining (the same HOTAS button): both are watched;
a single press is scan, a double-tap is the mining cycle. Other operator-mode binds (quantum,
missile, guns/combat, flight) exit scan back to normal.
The mining-cycle key (M) from scan enters mining. Scan never changes the FOOT/SHIP/MINE layout;
while it is on, the signature reader runs continuously (ping stays a fallback in any mode).

A dash button that sends the mining-mode key does the same — once: a watched press within `echo_s`
(0.3 s) of a dash-sent mode key is ignored. Long-press that button to cycle the *dash's* notion
only (resync, no game key). Getting out of the seat resets to normal.
"""
from __future__ import annotations

import json
import logging
import re
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
log = logging.getLogger("minemode")

MINE_ACTIONS = ["v_toggle_mining_mode", "v_set_mining_mode"]
SALVAGE_ACTIONS = ["v_toggle_salvage_mode", "v_set_salvage_mode"]
DEFAULT_BINDS = [("kb1_m", 1)]                       # game default: Toggle Mining Operator Mode = M
DASH_MINE_KEYS = {"mining_mode"}                     # keybinds.json names that cycle / toggle mining mode
DASH_SALVAGE_KEYS = {"salvage_mode"}                 # ... that jump directly to salvage
DASH_SCAN_KEYS = {"scanning_mode"}                   # ... that jump to scan (not an "exit")
DASH_EXIT_KEYS = {"quantum_mode"}                    # ... that leave operator mode for something else
SCAN_ACTIONS = ["v_toggle_scan_mode", "v_set_scan_mode"]
DEFAULT_SCAN_BINDS = [("kb1_v", 1)]                  # game default: Toggle Scanning Operator Mode = V
# Other operator modes the game can switch to: any of these should leave SCAN (back to normal).
EXIT_ACTIONS = [
    "v_toggle_quantum_mode", "v_set_quantum_mode",
    "v_toggle_missile_mode", "v_set_missile_mode",
    "v_toggle_guns_mode", "v_set_guns_mode",
    "v_toggle_flight_mode", "v_set_flight_mode",
]
SEATED = re.compile(r"SEAT|PILOT|DRIV|MOUNT|TURRET", re.I)
UNSEATED = re.compile(r"UNSEAT|EXIT", re.I)

# Known operator slots. Everyone else is the 2-step default. Extend in ore_config.json minemode.cycles.
KNOWN_MODES = ("normal", "mining", "salvage", "scan")
DEFAULT_CYCLE = ["normal", "mining"]
DEFAULT_CYCLES = [
    {"match": "Hyun", "modes": ["normal", "mining", "salvage"]},
]


def action_kind(text: str) -> str | None:
    """A game action's id/label -> toggle (mining cycle), salvage_toggle / salvage_set, exit, or None."""
    t = (text or "").lower()
    if re.search(r"operator", t) or re.search(r"(set|toggle)_?\w*_mode", t):
        if re.search(r"min(e|ing)", t) and not re.search(r"laser|module|jettison|consumable", t):
            return "toggle"
        if re.search(r"salvag", t) and not re.search(r"gimbal|beam|head|cutter|tractor", t):
            if re.search(r"toggle", t):
                return "salvage_toggle"
            if re.search(r"(^|_|\s)set(_|\s|$)|\bset\b", t):
                return "salvage_set"
            return "salvage_toggle"
        if re.search(r"scan", t) and not re.search(r"scanner|signature|ping|result", t):
            if re.search(r"toggle", t):
                return "scan_toggle"
            if re.search(r"(^|_|\s)set(_|\s|$)|set", t):
                return "scan_set"
            return "scan_toggle"
        if re.search(r"quantum|refuel|missile|guns|flight|combat", t) and not re.search(
                r"launch|cycle|max_missile|weapon|gimbal|decoupl|assist|cruise|landing|headlook|freelook|view", t):
            return "exit"
    return None


def cycle_for(vehicle: str, cycles: list | None = None) -> list:
    """Mode list for this vehicle. `match` is a case-insensitive substring of class_name or name."""
    v = vehicle or ""
    for c in (cycles or DEFAULT_CYCLES):
        m = str(c.get("match") or "").strip()
        modes = [x for x in (c.get("modes") or []) if x in KNOWN_MODES]
        if m and m.lower() in v.lower() and len(modes) >= 2:
            return modes
    return list(DEFAULT_CYCLE)


def load_cycles(cfg: dict | None = None, path: Path | None = None) -> list:
    """Cycles from a minemode cfg dict, an ore_config.json, or the built-in default (Hyun = 3-step)."""
    data = cfg
    if data is None:
        p = path or HERE / "ore_config.json"
        try:
            data = json.loads(p.read_text(encoding="utf-8-sig")) if p.exists() else {}
        except Exception:
            data = {}
    block = data.get("minemode") if isinstance(data, dict) else None
    raw = (block or data or {}).get("cycles") if isinstance(block or data, dict) else None
    if not isinstance(raw, list) or not raw:
        return [dict(c) for c in DEFAULT_CYCLES]
    out = []
    for c in raw:
        if not isinstance(c, dict):
            continue
        m = str(c.get("match") or "").strip()
        modes = [x for x in (c.get("modes") or []) if x in KNOWN_MODES]
        if m and len(modes) >= 2:
            out.append({"match": m, "modes": modes})
    return out or [dict(c) for c in DEFAULT_CYCLES]


def resolve_mine_binds(actionmaps_path: Path | None = None, override: list | None = None) -> tuple[list, list]:
    """-> ([(bind text, taps)], notes). taps = 2 for double-tap binds."""
    binds, notes, _kinds = resolve_mode_binds(actionmaps_path, override)
    return [(b, t) for b, t, k in binds if k == "toggle"] or list(DEFAULT_BINDS), notes


def resolve_mode_binds(actionmaps_path: Path | None = None, override: list | None = None) -> tuple[list, list, dict]:
    """-> ([(bind text, taps, kind)], notes, kinds_by_bind). Mining binds that share a key with
    salvage (the default M on the Hyun) stay 'toggle' (the 3-step cycle), not a direct salvage jump."""
    notes = []
    sys.path.insert(0, str(HERE))
    import actionmaps as am
    import inputwatch
    path = actionmaps_path or inputwatch.find_actionmaps("")
    user = am.read_actionmaps(path) if path else {}
    notes.append(f"actionmaps: {path}" if path else "actionmaps.xml not found - using the game default (M)")
    eff = am.effective_keyboard(user, am.load_defaults())

    def collect(actions, kind_for):
        out = []
        if override and kind_for("x") == "toggle":
            return [(b, 1, "toggle") for b in override]
        for aid in actions:
            kind = kind_for(aid)
            if aid in eff and eff[aid].get("combo"):
                out.append(("kb1_" + eff[aid]["combo"], int(eff[aid].get("taps") or 1), kind))
            for s in user.get(aid, {}).get("js", []) + user.get(aid, {}).get("mo", []):
                text, _, mode = s.partition(" ")
                out.append((text, 2 if "double" in mode else 1, kind))
        return out

    def mine_kind(aid: str) -> str:
        return "toggle"

    def salv_kind(aid: str) -> str:
        return "salvage_set" if "set" in aid and "toggle" not in aid else "salvage_toggle"

    mine = collect(MINE_ACTIONS, mine_kind)
    if not mine and not override:
        mine = [(b, t, "toggle") for b, t in DEFAULT_BINDS]
    salv = collect(SALVAGE_ACTIONS, salv_kind)
    mine_texts = {b for b, t, k in mine}
    # a salvage bind that is the same key as mining is the shared cycle key, not a direct jump
    salv = [(b, t, k) for b, t, k in salv if b not in mine_texts]
    if salv:
        notes.append("salvage-mode binds (direct jump): " + ", ".join(f"{b} x{t}" if t > 1 else b for b, t, k in salv))

    def scan_kind(aid: str) -> str:
        return "scan_set" if "set" in aid and "toggle" not in aid else "scan_toggle"

    scan = collect(SCAN_ACTIONS, scan_kind)
    if not scan and not override:
        scan = [(b, t, "scan_toggle") for b, t in DEFAULT_SCAN_BINDS]
    def _empty(b: str) -> bool:
        # actionmaps "js2_ " / "kb1_ " means the bind was cleared
        return not b or not str(b).split("_", 1)[-1].strip().replace("+", "")

    def _ok(rows):
        return [(b, t, k) for b, t, k in rows if not _empty(b)]

    mine, salv, scan = _ok(mine), _ok(salv), _ok(scan)

    def exit_kind(aid: str) -> str:
        return "exit"

    exits = _ok(collect(EXIT_ACTIONS, exit_kind))

    # Same physical key may have a 1-tap action and a 2-tap action (SCAN vs mining on one HOTAS
    # button). Only drop a bind when the *text and tap count* are already taken. A salvage bind
    # that is the same key *and* taps as mining stays the shared cycle, not a direct jump.
    taken_pairs = {(b, t) for b, t, k in mine}
    salv = [(b, t, k) for b, t, k in salv if (b, t) not in taken_pairs]
    taken_pairs |= {(b, t) for b, t, k in salv}
    scan = [(b, t, k) for b, t, k in scan if (b, t) not in taken_pairs]
    taken_pairs |= {(b, t) for b, t, k in scan}
    # exit binds that are already a mine/salvage/scan key (same taps) are not also "exit"
    exits = [(b, t, k) for b, t, k in exits if (b, t) not in taken_pairs]
    if scan:
        notes.append("scan-mode binds: " + ", ".join(f"{b} x{t}" if t > 1 else b for b, t, k in scan))
    if exits:
        notes.append("mode-exit binds: " + ", ".join(sorted({b for b, t, k in exits})))

    seen, uniq = set(), []
    kinds = {}          # bind text -> kind for the *primary* (lowest taps) action; TapDispatch has the full map
    kinds_by_bind: dict = {}
    for b, t, k in mine + salv + scan + exits:
        if (b, t) in seen:
            continue
        seen.add((b, t))
        uniq.append((b, t, k))
        kinds_by_bind.setdefault(b, {})[t] = k
        kinds.setdefault(b, k)   # first (usually 1-tap if present, but mine is listed first at 2)
    # prefer a 1-tap kind as the default in kinds[] so a missed dispatcher still does the single tap
    for b, m in kinds_by_bind.items():
        kinds[b] = m[min(m)]
    return uniq, notes, kinds


class MineMode:
    """Follows the mining-mode key as a per-vehicle cycle. on is True only in mining (the MINE screen)."""

    def __init__(self, on_change=None, echo_s: float = 0.3, debounce_s: float = 0.25,
                 clock=time.monotonic, cycles=None):
        self.mode, self.on, self.why, self.src, self.seq = "normal", False, "", "", 0
        self.on_change, self.echo_s, self.debounce_s, self.clock = on_change, echo_s, debounce_s, clock
        self.echo_until = -1e9          # ignore watched presses until then (the dash is sending the key)
        self.last_phys = -1e9
        self.cycles = list(cycles) if cycles is not None else load_cycles()
        self.vehicle = ""
        self._cycle = list(DEFAULT_CYCLE)

    def snapshot(self) -> dict:
        return {"on": self.on, "mode": self.mode, "scan": self.mode == "scan",
                "why": self.why, "src": self.src, "seq": self.seq,
                "cycle": list(self._cycle), "vehicle": self.vehicle, "t": time.time()}

    def vehicle_name(self, *names) -> bool:
        """class_name and/or name from telemetry. Picks the cycle table; drops an unknown mode to normal."""
        veh = " ".join(str(n) for n in names if n).strip()
        new = cycle_for(veh, self.cycles)
        old = self._cycle
        self.vehicle = veh
        self._cycle = new
        # scan is not part of the per-vehicle mining cycle; only drop salvage (etc.) if the new ship lacks it
        if new != old and self.mode not in new and self.mode != "scan":
            return self._set_mode("normal", "changed ship", "telemetry")
        return False

    def _set_mode(self, mode: str, why: str, src: str) -> bool:
        if mode not in KNOWN_MODES:
            mode = "normal"
        on = (mode == "mining")
        changed = (mode != self.mode) or (on != self.on)
        self.seq += 1
        self.mode, self.on, self.why, self.src = mode, on, why, src
        log.info("operator mode %s (MINE layout %s, %s)", mode, "ON" if on else "OFF", why)
        if self.on_change:
            self.on_change(self.snapshot())
        return changed

    def _advance(self, why: str, src: str) -> bool:
        cur = self.mode if self.mode in self._cycle else "normal"
        i = self._cycle.index(cur) if cur in self._cycle else 0
        nxt = self._cycle[(i + 1) % len(self._cycle)]
        return self._set_mode(nxt, why, src)

    def press(self, bind: str, now: float | None = None, kind: str = "toggle") -> bool:
        """A watched (physical) mode-key press. -> True if the dash's notion changed."""
        now = self.clock() if now is None else now
        if now < self.echo_until:
            log.debug("mode key %s ignored: sent by the dash", bind)
            return False
        if now - self.last_phys < self.debounce_s:       # two binds of one press (e.g. ralt+m and m)
            return False
        self.last_phys = now
        return self._apply(kind, f"{kind} key {bind}", "key") or True

    def _apply(self, kind: str, why: str, src: str) -> bool:
        if kind in ("toggle", "cycle"):
            return self._advance(why, src)
        if kind == "salvage_set":
            return self._set_mode("salvage", why, src) or True
        if kind == "salvage_toggle" or kind == "salvage":
            nxt = "normal" if self.mode == "salvage" else "salvage"
            return self._set_mode(nxt, why, src) or True
        if kind == "scan_set":
            return self._set_mode("scan", why, src) or True
        if kind == "scan_toggle" or kind == "scan":
            nxt = "normal" if self.mode == "scan" else "scan"
            return self._set_mode(nxt, why, src) or True
        if kind == "exit" and self.mode != "normal":
            return self._set_mode("normal", why, src)
        return False

    def dash_begin(self, now: float | None = None):
        """The dash is about to send a mode key: its echo must not count as a press."""
        now = self.clock() if now is None else now
        self.echo_until = now + 10.0

    def dash_end(self, kind: str | None, ok: bool, label: str = "", now: float | None = None) -> bool:
        now = self.clock() if now is None else now
        self.echo_until = now + self.echo_s
        if not ok or not kind:
            return False
        return self._apply(kind, f"dash button {label}".strip(), "dash")

    def cycle(self, why: str = "dash long-press resync", src: str = "resync") -> bool:
        """Advance the dash's notion only (no game key). Long-press the mining button to resync."""
        return self._advance(why, src)

    def set(self, on: bool, why: str = "dash MINE layout", src: str = "manual") -> bool:
        """Set mining on/off directly (manual override). Off is always normal, not salvage."""
        want = "mining" if on else "normal"
        if want == self.mode:
            return False
        return self._set_mode(want, why, src)

    def seat(self, locomotion: str | None) -> bool:
        """Telemetry: leaving the seat resets to normal (SHIP), including from salvage or scan."""
        if not locomotion or self.mode == "normal":
            return False
        seated = bool(SEATED.search(locomotion)) and not UNSEATED.search(locomotion)
        if not seated:
            return self._set_mode("normal", "left the seat", "telemetry")
        return False


class MultiTap:
    """Turns raw press events into bind activations: a double-tap bind fires on its 2nd press within window_s."""

    def __init__(self, taps: dict, window_s: float = 0.4):
        self.taps, self.window_s, self.first = taps, window_s, {}

    def feed(self, bind: str, now: float) -> bool:
        n = self.taps.get(bind, 1)
        if n <= 1:
            return True
        t0 = self.first.get(bind)
        if t0 is not None and now - t0 <= self.window_s:
            self.first.pop(bind, None)
            return True
        self.first[bind] = now
        return False


class TapDispatch:
    """One physical bind can carry a 1-tap action and a 2-tap action (e.g. SCAN vs mining cycle on
    js2_rctrl+button22). If only a 1-tap kind exists, it fires immediately. If only a 2-tap kind
    exists, it fires on the second press (same as MultiTap). If both exist, the first press waits
    window_s; a second press in that window is the 2-tap kind, otherwise the 1-tap kind fires."""

    def __init__(self, actions: dict, window_s: float = 0.4):
        # actions[bind] = {taps: kind, ...}
        self.actions, self.window_s = actions, window_s
        self.pending: dict = {}   # bind -> first-press time

    def feed(self, bind: str, now: float) -> str | None:
        kinds = self.actions.get(bind) or {}
        if not kinds:
            return "toggle"
        has1, has2 = 1 in kinds, 2 in kinds
        if has1 and not has2:
            return kinds[1]
        t0 = self.pending.get(bind)
        if has2 and t0 is not None and now - t0 <= self.window_s:
            self.pending.pop(bind, None)
            return kinds[2]
        if has2:
            self.pending[bind] = now
            return None if has1 else None  # wait for 2nd tap (and for 1-tap, wait the window)
        return kinds[min(kinds)]

    def due(self, now: float) -> list:
        """-> [(bind, kind)] for 1-tap actions whose double-tap window expired without a 2nd press."""
        out = []
        for bind, t0 in list(self.pending.items()):
            if now - t0 <= self.window_s:
                continue
            self.pending.pop(bind, None)
            kinds = self.actions.get(bind) or {}
            if 1 in kinds:
                out.append((bind, kinds[1]))
        return out


def build(cfg: dict, source=None, actionmaps_path: Path | None = None):
    """-> (BindWatcher | None, MultiTap, notes) for mining-mode and unique salvage-mode binds."""
    import inputwatch
    path = actionmaps_path or inputwatch.find_actionmaps(cfg.get("actionmaps", ""))
    triples, notes, kinds = resolve_mode_binds(path, cfg.get("binds"))
    binds = [(t, taps) for t, taps, k in triples]
    parsed = []
    for t, _, _k in triples:
        b = inputwatch.parse_bind(t)
        if b is None:
            notes.append(f"{t}: can't watch this kind of input (axis/hat/gamepad)")
        else:
            parsed.append(b)
            b.kind_mode = kinds.get(t, "toggle")
    if source is None:
        try:
            source = inputwatch.WinInput()
        except Exception as e:
            notes.append(f"mining-mode watcher needs Windows ({e})")
            return None, MultiTap({}), notes
    if any(b.kind == "js" for b in parsed):
        try:
            sticks = source.joysticks()
        except Exception as e:
            sticks = []
            notes.append(f"joystick list failed: {e}")
        notes += inputwatch.map_joysticks(parsed, inputwatch.stick_products(path) if path else {}, sticks,
                                          cfg.get("joystick_ids") or {})
    usable = [b for b in parsed if b.kind != "js" or (b.joy_id is not None and 1 <= b.button <= 32)]
    notes.append("watching: " + (", ".join(b.describe() + (" x2" if dict(binds).get(b.text, 1) > 1 else "")
                                           for b in usable) or "nothing"))
    if not usable:
        return None, MultiTap({}), notes
    w = inputwatch.BindWatcher(source, usable, bool(cfg.get("require_game_focus", True)))
    w.kinds = {t: k for t, taps, k in triples if any(getattr(b, "text", None) == t for b in usable)}
    actions: dict = {}
    for t, taps, k in triples:
        if any(getattr(b, "text", None) == t for b in usable):
            actions.setdefault(t, {})[taps] = k
    w.tap_actions = actions
    return w, MultiTap({b: t for b, t in binds}), notes


async def watch(mm: MineMode, watcher, tap: MultiTap, hz: float = 40.0):
    import asyncio
    period = 1 / max(5.0, hz)
    kinds = getattr(watcher, "kinds", {}) or {}
    dispatch = TapDispatch(getattr(watcher, "tap_actions", None) or {b: {taps: kinds.get(b, "toggle")}
                          for b, taps in (tap.taps.items() if hasattr(tap, "taps") else [])})
    while True:
        try:
            now = mm.clock()
            for kind, bind in watcher.poll():
                if kind == "press":
                    # Prefer TapDispatch so a 1-tap SCAN and 2-tap mining share one HOTAS button.
                    if dispatch.actions.get(bind):
                        k = dispatch.feed(bind, now)
                        if k:
                            mm.press(bind, now, kind=k)
                    elif tap.feed(bind, now):
                        mm.press(bind, now, kind=kinds.get(bind, "toggle"))
            for bind, k in dispatch.due(now):
                mm.press(bind, now, kind=k)
        except Exception as e:
            log.warning("mining-mode watcher: %s", e)
            await asyncio.sleep(1)
        await asyncio.sleep(period)
