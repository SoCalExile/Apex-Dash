"""Keep keyboard focus on Star Citizen while the Dash (an Edge app window on the Xeneon) is tapped.

Why: touching the Edge window makes Windows/Chrome activate it, so the game loses focus and the
dash's own key presses (which only go out while StarCitizen.exe is focused) are refused.

Three layers (all Windows-only, ctypes, no extra packages):
  1. harden():   WS_EX_NOACTIVATE on the dash's top-level window AND every child window (Chrome's
                 Chrome_RenderWidgetHostHWND / D3D child), re-applied periodically because Chrome
                 recreates children.  (WM_MOUSEACTIVATE subclassing is not possible from another
                 process, so this is the closest equivalent.)
  2. FocusWatcher: a SetWinEventHook(EVENT_SYSTEM_FOREGROUND) listener.  When the dash window becomes
                 the foreground window and the game was foreground just before, focus is handed
                 straight back to the game (typically < 50 ms), re-checked for ~0.5 s afterwards.
  3. FocusGuard.ensure_game(): called by keysender before any key / wheel input.  If the dash holds
                 focus it restores the game first, and if the game still is not foreground the input
                 is refused, so keystrokes never land in the dash.
The Win32 calls sit behind a small class so the decision logic is unit-tested with a fake.
"""
from __future__ import annotations

import logging
import os
import threading
import time

log = logging.getLogger("focusguard")

DASH_TITLE = "Apex Dynamics Flight Dash"
WS_EX_NOACTIVATE = 0x08000000
GWL_EXSTYLE = -20


class Win32:
    """Minimal user32/kernel32 wrapper (Windows only)."""

    def __init__(self):
        import ctypes
        from ctypes import wintypes
        self.ct, self.wt = ctypes, wintypes
        u, k = ctypes.WinDLL("user32", use_last_error=True), ctypes.WinDLL("kernel32", use_last_error=True)
        H, D, L = wintypes.HWND, wintypes.DWORD, wintypes.LPARAM
        u.GetForegroundWindow.restype = H
        u.GetAncestor.argtypes, u.GetAncestor.restype = (H, wintypes.UINT), H
        u.GetWindowTextW.argtypes = (H, wintypes.LPWSTR, ctypes.c_int)
        u.GetClassNameW.argtypes = (H, wintypes.LPWSTR, ctypes.c_int)
        u.GetWindowThreadProcessId.argtypes = (H, ctypes.POINTER(D))
        u.GetWindowThreadProcessId.restype = D
        u.IsWindowVisible.argtypes = (H,)
        u.IsIconic.argtypes = (H,)
        u.ShowWindow.argtypes = (H, ctypes.c_int)
        u.SetForegroundWindow.argtypes = (H,)
        u.BringWindowToTop.argtypes = (H,)
        u.AttachThreadInput.argtypes = (D, D, wintypes.BOOL)
        u.GetWindowRect.argtypes = (H, ctypes.POINTER(wintypes.RECT))
        u.GetWindowLongW.argtypes, u.GetWindowLongW.restype = (H, ctypes.c_int), ctypes.c_long
        u.SetWindowLongW.argtypes, u.SetWindowLongW.restype = (H, ctypes.c_int, ctypes.c_long), ctypes.c_long
        self.EnumProc = ctypes.WINFUNCTYPE(wintypes.BOOL, H, L)
        u.EnumWindows.argtypes = (self.EnumProc, L)
        u.EnumChildWindows.argtypes = (H, self.EnumProc, L)
        k.GetCurrentThreadId.restype = D
        k.OpenProcess.restype = wintypes.HANDLE
        k.QueryFullProcessImageNameW.argtypes = (wintypes.HANDLE, D, wintypes.LPWSTR, ctypes.POINTER(D))
        k.CloseHandle.argtypes = (wintypes.HANDLE,)
        self.u, self.k = u, k
        self._exe_cache: dict[int, tuple[float, str]] = {}

    # ---- reads
    def foreground(self) -> int:
        return int(self.u.GetForegroundWindow() or 0)

    def root(self, h: int) -> int:
        return int(self.u.GetAncestor(h, 2) or h) if h else 0

    def title(self, h: int) -> str:
        b = self.ct.create_unicode_buffer(256)
        self.u.GetWindowTextW(h, b, 256)
        return b.value

    def cls(self, h: int) -> str:
        b = self.ct.create_unicode_buffer(256)
        self.u.GetClassNameW(h, b, 256)
        return b.value

    def pid(self, h: int) -> int:
        p = self.wt.DWORD()
        self.u.GetWindowThreadProcessId(h, self.ct.byref(p))
        return int(p.value)

    def exe(self, h: int) -> str:
        pid = self.pid(h)
        if not pid:
            return ""
        now = time.monotonic()
        hit = self._exe_cache.get(pid)
        if hit and now - hit[0] < 30:
            return hit[1]
        out = ""
        hp = self.k.OpenProcess(0x1000, False, pid)
        if hp:
            try:
                buf = self.ct.create_unicode_buffer(32768)
                n = self.wt.DWORD(len(buf))
                if self.k.QueryFullProcessImageNameW(hp, 0, buf, self.ct.byref(n)):
                    out = os.path.basename(buf.value)
            finally:
                self.k.CloseHandle(hp)
        self._exe_cache[pid] = (now, out)
        return out

    def top_windows(self) -> list[int]:
        out: list[int] = []

        def cb(h, _):
            if self.u.IsWindowVisible(h):
                out.append(int(h))
            return True
        self.u.EnumWindows(self.EnumProc(cb), 0)
        return out

    def area(self, h: int) -> int:
        r = self.wt.RECT()
        self.u.GetWindowRect(h, self.ct.byref(r))
        return max(0, r.right - r.left) * max(0, r.bottom - r.top)

    # ---- actions
    def set_noactivate_tree(self, h: int) -> int:
        """WS_EX_NOACTIVATE on h and every descendant. -> number of windows changed."""
        n = 0
        todo = [int(h)]

        def cb(c, _):
            todo.append(int(c))
            return True
        self.u.EnumChildWindows(h, self.EnumProc(cb), 0)
        for w in todo:
            ex = self.u.GetWindowLongW(w, GWL_EXSTYLE)
            if not (ex & WS_EX_NOACTIVATE):
                self.u.SetWindowLongW(w, GWL_EXSTYLE, ex | WS_EX_NOACTIVATE)
                n += 1
        return n

    def activate(self, h: int) -> bool:
        """Bring h to the foreground (AttachThreadInput trick, ALT-tap as a last resort)."""
        if self.foreground() == h:
            return True
        me = self.k.GetCurrentThreadId()
        tids = set()
        for w in (self.foreground(), h):
            p = self.wt.DWORD()
            t = int(self.u.GetWindowThreadProcessId(w, self.ct.byref(p)))
            if t and t != me:
                tids.add(t)
        attached = [t for t in tids if self.u.AttachThreadInput(me, t, True)]
        try:
            if self.u.IsIconic(h):
                self.u.ShowWindow(h, 9)          # SW_RESTORE
            self.u.BringWindowToTop(h)
            self.u.SetForegroundWindow(h)
        finally:
            for t in attached:
                self.u.AttachThreadInput(me, t, False)
        if self.foreground() == h:
            return True
        # last resort: a lone ALT tap (goes to whatever is foreground now, never to the game) unlocks it
        self.u.keybd_event(0x12, 0, 0, 0)
        self.u.keybd_event(0x12, 0, 2, 0)
        self.u.SetForegroundWindow(h)
        return self.foreground() == h


class FocusGuard:
    def __init__(self, game_exe: str = "StarCitizen.exe", win=None, clock=time.monotonic, sleep=time.sleep):
        self.game_exe = game_exe.lower()
        self.win = win if win is not None else Win32()
        self.clock, self.sleep = clock, sleep
        self.last_game = 0
        self.handbacks = 0
        self.last_handback_ms: float | None = None
        self.hardened = 0
        self.handback = True        # False while the native (never-activating) dash is in use: no focus bounces
        self.editing = False        # True while a Dash text field is being typed into (dash may hold focus)

    # ---- classification
    def is_game(self, h: int) -> bool:
        return bool(h) and self.win.exe(h).lower() == self.game_exe

    def is_dash(self, h: int) -> bool:
        if not h:
            return False
        r = self.win.root(h)
        return self.win.title(r).startswith(DASH_TITLE)

    def dash_windows(self) -> list[int]:
        return [h for h in self.win.top_windows() if self.win.title(h).startswith(DASH_TITLE)]

    def game_window(self) -> int:
        """Main window of the running game (biggest visible top-level window of the game process)."""
        best, area = 0, -1
        for h in self.win.top_windows():
            if self.win.exe(h).lower() == self.game_exe:
                a = self.win.area(h)
                if a > area:
                    best, area = h, a
        return best

    # ---- layer 1
    def harden(self) -> int:
        n = 0
        for h in self.dash_windows():
            n += self.win.set_noactivate_tree(h)
        self.hardened += n
        return n

    # ---- layer 2 (called from the foreground-change hook)
    def on_foreground(self, hwnd: int) -> str:
        """-> 'game' | 'handed-back' | 'failed' | 'ignored'."""
        top = self.win.root(hwnd) if hwnd else 0
        if self.is_game(top):
            self.last_game = top
            return "game"
        if self.is_dash(top) and self.last_game and self.handback and not self.editing:
            t0 = self.clock()
            ok = self.win.activate(self.last_game)
            self.last_handback_ms = round((self.clock() - t0) * 1000, 1)
            if ok:
                self.handbacks += 1
                return "handed-back"
            return "failed"
        return "ignored"

    # ---- layer 3
    def game_foreground(self) -> bool:
        return self.is_game(self.win.root(self.win.foreground()))

    def ensure_game(self, mode: str = "dash") -> tuple[bool, str]:
        """Make sure the game is the foreground window before input is sent.
        mode 'dash'  : only take focus back from the Dash itself (never from another app the user chose)
             'always': take it from any window
             'off'    : never touch focus."""
        fg = self.win.root(self.win.foreground())
        if self.is_game(fg):
            self.last_game = fg
            return True, "game focused"
        if mode == "off":
            return False, "game not focused"
        if not (mode == "always" or self.is_dash(fg)):
            return False, "another app has focus"
        g = self.game_window() or self.last_game
        if not g:
            return False, "game window not found"
        if not self.win.activate(g):
            return False, "could not restore the game window"
        for _ in range(8):                      # let the focus change land (<= ~120 ms)
            if self.game_foreground():
                self.last_game = g
                return True, "restored game focus"
            self.sleep(0.015)
        return False, "game did not take focus"


class FocusWatcher(threading.Thread):
    """SetWinEventHook(EVENT_SYSTEM_FOREGROUND) + periodic harden(). Daemon thread with its own message loop."""

    def __init__(self, guard: FocusGuard, harden_every: float = 1.0):
        super().__init__(name="focusguard", daemon=True)
        self.guard, self.harden_every = guard, harden_every
        self.stop_flag = False
        self.paused = False         # True while a Dash text field is being edited
        self.recheck_until = 0.0
        self.started = threading.Event()
        self.error: str | None = None

    def run(self):
        try:
            self._loop()
        except Exception as e:                      # never take the bridge down
            self.error = str(e)
            log.warning("focus watcher stopped: %s", e)
        finally:
            self.started.set()

    def _loop(self):
        import ctypes
        from ctypes import wintypes
        u = ctypes.WinDLL("user32", use_last_error=True)
        CB = ctypes.WINFUNCTYPE(None, wintypes.HANDLE, wintypes.DWORD, wintypes.HWND, wintypes.LONG,
                                wintypes.LONG, wintypes.DWORD, wintypes.DWORD)
        u.SetWinEventHook.argtypes = (wintypes.DWORD, wintypes.DWORD, wintypes.HMODULE, CB, wintypes.DWORD,
                                      wintypes.DWORD, wintypes.DWORD)
        u.SetWinEventHook.restype = wintypes.HANDLE
        u.UnhookWinEvent.argtypes = (wintypes.HANDLE,)
        u.MsgWaitForMultipleObjects.argtypes = (wintypes.DWORD, ctypes.c_void_p, wintypes.BOOL, wintypes.DWORD,
                                                wintypes.DWORD)
        g = self.guard

        def on_event(hook, event, hwnd, idobj, idchild, tid, ms):
            try:
                r = g.on_foreground(int(hwnd or 0))
                if r in ("handed-back", "failed"):
                    self.recheck_until = time.monotonic() + 0.5
                    log.info("dash took focus -> %s (%s ms)", r, g.last_handback_ms)
            except Exception as e:
                log.debug("foreground hook: %s", e)

        cb = CB(on_event)                           # keep a reference
        hook = u.SetWinEventHook(3, 3, None, cb, 0, 0, 0x0002 | 0x0000)   # FOREGROUND, OUTOFCONTEXT|SKIPOWNPROCESS
        if not hook:
            raise OSError("SetWinEventHook failed")
        fg = g.win.root(g.win.foreground())
        if g.is_game(fg):
            g.last_game = fg
        self.started.set()
        msg = wintypes.MSG()
        next_harden = 0.0
        try:
            while not self.stop_flag:
                now = time.monotonic()
                if self.paused:
                    next_harden = now + self.harden_every
                elif now >= next_harden:
                    next_harden = now + self.harden_every
                    try:
                        g.harden()
                    except Exception as e:
                        log.debug("harden: %s", e)
                if now < self.recheck_until and not self.paused:   # Chrome sometimes grabs focus twice
                    cur = g.win.root(g.win.foreground())
                    if g.is_dash(cur) and g.handback:
                        g.on_foreground(cur)
                u.MsgWaitForMultipleObjects(0, None, False, 30 if now < self.recheck_until else 250, 0x04FF)
                while u.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
                    u.TranslateMessage(ctypes.byref(msg))
                    u.DispatchMessageW(ctypes.byref(msg))
        finally:
            u.UnhookWinEvent(hook)

    def stop(self):
        self.stop_flag = True


def start_watcher(game_exe: str = "StarCitizen.exe"):
    """-> (guard, watcher) or (None, None) off Windows / on failure."""
    if os.name != "nt":
        return None, None
    try:
        guard = FocusGuard(game_exe)
        w = FocusWatcher(guard)
        w.start()
        w.started.wait(2.0)
        if w.error:
            return guard, None
        return guard, w
    except Exception as e:
        log.warning("focus guard unavailable: %s", e)
        return None, None
