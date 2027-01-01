"""Optional keypress fallback for builds without TriggerGameAction.

Presses keys on THIS PC with Windows SendInput (scan codes, which Star Citizen
reads), using the binds in keybinds.json. Off by default. Only bind names
listed in keybinds.json can be pressed; the tablet can never send arbitrary keys.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
from pathlib import Path

log = logging.getLogger("sc-dash.keys")

# Set-1 scan codes; (code, extended)
_SC = {
    "esc": (0x01, False), "1": (0x02, False), "2": (0x03, False), "3": (0x04, False), "4": (0x05, False),
    "5": (0x06, False), "6": (0x07, False), "7": (0x08, False), "8": (0x09, False), "9": (0x0A, False),
    "0": (0x0B, False), "minus": (0x0C, False), "equals": (0x0D, False), "backspace": (0x0E, False),
    "tab": (0x0F, False), "q": (0x10, False), "w": (0x11, False), "e": (0x12, False), "r": (0x13, False),
    "t": (0x14, False), "y": (0x15, False), "u": (0x16, False), "i": (0x17, False), "o": (0x18, False),
    "p": (0x19, False), "lbracket": (0x1A, False), "rbracket": (0x1B, False), "enter": (0x1C, False),
    "lctrl": (0x1D, False), "a": (0x1E, False), "s": (0x1F, False), "d": (0x20, False), "f": (0x21, False),
    "g": (0x22, False), "h": (0x23, False), "j": (0x24, False), "k": (0x25, False), "l": (0x26, False),
    "semicolon": (0x27, False), "apostrophe": (0x28, False), "grave": (0x29, False), "lshift": (0x2A, False),
    "backslash": (0x2B, False), "z": (0x2C, False), "x": (0x2D, False), "c": (0x2E, False), "v": (0x2F, False),
    "b": (0x30, False), "n": (0x31, False), "m": (0x32, False), "comma": (0x33, False), "period": (0x34, False),
    "slash": (0x35, False), "rshift": (0x36, False), "np_multiply": (0x37, False), "lalt": (0x38, False),
    "space": (0x39, False), "capslock": (0x3A, False),
    "f1": (0x3B, False), "f2": (0x3C, False), "f3": (0x3D, False), "f4": (0x3E, False), "f5": (0x3F, False),
    "f6": (0x40, False), "f7": (0x41, False), "f8": (0x42, False), "f9": (0x43, False), "f10": (0x44, False),
    "f11": (0x57, False), "f12": (0x58, False),
    "np_7": (0x47, False), "np_8": (0x48, False), "np_9": (0x49, False), "np_subtract": (0x4A, False),
    "np_4": (0x4B, False), "np_5": (0x4C, False), "np_6": (0x4D, False), "np_add": (0x4E, False),
    "np_1": (0x4F, False), "np_2": (0x50, False), "np_3": (0x51, False), "np_0": (0x52, False),
    "np_period": (0x53, False), "np_enter": (0x1C, True), "np_divide": (0x35, True),
    "rctrl": (0x1D, True), "ralt": (0x38, True),
    "home": (0x47, True), "up": (0x48, True), "pgup": (0x49, True), "left": (0x4B, True), "right": (0x4D, True),
    "end": (0x4F, True), "down": (0x50, True), "pgdn": (0x51, True), "insert": (0x52, True), "delete": (0x53, True),
}
_ALIAS = {"alt": "lalt", "ctrl": "lctrl", "shift": "lshift", "control": "lctrl", "escape": "esc",
          "return": "enter", "pageup": "pgup", "pagedown": "pgdn", "del": "delete", "ins": "insert",
          "left_alt": "lalt", "right_alt": "ralt", "left_ctrl": "lctrl", "right_ctrl": "rctrl",
          "left_shift": "lshift", "right_shift": "rshift"}
_MODS = {"lalt", "ralt", "lctrl", "rctrl", "lshift", "rshift"}


_WHEEL = {"mwheel_up": 120, "mwheel_down": -120}


def parse_combo(text: str) -> list[str]:
    parts = [p.strip().lower() for p in str(text).replace(" ", "").split("+") if p.strip()]
    keys = [_ALIAS.get(p, p) for p in parts]
    for k in keys:
        if k not in _SC and k not in _WHEEL:
            raise ValueError(f"unknown key '{k}' in '{text}'")
    if not keys:
        raise ValueError(f"empty key combo '{text}'")
    return keys


class _Win:
    """Thin ctypes wrapper around SendInput + foreground process check."""

    def __init__(self):
        import ctypes
        from ctypes import wintypes
        self.ct, self.wt = ctypes, wintypes
        u32, k32 = ctypes.WinDLL("user32", use_last_error=True), ctypes.WinDLL("kernel32")
        ULONG_PTR = ctypes.c_size_t

        class KEYBDINPUT(ctypes.Structure):
            _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                        ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]

        class MOUSEINPUT(ctypes.Structure):
            _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                        ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]

        class _U(ctypes.Union):
            _fields_ = [("ki", KEYBDINPUT), ("mi", MOUSEINPUT)]

        class INPUT(ctypes.Structure):
            _anonymous_ = ("u",)
            _fields_ = [("type", wintypes.DWORD), ("u", _U)]

        self.INPUT, self.KEYBDINPUT = INPUT, KEYBDINPUT
        u32.SendInput.argtypes = (wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
        u32.SendInput.restype = wintypes.UINT
        u32.GetForegroundWindow.restype = wintypes.HWND
        u32.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.QueryFullProcessImageNameW.argtypes = (wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                                    ctypes.POINTER(wintypes.DWORD))
        k32.CloseHandle.argtypes = (wintypes.HANDLE,)
        self.u32, self.k32 = u32, k32

    def wheel(self, delta: int):
        inp = self.INPUT(type=0)
        inp.mi.mouseData = delta & 0xFFFFFFFF
        inp.mi.dwFlags = 0x0800                      # MOUSEEVENTF_WHEEL
        if self.u32.SendInput(1, self.ct.byref(inp), self.ct.sizeof(self.INPUT)) != 1:
            raise OSError(f"SendInput (wheel) failed (error {self.ct.get_last_error()})")

    def key(self, name: str, up: bool):
        if name in _WHEEL:
            if not up:
                self.wheel(_WHEEL[name])
            return
        code, ext = _SC[name]
        flags = 0x0008 | (0x0002 if up else 0) | (0x0001 if ext else 0)  # SCANCODE | KEYUP | EXTENDED
        inp = self.INPUT(type=1, ki=self.KEYBDINPUT(wVk=0, wScan=code, dwFlags=flags, time=0, dwExtraInfo=0))
        if self.u32.SendInput(1, self.ct.byref(inp), self.ct.sizeof(self.INPUT)) != 1:
            raise OSError(f"SendInput failed (error {self.ct.get_last_error()})")

    def type_unicode(self, text: str):
        """Type text as Unicode characters (KEYEVENTF_UNICODE), independent of keyboard layout."""
        events = []
        for ch in text:
            raw = ch.encode("utf-16-le")
            for i in range(0, len(raw), 2):
                code = raw[i] | (raw[i + 1] << 8)
                for up in (False, True):
                    events.append(self.INPUT(type=1, ki=self.KEYBDINPUT(
                        wVk=0, wScan=code, dwFlags=0x0004 | (0x0002 if up else 0), time=0, dwExtraInfo=0)))
        arr = (self.INPUT * len(events))(*events)
        if self.u32.SendInput(len(events), arr, self.ct.sizeof(self.INPUT)) != len(events):
            raise OSError(f"SendInput (unicode) failed (error {self.ct.get_last_error()})")

    def cursor_pos(self) -> tuple[int, int] | None:
        pt = self.wt.POINT()
        if not self.u32.GetCursorPos(self.ct.byref(pt)):
            return None
        return int(pt.x), int(pt.y)

    def set_cursor(self, x: int, y: int) -> None:
        self.u32.SetCursorPos(int(x), int(y))

    def _exe_of_hwnd(self, hwnd) -> str | None:
        if not hwnd:
            return None
        pid = self.wt.DWORD()
        self.u32.GetWindowThreadProcessId(hwnd, self.ct.byref(pid))
        h = self.k32.OpenProcess(0x1000, False, pid.value)
        if not h:
            return None
        try:
            buf = self.ct.create_unicode_buffer(512)
            size = self.wt.DWORD(512)
            if self.k32.QueryFullProcessImageNameW(h, 0, buf, self.ct.byref(size)):
                return buf.value.replace("/", "\\").rsplit("\\", 1)[-1]
        finally:
            self.k32.CloseHandle(h)
        return None

    def window_exe_at(self, x: int, y: int) -> str | None:
        pt = self.wt.POINT(int(x), int(y))
        hwnd = self.u32.WindowFromPoint(pt)
        if not hwnd:
            return None
        root = self.u32.GetAncestor(hwnd, 2)  # GA_ROOT
        return self._exe_of_hwnd(root or hwnd)

    def game_window_rect(self, process: str) -> tuple[int, int, int, int] | None:
        """Screen rect of the largest visible top-level window of the game process."""
        best = None
        best_area = -1
        found = []

        @self.ct.WINFUNCTYPE(self.wt.BOOL, self.wt.HWND, self.wt.LPARAM)
        def cb(hwnd, _lp):
            if self.u32.IsWindowVisible(hwnd):
                exe = self._exe_of_hwnd(hwnd)
                if exe and exe.lower() == process.lower():
                    r = self.wt.RECT()
                    self.u32.GetWindowRect(hwnd, self.ct.byref(r))
                    found.append((int(r.left), int(r.top), int(r.right), int(r.bottom)))
            return True

        self.u32.EnumWindows(cb, 0)
        for rect in found:
            area = max(0, rect[2] - rect[0]) * max(0, rect[3] - rect[1])
            if area > best_area:
                best, best_area = rect, area
        return best

    def foreground_exe(self) -> str | None:
        hwnd = self.u32.GetForegroundWindow()
        if not hwnd:
            return None
        pid = self.wt.DWORD()
        self.u32.GetWindowThreadProcessId(hwnd, self.ct.byref(pid))
        h = self.k32.OpenProcess(0x1000, False, pid.value)
        if not h:
            return None
        try:
            buf = self.ct.create_unicode_buffer(32768)
            size = self.wt.DWORD(len(buf))
            if self.k32.QueryFullProcessImageNameW(h, 0, buf, self.ct.byref(size)):
                return os.path.basename(buf.value)
        finally:
            self.k32.CloseHandle(h)
        return None


class KeySender:
    def __init__(self, path: Path, force_enable: bool = False, force_dry_run: bool = False):
        self.path = path
        self.cfg = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        self.enabled = bool(self.cfg.get("enabled", False)) or force_enable
        self.dry_run = bool(self.cfg.get("dry_run", False)) or force_dry_run
        self.require_focus = bool(self.cfg.get("require_game_focus", True))
        self.process = str(self.cfg.get("game_process", "StarCitizen.exe"))
        # what to do when the Dash (not the game) holds focus at press time: "dash" = hand focus back to the
        # game first, "always" = take it from any window, "off" = just refuse,
        # "auto" (default) = "off" while the native never-activating Edge window is connected, else "dash"
        self.refocus = str(self.cfg.get("refocus_game", "auto")).lower()
        self.native_dash = 0         # connected native (nativedash.py) windows; set by the bridge
        self.focus = None            # focusguard.FocusGuard, set by the bridge on Windows
        self.tap_ms = float(self.cfg.get("tap_ms", 60))
        self.hold_ms = float(self.cfg.get("hold_ms", 800))
        self.binds: dict[str, dict] = {}
        self.problems: list[str] = []
        for name, b in (self.cfg.get("binds") or {}).items():
            if name.startswith("_") or not isinstance(b, dict) or not b.get("keys"):
                continue
            try:
                keys = parse_combo(b["keys"])
            except ValueError as e:
                self.problems.append(f"{name}: {e}")
                continue
            self.binds[name] = {"keys": keys, "label": b["keys"], "hold": bool(b.get("hold")),
                                "taps": max(1, min(3, int(b.get("taps") or 1))),
                                "verified": bool(b.get("verified", False))}
        self._win = None
        self.platform_ok = os.name == "nt"
        if self.enabled and not self.platform_ok and not self.dry_run:
            self.problems.append("keypress fallback only works on Windows")
        self._lock = asyncio.Lock()

    @property
    def active(self) -> bool:
        return self.enabled and (self.platform_ok or self.dry_run)

    def effective_refocus(self) -> str:
        if self.refocus == "auto":
            return "off" if self.native_dash > 0 else "dash"
        return self.refocus

    def describe(self) -> dict:
        """Sent to the dashboard: which bind names can be pressed."""
        if not self.active:
            return {}
        return {n: {"keys": b["label"], "hold": b["hold"], "taps": b["taps"], "verified": b["verified"]}
                for n, b in self.binds.items()}

    def set_binds(self, binds: dict):
        """Replace binds at runtime (from actionmaps sync). binds: name -> {keys, hold, taps, verified}"""
        new = {}
        for name, b in binds.items():
            if not b.get("keys"):
                continue
            try:
                new[name] = {"keys": parse_combo(b["keys"]), "label": b["keys"], "hold": bool(b.get("hold")),
                             "taps": max(1, min(3, int(b.get("taps") or 1))), "verified": bool(b.get("verified"))}
            except ValueError as e:
                log.warning("bind %s skipped: %s", name, e)
        self.binds = new

    def status_text(self) -> str:
        if not self.enabled:
            return "off (enable in keybinds.json or start with --keybinds)"
        mode = "DRY RUN (logs only)" if self.dry_run else "ON - keys go to the focused window"
        foc = f", only while {self.process} is focused" if self.require_focus and not self.dry_run else ""
        extra = f"; problems: {'; '.join(self.problems)}" if self.problems else ""
        return f"{mode}{foc}; {len(self.binds)} binds{extra}"

    async def press(self, name: str, times: int = 1, tap_ms: float | None = None) -> tuple[bool, str]:
        """Press a named bind; times>1 repeats it (mining power slider steps)."""
        times = max(1, min(60, int(times or 1)))
        if times > 1:
            last = (True, "")
            for i in range(times):
                last = await self.press(name, 1)
                if not last[0]:
                    return False, f"stopped after {i} of {times}: {last[1]}"
                await asyncio.sleep(0.04)
            return True, f"{last[1]} x{times}"
        if not self.active:
            return False, "keypress fallback is off"
        b = self.binds.get(name)
        if not b:
            return False, f"no key bound for '{name}' in keybinds.json"
        tap = self.tap_ms if tap_ms is None else float(tap_ms)
        dur = (self.hold_ms if b["hold"] else tap) / 1000.0
        desc = f"{'hold' if b['hold'] else 'tap'} {b['label']}" + (f" x{b['taps']}" if b["taps"] > 1 else "")
        if self.dry_run:
            log.info("[dry-run] would %s for %s", desc, name)
            return True, f"dry-run: {desc}"
        if self._win is None:
            self._win = _Win()
        if self.require_focus:
            fg = await asyncio.to_thread(self._win.foreground_exe)
            if (fg or "").lower() != self.process.lower() and self.focus is not None and self.effective_refocus() != "off":
                # tapping the Dash moved focus to it: give it back to the game before sending anything
                ok, why = await asyncio.to_thread(self.focus.ensure_game, self.effective_refocus())
                fg = await asyncio.to_thread(self._win.foreground_exe)
                log.info("focus restore before %s: %s", name, why)
            if (fg or "").lower() != self.process.lower():
                return False, f"not sent: {self.process} is not the focused window (focused: {fg or 'unknown'})"
        keys = b["keys"]
        mods = [k for k in keys[:-1]]
        main = keys[-1]
        wheel = main in _WHEEL
        saved_cursor = None
        parked = False
        if wheel and self.platform_ok:
            # Wheel events go to the window under the cursor, not the focused window.
            # A tap on the Dash (Xeneon Edge, or a tablet) can leave the cursor off the game.
            ok_park, why_park, saved_cursor = await asyncio.to_thread(self._park_cursor_over_game)
            if not ok_park:
                return False, why_park
            parked = True
        async with self._lock:
            if self.require_focus:      # last look right before key-down: never type into the Dash
                fg2 = await asyncio.to_thread(self._win.foreground_exe)
                if (fg2 or "").lower() != self.process.lower():
                    return False, f"not sent: focus moved to {fg2 or 'another window'} just before the key"
            try:
                for k in mods:
                    self._win.key(k, False)
                if mods:                # let SC's per-frame input loop see the modifier held (e.g. lalt+h / ralt+h)
                    await asyncio.sleep(0.035)
                for i in range(b["taps"]):
                    if i:
                        await asyncio.sleep(0.08)
                    self._win.key(main, False)
                    await asyncio.sleep(dur)
                    self._win.key(main, True)
                if mods:
                    await asyncio.sleep(0.025)
                for k in reversed(mods):
                    self._win.key(k, True)
            except Exception as e:
                for k in [main, *mods]:  # never leave a key stuck down
                    try:
                        self._win.key(k, True)
                    except Exception:
                        pass
                return False, f"keypress failed: {e}"
            finally:
                if parked and saved_cursor is not None and self._win is not None:
                    try:
                        self._win.set_cursor(*saved_cursor)
                    except Exception:
                        pass
        log.info("pressed %s for %s", desc, name)
        return True, f"key: {desc}"

    def _park_cursor_over_game(self) -> tuple[bool, str, tuple[int, int] | None]:
        """Move the cursor onto the game window so a wheel notch reaches Star Citizen."""
        if self._win is None:
            self._win = _Win()
        saved = self._win.cursor_pos()
        rect = self._win.game_window_rect(self.process)
        if not rect:
            return False, f"not sent: {self.process} window not found, so the mouse wheel cannot reach the game", saved
        left, top, right, bottom = rect
        if right - left < 40 or bottom - top < 40:
            return False, f"not sent: {self.process} window is too small for the mouse wheel", saved
        candidates = [
            ((left + right) // 2, (top + bottom) // 2),
            (left + (right - left) // 3, top + (bottom - top) // 3),
            (left + 2 * (right - left) // 3, top + (bottom - top) // 3),
            ((left + right) // 2, top + (bottom - top) // 3),
        ]
        for x, y in candidates:
            self._win.set_cursor(x, y)
            under = self._win.window_exe_at(x, y)
            if (under or "").lower() == self.process.lower():
                return True, "cursor over game", saved
        if saved is not None:
            self._win.set_cursor(*saved)
        return False, "not sent: the mouse wheel would not land on Star Citizen (another window is over the game)", saved


_chat_clip_lock: "asyncio.Lock | None" = None


def chat_clip_lock() -> asyncio.Lock:
    """One lock for every clipboard-paste chat line (emotes and /showlocation), so an emote and a
    POS FIX can never overwrite each other's clipboard text mid-paste."""
    global _chat_clip_lock
    if _chat_clip_lock is None:
        _chat_clip_lock = asyncio.Lock()
    return _chat_clip_lock


EMOTE_KEEP_S = 0.4            # leave the emote on the clipboard briefly after Enter before restoring


async def send_chat_command(keys: "KeySender | None", cmd, sleep=None, *, clip_read=None, clip_write=None,
                           vg=None, keep_s: float = EMOTE_KEEP_S) -> tuple[bool, str]:
    """Send a Star Citizen emote into the in-game chat by PASTE: put '/<cmd>' on the clipboard, then
    Enter (open chat), Ctrl+V, Enter - via the shared paste_chat_line helper. Never typed letter by
    letter: if chat fails to open, the only keys the ship can see are Enter, LCtrl and V, never
    N (gear) / I (engines) / O (shields). The previous clipboard text is restored afterwards.

    Only allowlisted emote commands are accepted, and nothing is sent unless StarCitizen.exe is focused.
    Dry-run mode records the steps and sends nothing.
    """
    import dashmodel as dm
    sleep = sleep or asyncio.sleep
    name = str(cmd or "").strip().lower().lstrip("/")
    if name not in dm.EMOTE_COMMANDS:
        return False, f"unknown emote {str(cmd)[:40]!r}"
    text = "/" + name
    if keys is None:
        return False, "key sender unavailable"
    if keys.dry_run:
        log.info("[dry-run] would emote %s: paste (Enter, Ctrl+V, Enter)", text)
        return True, f"dry-run: emote {text} (pasted)"
    if not keys.platform_ok:
        return False, "emotes only work on Windows"
    if clip_read is None or clip_write is None:
        import verseguide as vgm
        clip_read = clip_read or vgm.read_clipboard_text
        clip_write = clip_write or vgm.write_clipboard_text
    ok, fg = await game_focused(keys)          # cheap check before touching the clipboard
    if not ok:
        return False, f"not sent: {keys.process} is not the focused window (focused: {fg or 'unknown'})"

    async with chat_clip_lock():
        saved = await asyncio.to_thread(clip_read)
        restore = saved if isinstance(saved, str) and saved and saved != text else None

        async def put_back():
            if restore is None:
                return
            if (await asyncio.to_thread(clip_read)) != text:
                return                          # something else wrote the clipboard meanwhile: leave it
            if vg is not None and getattr(vg, "_last_clip", None) == text:
                vg._last_clip = restore         # an old copied fix must not be re-read as a new one
            await asyncio.to_thread(clip_write, restore)

        wrote = await asyncio.to_thread(clip_write, text)
        if not wrote or (await asyncio.to_thread(clip_read)) != text:
            if (await asyncio.to_thread(clip_read)) != saved:
                await put_back()
            return False, "not sent: the clipboard is busy, try again"
        try:
            ok, why, sent = await paste_chat_line(keys, sleep=sleep, label=text, require_active=False)
            if ok and sent:
                await sleep(keep_s)
        finally:
            await put_back()
    if not ok:
        return False, why.replace("paste", "emote") if why.startswith("paste failed") else why
    log.info("emote %s pasted into chat", text)
    return True, f"emote {text} (pasted)"


# ------------------------------------------------------------------ chat line by clipboard paste
# /showlocation is pasted (Ctrl+V), never typed letter by letter: when chat fails to open, typed letters
# land on ship controls (N = landing gear, I = engines, O = shields...). Only these keys can be sent here.
PASTE_KEYS = frozenset({"enter", "np_enter", "lctrl", "v"})


def chat_open_key(keys) -> str:
    """Key that focuses the chat input: keybinds.json "chat_focus_key" (SC default Enter =
    focus_on_chat_textinput). Only Enter / numpad Enter are accepted, so it can never be a letter."""
    k = str(((getattr(keys, "cfg", None) or {}).get("chat_focus_key")) or "enter").strip().lower()
    k = _ALIAS.get(k, k)
    return k if k in ("enter", "np_enter") else "enter"


async def game_focused(keys, refocus: bool = True) -> tuple[bool, str | None]:
    """(True, exe) when the game is the foreground window; optionally hands focus back from the Dash first."""
    if keys._win is None:
        keys._win = _Win()
    win = keys._win
    fg = await asyncio.to_thread(win.foreground_exe)
    ok = (fg or "").lower() == keys.process.lower()
    if not ok and refocus and keys.focus is not None and keys.effective_refocus() != "off":
        await asyncio.to_thread(keys.focus.ensure_game, keys.effective_refocus())
        fg = await asyncio.to_thread(win.foreground_exe)
        ok = (fg or "").lower() == keys.process.lower()
    return ok, fg


async def paste_chat_line(keys: "KeySender | None", sleep=None, open_wait: float = 0.35,
                          label: str = "/showlocation", require_active: bool = True) -> tuple[bool, str, bool]:
    """Open chat, Ctrl+V (the caller has put the line on the clipboard), Enter.

    Returns (ok, text, sent); sent=True once any key went out. Sends ONLY chat-open/Enter, LCtrl and V,
    and only while the game is focused (checked before every step). Dry-run sends nothing.
    require_active=False is for emotes, which never needed the keypress fallback switched on."""
    sleep = sleep or asyncio.sleep
    if keys is None or (require_active and not getattr(keys, "active", False)):
        return False, "keypress fallback is off", False
    if keys.dry_run:
        log.info("[dry-run] would paste %s into chat", label)
        return True, f"dry-run: {label} (pasted)", False
    if not keys.platform_ok:
        return False, "only works on Windows", False
    ok, fg = await game_focused(keys)
    if not ok:
        return False, f"not sent: {keys.process} is not the focused window (focused: {fg or 'unknown'})", False
    win, chat = keys._win, chat_open_key(keys)
    down: list[str] = []
    sent = False

    def k(name: str, up: bool):
        nonlocal sent
        if name not in PASTE_KEYS:
            raise ValueError(f"key {name!r} is not allowed for a chat paste")
        win.key(name, up)
        sent = True
        if up:
            if name in down:
                down.remove(name)
        else:
            down.append(name)

    async with keys._lock:
        try:
            ok, fg = await game_focused(keys, refocus=False)
            if not ok:
                return False, f"not sent: focus moved to {fg or 'another window'} just before the paste", False
            k(chat, False); await sleep(0.05); k(chat, True)
            await sleep(open_wait)
            ok, fg = await game_focused(keys, refocus=False)
            if not ok:
                return False, f"stopped: focus moved to {fg or 'another window'} after opening chat", True
            k("lctrl", False); await sleep(0.035)
            k("v", False); await sleep(0.06); k("v", True)
            await sleep(0.025); k("lctrl", True)
            await sleep(0.3)
            ok, fg = await game_focused(keys, refocus=False)
            if not ok:
                return False, f"stopped: focus moved to {fg or 'another window'} before Enter", True
            k(chat, False); await sleep(0.05); k(chat, True)
        except Exception as e:
            return False, f"paste failed: {e}", sent
        finally:
            for name in list(down):          # never leave Ctrl / V / Enter held down
                try:
                    win.key(name, True)
                except Exception:
                    pass
    log.info("pasted %s into chat", label)
    return True, f"pasted {label}", True
