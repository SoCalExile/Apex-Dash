"""Read-only watcher for the Star Citizen ping bind (keyboard, mouse or joystick button).

Used by oreocr.py to read scan signatures only right after you ping, instead of all the time.

It only *looks* at input state, a few dozen times a second:
  * keyboard / mouse buttons: user32 GetAsyncKeyState (the same call any app can make; no hook,
    no injected input, nothing attached to the game)
  * joystick buttons: winmm joyGetPosEx (read-only, works while the game has focus)

Which inputs: your actionmaps.xml (the action v_invoke_ping, "Activate Ping (Hold & Release)"),
falling back to the game default (Tab) if the file can't be found. Joystick binds in actionmaps
are js1_/js2_ (Star Citizen's own numbering); each is matched to a Windows joystick ID by the
USB vendor/product id in the actionmaps <options Product="... {PIDVID-...}"> line, then by name,
then by order. Override with signature.trigger.joystick_ids, e.g. {"js2": 1}.

    python inputwatch.py            # show the resolved binds and the joysticks Windows sees
    python inputwatch.py --watch    # ... and print every press/release (Ctrl+C to stop)
"""
from __future__ import annotations

import logging
import re
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

HERE = Path(__file__).resolve().parent
log = logging.getLogger("inputwatch")

PING_ACTIONS = ["v_invoke_ping"]

# Star Citizen key names -> Windows virtual-key codes
VK = {"tab": 0x09, "backspace": 0x08, "enter": 0x0D, "space": 0x20, "capslock": 0x14, "esc": 0x1B,
      "lshift": 0xA0, "rshift": 0xA1, "lctrl": 0xA2, "rctrl": 0xA3, "lalt": 0xA4, "ralt": 0xA5,
      "pgup": 0x21, "pgdn": 0x22, "end": 0x23, "home": 0x24, "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28,
      "insert": 0x2D, "delete": 0x2E, "np_multiply": 0x6A, "np_add": 0x6B, "np_subtract": 0x6D, "np_period": 0x6E,
      "np_divide": 0x6F, "semicolon": 0xBA, "equals": 0xBB, "comma": 0xBC, "minus": 0xBD, "period": 0xBE,
      "slash": 0xBF, "grave": 0xC0, "lbracket": 0xDB, "backslash": 0xDC, "rbracket": 0xDD, "apostrophe": 0xDE,
      # mouse buttons (actionmaps mo1_mouse1..5)
      "mouse1": 0x01, "mouse2": 0x02, "mouse3": 0x04, "mouse4": 0x05, "mouse5": 0x06}
VK.update({str(i): 0x30 + i for i in range(10)})
VK.update({chr(ord("a") + i): 0x41 + i for i in range(26)})
VK.update({f"np_{i}": 0x60 + i for i in range(10)})
VK.update({f"f{i + 1}": 0x70 + i for i in range(24)})
MODS = {"lshift", "rshift", "lctrl", "rctrl", "lalt", "ralt"}

DEFAULT_ACTIONMAPS = [
    r"{drive}:\Program Files\Roberts Space Industries\StarCitizen\{ch}\user\client\0\Profiles\default\actionmaps.xml",
    r"{drive}:\Roberts Space Industries\StarCitizen\{ch}\user\client\0\Profiles\default\actionmaps.xml",
    r"{drive}:\StarCitizen\{ch}\user\client\0\Profiles\default\actionmaps.xml",
]


@dataclass
class Bind:
    """One input: kb (vk), mo (vk) or js (instance + button). mods = keyboard modifiers that must be held."""
    text: str
    kind: str
    vk: int = 0
    instance: int = 0
    button: int = 0
    mods: list = field(default_factory=list)
    joy_id: int | None = None      # Windows (winmm) joystick ID, for js binds

    def describe(self) -> str:
        if self.kind == "js":
            where = f"Windows joystick #{self.joy_id}" if self.joy_id is not None else "joystick NOT FOUND"
            return f"{self.text} ({where})"
        return self.text


def parse_bind(text: str) -> Bind | None:
    """'kb1_tab', 'kb1_lalt+p', 'js2_button21', 'js1_rctrl+button4', 'mo1_mouse4' -> Bind (None if unsupported)."""
    m = re.match(r"^(kb|js|mo)(\d+)_(.+)$", text.strip().lower())
    if not m:
        return None
    dev, inst, rest = m.group(1), int(m.group(2)), m.group(3).strip()
    parts = [p for p in rest.split("+") if p]
    mods = [p for p in parts if p in MODS]
    main = [p for p in parts if p not in MODS]
    if not main and mods:                    # a modifier on its own
        main, mods = [mods[-1]], mods[:-1]
    if len(main) != 1:
        return None
    key = main[0]
    mvk = [VK[x] for x in mods]
    if dev == "js":
        b = re.fullmatch(r"button(\d+)", key)
        return Bind(text, "js", instance=inst, button=int(b.group(1)), mods=mvk) if b else None   # axes/hats: not supported
    if key not in VK:
        return None
    return Bind(text, "mo" if dev == "mo" else "kb", vk=VK[key], mods=mvk)


def find_actionmaps(cfg_path: str = "") -> Path | None:
    if cfg_path:
        p = Path(cfg_path)
        return p if p.is_file() else None
    try:
        import scpaths
        for d, _how in scpaths.discover_channel_dirs(scpaths.read_saved_dir()):
            p = d / "user" / "client" / "0" / "Profiles" / "default" / "actionmaps.xml"
            if p.is_file():
                return p
    except Exception:
        pass
    for ch in ("LIVE", "PTU", "HOTFIX", "EPTU", "TECH-PREVIEW"):
        for pat in DEFAULT_ACTIONMAPS:
            for drive in "CDEFGH":
                p = Path(pat.format(drive=drive, ch=ch))
                try:
                    if p.is_file():
                        return p
                except OSError:
                    pass
    return None


def stick_products(path: Path) -> dict[int, dict]:
    """actionmaps <options type="joystick" instance="2" Product=" VKBsim Gladiator EVO R {0200231D-...}">
    -> {2: {"name": "VKBsim Gladiator EVO R", "vid": 0x231D, "pid": 0x0200}}"""
    import xml.etree.ElementTree as ET
    out = {}
    try:
        root = ET.parse(path).getroot()
    except Exception:
        return out
    for o in root.iter("options"):
        if (o.get("type") or "").lower() != "joystick":
            continue
        prod = o.get("Product") or ""
        g = re.search(r"\{([0-9A-Fa-f]{8})-", prod)
        name = re.sub(r"\s*\{.*$", "", prod).strip()
        d = {"name": name}
        if g:
            v = int(g.group(1), 16)
            d["pid"], d["vid"] = v >> 16, v & 0xFFFF      # DirectInput product GUID: PIDVID-0000-...
        try:
            out[int(o.get("instance"))] = d
        except (TypeError, ValueError):
            pass
    return out


def resolve_binds(tcfg: dict, actionmaps_path: Path | None = None) -> tuple[list[str], dict[int, dict], list[str]]:
    """-> (bind strings, joystick products per SC instance, notes). Override list wins; else the actionmaps
    file's binds for the ping action (keyboard default from sc_defaults if not rebound)."""
    notes = []
    if tcfg.get("binds"):
        return list(tcfg["binds"]), {}, ["binds from ore_config.json signature.trigger.binds"]
    sys.path.insert(0, str(HERE))
    import actionmaps as am
    defaults = am.load_defaults()
    actions = tcfg.get("actions") or PING_ACTIONS
    path = actionmaps_path or find_actionmaps(tcfg.get("actionmaps", ""))
    user = am.read_actionmaps(path) if path else {}
    notes.append(f"actionmaps: {path}" if path else "actionmaps.xml not found - using the game default keyboard bind only "
                 "(set signature.trigger.actionmaps to its path)")
    eff = am.effective_keyboard(user, defaults)
    binds = []
    for aid in actions:
        if aid in eff:
            binds.append("kb1_" + eff[aid]["combo"])
        for s in user.get(aid, {}).get("js", []) + user.get(aid, {}).get("mo", []):
            binds.append(s.split(" ")[0])
    return list(dict.fromkeys(binds)), (stick_products(path) if path else {}), notes


# --------------------------------------------------------------------------- input sources
class WinInput:
    """Windows input state, read-only."""

    def __init__(self):
        import ctypes
        from ctypes import wintypes
        self.ct = ctypes
        self.user32 = ctypes.WinDLL("user32")
        self.winmm = ctypes.WinDLL("winmm")
        self.user32.GetAsyncKeyState.restype = ctypes.c_short

        class JOYINFOEX(ctypes.Structure):
            _fields_ = [(n, wintypes.DWORD) for n in ("dwSize", "dwFlags", "dwXpos", "dwYpos", "dwZpos", "dwRpos",
                                                       "dwUpos", "dwVpos", "dwButtons", "dwButtonNumber", "dwPOV",
                                                       "dwReserved1", "dwReserved2")]

        class JOYCAPSW(ctypes.Structure):
            _fields_ = [("wMid", wintypes.WORD), ("wPid", wintypes.WORD), ("szPname", wintypes.WCHAR * 32)] + \
                       [(n, wintypes.UINT) for n in ("wXmin", "wXmax", "wYmin", "wYmax", "wZmin", "wZmax", "wNumButtons",
                                                      "wPeriodMin", "wPeriodMax", "wRmin", "wRmax", "wUmin", "wUmax",
                                                      "wVmin", "wVmax", "wCaps", "wMaxAxes", "wNumAxes", "wMaxButtons")] + \
                       [("szRegKey", wintypes.WCHAR * 32), ("szOEMVxD", wintypes.WCHAR * 260)]
        self.JOYINFOEX, self.JOYCAPSW = JOYINFOEX, JOYCAPSW

    def key_down(self, vk: int) -> bool:
        return bool(self.user32.GetAsyncKeyState(vk) & 0x8000)

    def joy_buttons(self, joy_id: int) -> int | None:
        ji = self.JOYINFOEX()
        ji.dwSize = self.ct.sizeof(ji)
        ji.dwFlags = 0x80          # JOY_RETURNBUTTONS
        return ji.dwButtons if self.winmm.joyGetPosEx(joy_id, self.ct.byref(ji)) == 0 else None

    def joysticks(self) -> list[dict]:
        out = []
        n = self.winmm.joyGetNumDevs()
        for i in range(min(n, 16)):
            if self.joy_buttons(i) is None:           # not connected
                continue
            caps = self.JOYCAPSW()
            if self.winmm.joyGetDevCapsW(i, self.ct.byref(caps), self.ct.sizeof(caps)) != 0:
                continue
            out.append({"id": i, "name": caps.szPname, "vid": caps.wMid, "pid": caps.wPid, "buttons": caps.wNumButtons})
        return out

    def game_focused(self) -> bool:
        h = self.user32.GetForegroundWindow()
        buf = self.ct.create_unicode_buffer(256)
        self.user32.GetWindowTextW(h, buf, 256)
        return "star citizen" in buf.value.lower()


class FakeInput:
    """For tests: set .keys (vk set), .joy ({joy_id: bitmask}), .sticks, .focused."""

    def __init__(self, sticks=None):
        self.keys: set[int] = set()
        self.joy: dict[int, int] = {}
        self.sticks = sticks or []
        self.focused = True

    def key_down(self, vk):
        return vk in self.keys

    def joy_buttons(self, joy_id):
        return self.joy.get(joy_id) if any(s["id"] == joy_id for s in self.sticks) else None

    def joysticks(self):
        return list(self.sticks)

    def game_focused(self):
        return self.focused


def map_joysticks(binds: list[Bind], products: dict[int, dict], sticks: list[dict], override: dict) -> list[str]:
    """Give each js bind a Windows joystick ID. -> notes."""
    notes = []
    for b in binds:
        if b.kind != "js":
            continue
        ov = override.get(f"js{b.instance}", override.get(str(b.instance)))
        if ov is not None:
            b.joy_id = int(ov)
            notes.append(f"js{b.instance} -> Windows joystick #{b.joy_id} (ore_config.json override)")
            continue
        prod = products.get(b.instance, {})
        hit = None
        if "vid" in prod:
            same = [s for s in sticks if s["vid"] == prod["vid"] and s["pid"] == prod["pid"]]
            if same:
                hit, how = same[0], f"USB id {prod['vid']:04X}:{prod['pid']:04X}"
        if hit is None and prod.get("name"):
            nm = re.sub(r"[^a-z0-9]", "", prod["name"].lower())
            same = [s for s in sticks if nm and (nm in re.sub(r"[^a-z0-9]", "", s["name"].lower())
                                                 or re.sub(r"[^a-z0-9]", "", s["name"].lower()) in nm)]
            if same:
                hit, how = same[0], "name"
        if hit is None and 0 < b.instance <= len(sticks):
            hit, how = sticks[b.instance - 1], "order (no USB id/name match - check, or set joystick_ids)"
        if hit is None:
            notes.append(f"js{b.instance} ({prod.get('name', '?')}) not found among Windows joysticks {[s['name'] for s in sticks]}")
            continue
        b.joy_id = hit["id"]
        notes.append(f"js{b.instance} {prod.get('name', '')} -> Windows joystick #{hit['id']} '{hit['name']}' by {how}")
        if b.button > 32:
            notes.append(f"{b.text}: Windows joystick API reports buttons 1-32 only - this one can't be watched")
    return notes


class BindWatcher:
    """Edge detector over a set of binds. poll() -> list of ("press"|"release", bind_text)."""

    def __init__(self, source, binds: list[Bind], require_focus: bool = True):
        self.src, self.binds, self.require_focus = source, binds, require_focus
        self.down = {b.text: False for b in binds}

    def _is_down(self, b: Bind, joy_cache: dict) -> bool:
        if any(not self.src.key_down(m) for m in b.mods):
            return False
        if b.kind in ("kb", "mo"):
            return self.src.key_down(b.vk)
        if b.joy_id is None or not (1 <= b.button <= 32):
            return False
        if b.joy_id not in joy_cache:
            joy_cache[b.joy_id] = self.src.joy_buttons(b.joy_id)
        mask = joy_cache[b.joy_id]
        return bool(mask is not None and mask & (1 << (b.button - 1)))

    @staticmethod
    def _same_key(a: Bind, b: Bind) -> bool:
        if a.kind != b.kind:
            return False
        if a.kind == "js":
            return a.joy_id == b.joy_id and a.button == b.button
        return a.vk == b.vk

    def poll(self) -> list[tuple[str, str]]:
        ev, joy_cache = [], {}
        focused = (not self.require_focus) or self.src.game_focused()
        raw = {b.text: focused and self._is_down(b, joy_cache) for b in self.binds}
        # A looser bind (e.g. js2_button22) also looks "down" while a stricter chord on the same
        # key is held (js2_rctrl+button22). The more specific bind wins so SCAN/mining on a
        # modified HOTAS button is not also treated as the unmodified exit bind.
        down = dict(raw)
        for b in self.binds:
            if not raw[b.text]:
                continue
            bmods = set(b.mods)
            for o in self.binds:
                if o.text == b.text or not raw[o.text] or not self._same_key(b, o):
                    continue
                if bmods < set(o.mods):
                    down[b.text] = False
                    break
        for b in self.binds:
            d = down[b.text]
            if d != self.down[b.text]:
                # a release while the game lost focus still counts (you alt-tabbed while holding)
                if not d and self.down[b.text]:
                    ev.append(("release", b.text))
                elif d:
                    ev.append(("press", b.text))
                self.down[b.text] = d
        return ev


def build_watcher(tcfg: dict, source=None, actionmaps_path: Path | None = None) -> tuple[BindWatcher | None, list[str]]:
    """-> (watcher or None if nothing can be watched, notes for the log)."""
    texts, products, notes = resolve_binds(tcfg, actionmaps_path)
    binds = []
    for t in texts:
        b = parse_bind(t)
        if b is None:
            notes.append(f"{t}: can't watch this kind of input (axis/hat/gamepad)")
        else:
            binds.append(b)
    if source is None:
        try:
            source = WinInput()
        except Exception as e:
            notes.append(f"input watcher needs Windows ({e})")
            return None, notes
    if any(b.kind == "js" for b in binds):
        try:
            sticks = source.joysticks()
        except Exception as e:
            sticks = []
            notes.append(f"joystick list failed: {e}")
        notes += map_joysticks(binds, products, sticks, tcfg.get("joystick_ids") or {})
    usable = [b for b in binds if b.kind != "js" or (b.joy_id is not None and 1 <= b.button <= 32)]
    notes.append("watching: " + (", ".join(b.describe() for b in usable) or "nothing"))
    if not usable:
        return None, notes
    return BindWatcher(source, usable, bool(tcfg.get("require_game_focus", True))), notes


def main(argv=None):
    import argparse
    import json
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--actionmaps", help="actionmaps.xml path (default: the Star Citizen install)")
    ap.add_argument("--watch", action="store_true", help="print presses/releases until Ctrl+C")
    a = ap.parse_args(argv)
    sys.path.insert(0, str(HERE))
    import oreocr
    tcfg = dict(oreocr.load_config(None)["signature"].get("trigger", {}))
    if a.actionmaps:
        tcfg["actionmaps"] = a.actionmaps
    src = None
    try:
        src = WinInput()
        print("Windows joysticks:", json.dumps(src.joysticks(), indent=1))
    except Exception as e:
        print(f"(not on Windows: {e})")
    try:
        am = Path(tcfg["actionmaps"]) if tcfg.get("actionmaps") else None
        binds, products, rnotes = resolve_binds(tcfg, am)
        print("ping binds:", ", ".join(binds) or "none")
        for inst, prod in sorted(products.items()):
            print(f"  js{inst}: {prod}")
        for n in rnotes:
            print("  " + n)
    except Exception as e:
        print(f"could not read the binds: {e}")
    w, notes = build_watcher(tcfg, src)
    print("\n".join(notes))
    if a.watch and w:
        tcfg["require_game_focus"] = False
        w.require_focus = False
        print("press your ping bind (Ctrl+C to stop) ...")
        while True:
            for e in w.poll():
                print(time.strftime("%H:%M:%S"), *e)
            time.sleep(0.02)


if __name__ == "__main__":
    main()
