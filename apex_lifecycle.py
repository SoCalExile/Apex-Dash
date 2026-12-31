"""Apex Dash - clean shutdown of everything the Dash started.

* Windows Job Object with KILL_ON_JOB_CLOSE: the launcher (or the bridge when started from start.bat)
  owns a job; every child it starts (bridge, native dash, the Edge app window, the OCR worker) is put
  in it. When the owner exits for any reason, Windows ends the remaining processes in the job.
  Star Citizen and the RSI Launcher are never put in a job and never touched.
* Graceful stop first: POST /api/shutdown lets the bridge close OCR, Game.log and relay tasks.
* Parent watchdog: the bridge exits if the process that started it (launcher / console) goes away.
* start.bat console: a console control handler stops the bridge when the console window is closed.

On Linux the job object does nothing; parent checks use /proc.
"""
from __future__ import annotations

import os
import signal
import sys
import threading
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent

# ------------------------------------------------------------------ job object
_job = None


def create_kill_on_close_job():
    """Create a job object that kills its processes when the last handle to it closes (Windows)."""
    global _job
    if os.name != "nt" or _job is not None:
        return _job
    try:
        import ctypes
        from ctypes import wintypes
        k = ctypes.windll.kernel32
        k.CreateJobObjectW.restype = wintypes.HANDLE
        h = k.CreateJobObjectW(None, None)
        if not h:
            return None

        class BASIC(ctypes.Structure):
            _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                        ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                        ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                        ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                        ("SchedulingClass", wintypes.DWORD)]

        class IO(ctypes.Structure):
            _fields_ = [("a", ctypes.c_uint64)] * 6

        class EXT(ctypes.Structure):
            _fields_ = [("BasicLimitInformation", BASIC), ("IoInfo", IO), ("ProcessMemoryLimit", ctypes.c_size_t),
                        ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
                        ("PeakJobMemoryUsed", ctypes.c_size_t)]
        info = EXT()
        info.BasicLimitInformation.LimitFlags = 0x2000 | 0x0800   # KILL_ON_JOB_CLOSE | BREAKAWAY_OK (lets the updater start Setup.exe outside the job)
        if not k.SetInformationJobObject(h, 9, ctypes.byref(info), ctypes.sizeof(info)):
            k.CloseHandle(h)
            return None
        _job = h
        return h
    except Exception:
        return None


def assign_to_job(pid: int) -> bool:
    """Put a child process into this process's job (no-op when there is no job)."""
    if os.name != "nt" or _job is None:
        return False
    try:
        import ctypes
        from ctypes import wintypes
        k = ctypes.windll.kernel32
        k.OpenProcess.restype = wintypes.HANDLE
        hp = k.OpenProcess(0x0001 | 0x0100 | 0x0400, False, int(pid))   # TERMINATE | SET_QUOTA | QUERY_INFORMATION
        if not hp:
            return False
        try:
            return bool(k.AssignProcessToJobObject(_job, hp))
        finally:
            k.CloseHandle(hp)
    except Exception:
        return False


# ------------------------------------------------------------------ processes
def pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes
            k = ctypes.windll.kernel32
            k.OpenProcess.restype = wintypes.HANDLE
            h = k.OpenProcess(0x1000, False, int(pid))   # PROCESS_QUERY_LIMITED_INFORMATION
            if not h:
                return False
            try:
                code = wintypes.DWORD()
                if k.GetExitCodeProcess(h, ctypes.byref(code)):
                    return code.value == 259             # STILL_ACTIVE
                return True
            finally:
                k.CloseHandle(h)
        except Exception:
            return True
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
        state = stat[stat.rfind(")") + 2:].split()[0]
        return state != "Z"
    except OSError:
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False


def watch_parent(on_parent_gone, parent_pid: int | None = None, interval: float = 1.0) -> threading.Thread | None:
    """Call on_parent_gone() when the parent process exits. Returns the watcher thread."""
    ppid = parent_pid if parent_pid is not None else os.getppid()
    if ppid <= 1:
        return None

    def run():
        while True:
            time.sleep(interval)
            if not pid_alive(ppid):
                try:
                    on_parent_gone()
                except Exception:
                    pass
                return
    t = threading.Thread(target=run, name="parent-watchdog", daemon=True)
    t.start()
    return t


_console_handler_ref = None


def install_console_close_handler(on_close) -> bool:
    """Windows: run on_close() when the console window is closed, the user logs off or shuts down.
    Ctrl+C / Ctrl+Break are left to Python's KeyboardInterrupt."""
    global _console_handler_ref
    if os.name != "nt":
        return False
    try:
        import ctypes
        handler_t = ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_uint)

        def handler(ctrl_type):
            if ctrl_type in (2, 5, 6):       # CTRL_CLOSE_EVENT, CTRL_LOGOFF_EVENT, CTRL_SHUTDOWN_EVENT
                try:
                    on_close()
                except Exception:
                    pass
                return 1
            return 0
        _console_handler_ref = handler_t(handler)
        return bool(ctypes.windll.kernel32.SetConsoleCtrlHandler(_console_handler_ref, True))
    except Exception:
        return False


def request_bridge_shutdown(port: int, timeout: float = 2.0) -> bool:
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{int(port)}/api/shutdown", data=b"", method="POST")
        with urllib.request.urlopen(req, timeout=timeout):
            return True
    except Exception:
        return False


def wait_port_closed(port: int, timeout: float = 5.0) -> bool:
    import apex_instance
    end = time.time() + timeout
    while time.time() < end:
        if not apex_instance.port_open(port):
            return True
        time.sleep(0.2)
    return False
