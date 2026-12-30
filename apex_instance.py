"""Apex Dash - single instance, port choice and "is that our Dash?" checks.

Shared by bridge.py, launcher.pyw, nativedash.py and updater.py. Standard library only.

* Single instance: one bridge per install folder. Windows uses a named mutex (released by Windows
  itself if the Dash crashes, so a crash never leaves a stale lock); other systems use an flock on a
  lock file (also released by the OS when the process ends).
* Port: the bridge probes the wanted port before binding. If our own Dash already answers there it
  does not start a second one. If another app owns the port it moves to the next free port.
* The chosen port is written to .runtime_port (JSON: port, pid) so the launcher, the Edge window and
  UPDATE DASH follow it. launcher.json and its keys are not touched.
"""
from __future__ import annotations

import hashlib
import json
import os
import socket
import time
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
APP_ID = "apex-dash"
DEFAULT_PORT = 8765
PORT_TRIES = 11            # wanted port plus the next 10 (8765..8775 for the default)
RUNTIME_FILE = ".runtime_port"
LOCK_FILE = ".bridge.lock"


def _tag(root: Path) -> str:
    s = str(Path(root).resolve()).replace("/", "\\").lower().rstrip("\\")
    return hashlib.sha1(s.encode("utf-8")).hexdigest()[:12]


# ------------------------------------------------------------------ single instance lock
class InstanceLock:
    """Holds a per-install lock until release() or process exit."""

    def __init__(self, root: Path = HERE, name: str = "Bridge"):
        self.root = Path(root)
        self.name = name
        self._handle = None
        self._fh = None
        self.held = False

    def acquire(self) -> bool:
        if self.held:
            return True
        if os.name == "nt":
            try:
                import ctypes
                from ctypes import wintypes
                k = ctypes.windll.kernel32
                k.CreateMutexW.restype = wintypes.HANDLE
                k.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
                h = k.CreateMutexW(None, True, f"Local\\ApexDash{self.name}_{_tag(self.root)}")
                err = k.GetLastError()
                if not h:
                    return True          # can't create a mutex: fall back to the port checks
                if err == 183:           # ERROR_ALREADY_EXISTS
                    k.CloseHandle(h)
                    return False
                self._handle = h
                self.held = True
                return True
            except Exception:
                return True
        try:
            import fcntl
            fname = LOCK_FILE if self.name == "Bridge" else f".{self.name.lower()}.lock"
            fh = open(self.root / fname, "a+")
            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                fh.close()
                return False
            self._fh = fh
            self.held = True
            return True
        except Exception:
            return True

    def release(self) -> None:
        try:
            if self._handle is not None and os.name == "nt":
                import ctypes
                ctypes.windll.kernel32.ReleaseMutex(self._handle)
                ctypes.windll.kernel32.CloseHandle(self._handle)
        except Exception:
            pass
        try:
            if self._fh is not None:
                self._fh.close()
        except Exception:
            pass
        self._handle = self._fh = None
        self.held = False


def bridge_lock_held(root: Path = HERE) -> bool:
    """True if a live bridge of this install holds the bridge lock (checked without keeping it)."""
    lk = InstanceLock(root)
    got = lk.acquire()
    if got:
        lk.release()
    return not got


# ------------------------------------------------------------------ ports
def port_open(port: int, host: str = "127.0.0.1", timeout: float = 0.3) -> bool:
    # On some Windows PCs a closed local port does not refuse the connection; it waits out the
    # timeout (~0.3 s each). Scanning the fallback ports then takes seconds. A bind check is instant:
    # if we can bind the port, nothing is listening on it.
    if os.name == "nt":
        try:
            if port_free(int(port)):
                return False
        except Exception:
            pass
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except OSError:
        return False


def port_free(port: int, host: str = "0.0.0.0") -> bool:
    """True if a server could bind this port now."""
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if os.name == "nt":
            s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        s.bind((host, int(port)))
        return True
    except OSError:
        return False
    finally:
        s.close()


def whoami(port: int, timeout: float = 0.8) -> dict | None:
    """GET /api/whoami on 127.0.0.1:<port>. Returns the JSON dict, or None if nothing / not HTTP."""
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{int(port)}/api/whoami",
                                     headers={"User-Agent": "apex-dash-instance"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.loads(r.read(65536).decode("utf-8", "replace"))
            return data if isinstance(data, dict) else None
    except urllib.error.HTTPError as e:
        return {"app": None, "http_status": e.code}
    except Exception:
        return None


def _same_root(a, b) -> bool:
    try:
        return os.path.normcase(str(Path(str(a)).resolve())) == os.path.normcase(str(Path(str(b)).resolve()))
    except Exception:
        return False


def is_our_dash(port: int, root: Path = HERE) -> str | None:
    """'same' if this install's Dash answers on the port, 'other' if another Apex Dash install does,
    None otherwise. Older Dash versions without /api/whoami are recognised by /api/state."""
    if not port_open(port):
        return None
    info = whoami(port)
    if info and info.get("app") == APP_ID:
        return "same" if _same_root(info.get("root", ""), root) else "other"
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{int(port)}/api/state", timeout=0.8) as r:
            data = json.loads(r.read(2_000_000).decode("utf-8", "replace"))
        if isinstance(data, dict) and "state" in data and "meta" in data:
            return "same"      # pre-whoami Dash: assume this install (single-install users)
    except Exception:
        pass
    return None


# ------------------------------------------------------------------ runtime port file
def read_runtime_port(root: Path = HERE) -> int | None:
    try:
        d = json.loads((Path(root) / RUNTIME_FILE).read_text(encoding="utf-8"))
        p = int(d.get("port"))
        return p if 0 < p < 65536 else None
    except Exception:
        return None


def write_runtime_port(root: Path, port: int) -> None:
    try:
        tmp = Path(root) / (RUNTIME_FILE + ".tmp")
        tmp.write_text(json.dumps({"port": int(port), "pid": os.getpid(), "time": time.time()}), encoding="utf-8")
        os.replace(tmp, Path(root) / RUNTIME_FILE)
    except Exception:
        pass


def clear_runtime_port(root: Path = HERE) -> None:
    try:
        (Path(root) / RUNTIME_FILE).unlink()
    except OSError:
        pass


def launcher_port(root: Path = HERE) -> int:
    try:
        cfg = json.loads((Path(root) / "launcher.json").read_text(encoding="utf-8-sig"))
        return int(cfg.get("port", DEFAULT_PORT))
    except Exception:
        return DEFAULT_PORT


def candidate_ports(root: Path = HERE, preferred: int | None = None) -> list[int]:
    out: list[int] = []
    rp = read_runtime_port(root)
    base = int(preferred or launcher_port(root))
    for p in ([rp] if rp else []) + list(range(base, base + PORT_TRIES)) + [DEFAULT_PORT]:
        if p and p not in out:
            out.append(p)
    return out


def find_running_dash(root: Path = HERE, preferred: int | None = None) -> tuple[int | None, str | None]:
    """(port, 'same'|'other') of a running Apex Dash reachable from this install, else (None, None)."""
    other = None
    for p in candidate_ports(root, preferred):
        who = is_our_dash(p, root)
        if who == "same":
            return p, "same"
        if who == "other" and other is None:
            other = p
    return (other, "other") if other else (None, None)


def current_port(root: Path = HERE, preferred: int | None = None) -> int:
    """Port the running Dash uses (runtime file if something answers there), else the configured port."""
    rp = read_runtime_port(root)
    if rp and is_our_dash(rp, root):
        return rp
    p, _ = find_running_dash(root, preferred)
    return p or int(preferred or launcher_port(root))


def choose_port(wanted: int, root: Path = HERE, tries: int = PORT_TRIES) -> dict:
    """Decide what a starting bridge should do.

    Returns {"action": "reuse"|"bind"|"none", "port": int, "wanted": int, "other_dash": bool, "notes": [str]}.
    reuse: our own Dash already runs (this install or another Apex Dash folder) -> don't start a second one.
    bind:  bind "port" (differs from wanted when another app owns the wanted port).
    none:  no free port in range.
    """
    wanted = int(wanted)
    scan = candidate_ports(root, wanted)
    if wanted not in scan:
        scan.insert(0, wanted)
    other_dash = None
    for p in scan:
        who = is_our_dash(p, root)
        if who == "same":
            return {"action": "reuse", "port": p, "wanted": wanted, "other_dash": False,
                    "notes": [f"Apex Dash is already running (port {p}). Not starting a second copy."]}
        if who == "other" and other_dash is None:
            other_dash = p
    if other_dash is not None:
        return {"action": "reuse", "port": other_dash, "wanted": wanted, "other_dash": True,
                "notes": [f"Another copy of Apex Dash (from a different folder) is already running on port "
                          f"{other_dash}. Not starting a second copy."]}
    if not port_open(wanted) and port_free(wanted):
        return {"action": "bind", "port": wanted, "wanted": wanted, "other_dash": False, "notes": []}
    for p in range(wanted + 1, wanted + tries):
        if is_our_dash(p, root) == "same":
            return {"action": "reuse", "port": p, "wanted": wanted, "other_dash": False,
                    "notes": [f"Apex Dash is already running (port {p}). Not starting a second copy."]}
        if not port_open(p) and port_free(p):
            return {"action": "bind", "port": p, "wanted": wanted, "other_dash": False,
                    "notes": [f"Port {wanted} is used by another app, using {p} instead."]}
    return {"action": "none", "port": wanted, "wanted": wanted, "other_dash": False,
            "notes": [f"Ports {wanted}-{wanted + tries - 1} are all used by other apps, so Apex Dash can't start. "
                      "Close one of those apps and start Apex Dash again."]}


# ------------------------------------------------------------------ windows: find / focus the dash window
def find_dash_windows() -> list[int]:
    """Visible windows that are the native dash or the Edge app window (Windows only)."""
    if os.name != "nt":
        return []
    try:
        import ctypes
        from ctypes import wintypes
        u = ctypes.windll.user32
        found: list[int] = []

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def cb(hwnd, _):
            n = u.GetWindowTextLengthW(hwnd)
            if n and u.IsWindowVisible(hwnd):
                buf = ctypes.create_unicode_buffer(n + 1)
                u.GetWindowTextW(hwnd, buf, n + 1)
                t = buf.value
                if t.startswith("Apex Dynamics Flight Dash") or t.startswith("Apex Dynamics MFD"):
                    found.append(hwnd)
            return True
        u.EnumWindows(cb, 0)
        return found
    except Exception:
        return []


def focus_dash_windows() -> int:
    """Bring the running dash window(s) to the front. Returns how many were found."""
    wins = find_dash_windows()
    if os.name == "nt":
        try:
            import ctypes
            u = ctypes.windll.user32
            for h in wins:
                u.ShowWindow(h, 9)          # SW_RESTORE
                u.SetForegroundWindow(h)
        except Exception:
            pass
    return len(wins)


def request_show(port: int, timeout: float = 1.5) -> bool:
    """Ask the running bridge to bring its dash window to the front (POST /api/show-dash)."""
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{int(port)}/api/show-dash", data=b"{}", method="POST",
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.loads(r.read(65536).decode("utf-8", "replace"))
            return bool(data.get("visible") or data.get("ok"))
    except Exception:
        return False
