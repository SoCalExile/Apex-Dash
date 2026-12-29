"""Planetary autopilot (heading & altitude hold) for Apex Dash - pure controller + safety interlocks.

Starts DISARMED on every launch. The controller only computes gentle, bounded nudges; the UI layer sends
them only while ARMED and every interlock passes (Star Citizen focused, pilot seat, ship power on,
airborne with gear up, no recent hit / interdiction). Any interlock failure DISENGAGES immediately with
"AUTO-DISENGAGED: <reason>".

Pitch is not part of SC 5.0 telemetry, so altitude is held from altitude + vertical speed (climb rate).
"""
from __future__ import annotations

import sys
import time

OFF, ARMED, HOLDING = "OFF", "ARMED", "HOLDING"

YAW_LEFT, YAW_RIGHT = "v_yaw_left", "v_yaw_right"
PITCH_UP, PITCH_DOWN = "v_pitch_up", "v_pitch_down"

HEADING_DEADBAND_DEG = 3.0
ALT_DEADBAND_M = 40.0
INTERDICTION_FRESH_S = 60.0


def heading_error(target: float, current: float) -> float:
    """Shortest signed turn from current to target heading, in (-180, 180]; positive = turn right."""
    return ((float(target) - float(current) + 540.0) % 360.0) - 180.0


def norm_heading(h) -> float | None:
    try:
        return float(h) % 360.0
    except (TypeError, ValueError):
        return None


_WIN32 = None


def _win32():
    """user32/kernel32 with pointer-sized HWND/HANDLE prototypes (64-bit safe)."""
    global _WIN32
    if _WIN32 is not None:
        return _WIN32
    import ctypes
    from ctypes import wintypes
    u = ctypes.WinDLL("user32", use_last_error=True)
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    hwnd_t, dword = wintypes.HWND, wintypes.DWORD
    u.GetForegroundWindow.restype = hwnd_t
    u.GetForegroundWindow.argtypes = ()
    u.GetWindowThreadProcessId.argtypes = (hwnd_t, ctypes.POINTER(dword))
    u.GetWindowThreadProcessId.restype = dword
    k.OpenProcess.argtypes = (dword, wintypes.BOOL, dword)
    k.OpenProcess.restype = wintypes.HANDLE
    k.QueryFullProcessImageNameW.argtypes = (wintypes.HANDLE, dword, wintypes.LPWSTR, ctypes.POINTER(dword))
    k.QueryFullProcessImageNameW.restype = wintypes.BOOL
    k.CloseHandle.argtypes = (wintypes.HANDLE,)
    k.CloseHandle.restype = wintypes.BOOL
    _WIN32 = (u, k)
    return _WIN32


def game_focused() -> bool:
    """True when StarCitizen.exe is the foreground window (Windows only)."""
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        from ctypes import wintypes
        u, k = _win32()
        hwnd = u.GetForegroundWindow()
        if not hwnd:
            return False
        pid = wintypes.DWORD()
        u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        h = k.OpenProcess(0x1000, False, pid.value)
        if not h:
            return False
        try:
            buf = ctypes.create_unicode_buffer(512)
            size = wintypes.DWORD(512)
            if not k.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                return False
            return buf.value.lower().endswith("starcitizen.exe")
        finally:
            k.CloseHandle(h)
    except Exception:
        return False


class PlanetaryAutopilot:
    def __init__(self):
        self.state = OFF
        self.target_heading: float | None = None
        self.nav_lock = False
        self.target_alt_m = 1500.0
        self.reason = ""
        self.last_nudges: list[dict] = []
        self._last_hull = None
        self._last_shield = None
        self._engaged_at = None

    # ---- settings
    def set_target_heading(self, hdg, nav_lock=False):
        self.target_heading = norm_heading(hdg)
        self.nav_lock = bool(nav_lock) and self.target_heading is not None

    def adjust_altitude(self, delta_m: float):
        self.target_alt_m = max(100.0, min(30000.0, float(self.target_alt_m) + float(delta_m)))
        return self.target_alt_m

    def set_altitude(self, alt_m):
        try:
            self.target_alt_m = max(100.0, min(30000.0, float(alt_m)))
        except (TypeError, ValueError):
            pass
        return self.target_alt_m

    # ---- arming
    def engage(self, snap: dict, nav_bearing=None, focused: bool = True, now: float | None = None) -> tuple[bool, str]:
        if self.nav_lock and nav_bearing is not None:
            self.target_heading = norm_heading(nav_bearing)
        if self.target_heading is None:
            if nav_bearing is not None:
                self.set_target_heading(nav_bearing, True)
            else:
                return False, "set a target heading or NAV target first"
        why = self.interlock(snap, focused, now)
        if why:
            self.state = OFF
            self.reason = why
            return False, why
        self.state = ARMED
        self.reason = ""
        self._last_hull = snap.get("hull")
        self._last_shield = snap.get("shield_level")
        self._engaged_at = time.monotonic() if now is None else now
        return True, ""

    def disengage(self, reason: str = "manual"):
        was = self.state != OFF
        self.state = OFF
        self.last_nudges = []
        self.reason = reason if was else ""
        return f"AUTO-DISENGAGED: {reason}" if was and reason != "manual" else ("DISENGAGED" if was else "")

    @staticmethod
    def interlock(snap: dict, focused: bool, now: float | None = None) -> str:
        if not focused:
            return "Star Citizen not focused"
        if not snap.get("pilot"):
            return "left pilot seat"
        if snap.get("power_on") is False:
            return "ship power off"
        if snap.get("landed"):
            return "landed"
        if snap.get("gear_down"):
            return "landing gear down"
        if snap.get("hit"):
            return "taking damage"
        ts = snap.get("interdiction_ts")
        if ts:
            age = time.time() - float(ts)
            if -5 <= age <= INTERDICTION_FRESH_S:
                return "interdiction"
        if "TRAVEL" in str(snap.get("quantum") or ""):
            return "quantum travel"
        return ""

    def _damage_drop(self, snap: dict) -> bool:
        drop = False
        h, s = snap.get("hull"), snap.get("shield_level")
        if h is not None and self._last_hull is not None and h < self._last_hull - 0.01:
            drop = True
        if s is not None and self._last_shield is not None and s < self._last_shield - 0.02:
            drop = True
        if h is not None:
            self._last_hull = h
        if s is not None:
            self._last_shield = s
        return drop

    # ---- control
    def compute(self, snap: dict, nav_bearing=None) -> list[dict]:
        """Bounded nudges: [{'action', 'hold_ms', 'axis'}]. Empty inside deadbands."""
        out: list[dict] = []
        if self.nav_lock and nav_bearing is not None:
            self.target_heading = norm_heading(nav_bearing)
        hdg = snap.get("heading")
        if hdg is not None and self.target_heading is not None:
            err = heading_error(self.target_heading, hdg)
            if abs(err) > HEADING_DEADBAND_DEG:
                hold = int(max(60, min(400, abs(err) * 4.0)))
                out.append({"action": YAW_RIGHT if err > 0 else YAW_LEFT, "hold_ms": hold, "axis": "yaw",
                            "error": round(err, 1)})
        alt = snap.get("altitude")
        if alt is None:
            alt = snap.get("radar_altitude")
        if alt is not None:
            err_m = float(self.target_alt_m) - float(alt)
            vsi = snap.get("vsi") or 0.0
            # proportional with climb-rate damping: desired climb = 0.08 * error (max 40 m/s)
            want_vsi = max(-40.0, min(40.0, err_m * 0.08))
            corr = want_vsi - float(vsi)
            if abs(err_m) > ALT_DEADBAND_M and abs(corr) > 2.0:
                hold = int(max(60, min(350, abs(corr) * 8.0)))
                out.append({"action": PITCH_UP if corr > 0 else PITCH_DOWN, "hold_ms": hold, "axis": "pitch",
                            "error": round(err_m, 1)})
        return out

    def step(self, snap: dict, nav_bearing=None, focused: bool = True, now: float | None = None) -> dict:
        """One control tick. Returns {'state', 'nudges', 'message'}."""
        if self.state == OFF:
            return {"state": OFF, "nudges": [], "message": ""}
        why = self.interlock(snap, focused, now)
        if not why and self._damage_drop(snap):
            why = "taking damage"
        if why:
            msg = self.disengage(why)
            return {"state": OFF, "nudges": [], "message": msg}
        nudges = self.compute(snap, nav_bearing)
        self.state = HOLDING if not nudges else ARMED
        self.last_nudges = nudges
        return {"state": self.state, "nudges": nudges, "message": ""}

    def status_text(self) -> str:
        if self.state == OFF:
            return "AP: OFF" + (f" · AUTO-DISENGAGED: {self.reason}" if self.reason and self.reason != "manual"
                                 else "")
        return f"AP: {self.state}"
