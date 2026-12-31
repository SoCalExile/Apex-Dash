"""Apex Dynamics Flight Dash - no-terminal launcher (run with pythonw via the desktop shortcut).

1. makes sure the 5.0 switch (server.game.telemetry.enabled = 1 in the PTU user.cfg) is present, and logs whether
   the PTU actually registered the local telemetry service
2. shows the Apex splash
3. starts the bridge hidden (log: bridge.log)
4. opens the dash on the Xeneon Edge (X=0,Y=1440, 2560x720):
   - native window (nativedash.py, PySide6 widgets) when PySide6 is installed in the venv: Windows never
     activates it, so the game keeps focus and no focus hand-back is needed
   - otherwise the Edge --app window, marked WS_EX_NOACTIVATE (+ the bridge's focus guard)
   launcher.json "dash_window": "auto" (default) | "native" | "edge"
   launcher.json "ore_ocr": true (default) starts the bridge with --ore-ocr: the read-only screen-capture reader
     for the ore scan panel and the ping signature (needs requirements-ore.txt); false = bridge without it
Nothing is added to Windows startup; no console windows.
"""
import json, os, socket, subprocess, sys, threading, time
from pathlib import Path

HERE = Path(__file__).resolve().parent
CFG = {"port": 8765, "ptu_dir": r"C:\Program Files\Roberts Space Industries\StarCitizen\LIVE",
       "edge_x": 0, "edge_y": 1440, "edge_w": 2560, "edge_h": 720, "open_edge_window": True,
       "dash_window": "auto", "native_topmost": True, "ore_ocr": True,
       "auto_launch_starcomms": False, "update_window": True, "starcomms_exe": "",
       "edge_exe": [r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
                    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"]}
try:
    CFG.update(json.loads((HERE / "launcher.json").read_text()))
except Exception:
    pass
LOG = HERE / "launcher.log"


def log(msg):
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(time.strftime("%H:%M:%S ") + msg + "\n")


def sc_channel_dir() -> Path:
    """The Star Citizen channel folder in use (running game, saved folder, RSI Launcher libraries, drive scan)."""
    try:
        import scpaths
        saved = None
        try:
            saved = json.loads((HERE / "launcher.json").read_text(encoding="utf-8-sig")).get("ptu_dir")
        except Exception:
            saved = None
        best = scpaths.cache_discovered(HERE) if not saved else scpaths.best_channel_dir(saved)
        if best:
            return Path(best)
    except Exception as e:
        log(f"game folder discovery: {type(e).__name__}")
    return Path(CFG["ptu_dir"])


def ensure_telemetry():
    """5.0: the only switch that matters is user.cfg in the PTU folder:
           server.game.telemetry.enabled = 1
       (GRPC_CLIENT_SERVER_ENABLED is the pre-5.0 / 4.10 switch; on 5.0 it does nothing, so it is not written.)
       Note: CIG has the PTU local telemetry service switched off since 5.0.202.35026 (GameGlass: PTU = Disabled).
       The setting is read, but the gRPC service is not registered until CIG turns it back on."""
    cfg = sc_channel_dir() / "user.cfg"
    want = {"server.game.telemetry.enabled": "1"}
    try:
        text = cfg.read_text(encoding="utf-8", errors="ignore") if cfg.exists() else ""
        lines = text.splitlines()
        have = {l.split("=")[0].strip().lower() for l in lines if "=" in l and not l.strip().startswith((";", "#"))}
        add = [f"{k} = {v}" for k, v in want.items() if k.lower() not in have]
        if add and cfg.parent.exists():
            cfg.write_text(text + ("" if text.endswith("\n") or not text else "\n") + "\n".join(add) + "\n", encoding="utf-8")
            log(f"user.cfg: added {add}")
        if check_telemetry_log():
            log("PTU telemetry: GameTelemetryService registered in Game.log")
        else:
            log("PTU telemetry: not yet registered in Game.log (enable Game Telemetry under Settings > FOIP).")
    except Exception as e:
        log(f"user.cfg: {e}")


def check_telemetry_log():
    """Read-only: True if the current PTU Game.log registered the local telemetry service."""
    try:
        text = (sc_channel_dir() / "Game.log").read_text(encoding="utf-8", errors="ignore")
        return "GameTelemetryService' registered" in text or "Local services server is running" in text
    except Exception:
        return False


CHILDREN = []          # processes this launcher started (bridge, native dash, Edge app window)
_EDGE_PROC = {"p": None}


def _child_env():
    env = dict(os.environ)
    plat = str(env.get("QT_QPA_PLATFORM") or "").strip().lower().split(":", 1)[0]
    if plat in ("offscreen", "minimal"):
        env.pop("QT_QPA_PLATFORM", None)
    env["APEX_DASH_PARENT_PID"] = str(os.getpid())
    env["APEX_DASH_JOB"] = "1"
    return env


def _track(p):
    CHILDREN.append(p)
    try:
        import apex_lifecycle
        apex_lifecycle.assign_to_job(p.pid)
    except Exception:
        pass
    return p


def quit_everything():
    """QUIT DASH / launcher window closed: stop the bridge gracefully, then end anything left."""
    try:
        import apex_lifecycle
        port = running_dash_port()
        if port:
            apex_lifecycle.request_bridge_shutdown(port)
            apex_lifecycle.wait_port_closed(port, 5.0)
    except Exception as e:
        log(f"quit: graceful stop failed ({type(e).__name__})")
    for p in list(CHILDREN):
        try:
            if p.poll() is None:
                if os.name == "nt":
                    subprocess.run(["taskkill", "/PID", str(p.pid), "/T", "/F"], capture_output=True,
                                   creationflags=0x08000000)
                else:
                    p.terminate()
        except Exception:
            pass
    log("quit: all Dash processes stopped")


def _watch_children():
    """If the dash window (native or Edge) was open and is then closed, quit everything."""
    seen = False
    gone_since = None
    while True:
        time.sleep(1.0)
        b = CHILDREN_BRIDGE.get("p")
        if b is not None and b.poll() is not None:
            # QUIT DASH (native window / CONFIG) or the bridge stopped: end the rest and the launcher.
            # UPDATE DASH restarts the bridge, so give a restarted bridge time to come back first.
            back = False
            quit_marker = HERE / ".dash_quit"
            deadline = time.time() + 45.0   # wall clock: a slow port scan must not stretch this
            while time.time() < deadline:
                if quit_marker.exists():
                    break
                time.sleep(1.0)
                if quit_marker.exists():
                    break
                if running_dash_port():
                    back = True
                    break
            try:
                quit_marker.unlink()
            except OSError:
                pass
            if back:
                _adopt_restarted()
                continue
            log("bridge stopped - quitting everything")
            quit_everything()
            os._exit(0)
        wins = [p for p in CHILDREN if p is not CHILDREN_BRIDGE.get("p")]
        if not wins:
            continue
        alive = any(p.poll() is None for p in wins)
        if os.name == "nt":
            # Edge's starter process exits right away and hands off, so look for the window itself
            try:
                import apex_instance
                alive = alive or bool(apex_instance.find_dash_windows())
            except Exception:
                pass
        if alive:
            seen, gone_since = True, None
            continue
        if seen:
            gone_since = gone_since or time.time()
            if time.time() - gone_since > 2.0:
                log("dash window closed - quitting everything")
                quit_everything()
                os._exit(0)


CHILDREN_BRIDGE = {"p": None}


def _adopt_restarted():
    """After UPDATE DASH restarted the Dash, track the new bridge / dash window processes."""
    try:
        import updater
        found = updater.classify_processes(updater._ps_list_processes() if os.name == "nt" else updater._linux_list_processes(), HERE)
    except Exception as e:
        log(f"adopt after restart: {type(e).__name__}")
        return
    class _Pid:
        def __init__(self, pid):
            self.pid = pid
        def poll(self):
            try:
                import apex_lifecycle
                return None if apex_lifecycle.pid_alive(self.pid) else 0
            except Exception:
                return None
        def terminate(self):
            try:
                os.kill(self.pid, 15)
            except Exception:
                pass
    CHILDREN[:] = [p for p in CHILDREN if p.poll() is None]
    for pid in found.get("bridge", []):
        CHILDREN_BRIDGE["p"] = _track(_Pid(int(pid)))
    for pid in list(found.get("native", [])) + list(found.get("edge", [])):
        _track(_Pid(int(pid)))
    log("adopted restarted Dash processes")


def port_up(port):
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.3):
            return True
    except OSError:
        return False


def _saved_ptu_dir():
    """launcher.json "ptu_dir" only if the user (or discovery cache) saved one."""
    try:
        return json.loads((HERE / "launcher.json").read_text(encoding="utf-8-sig")).get("ptu_dir") or None
    except Exception:
        return None


def dash_port() -> int:
    """Port the running bridge uses (follows .runtime_port when 8765 was taken by another app)."""
    try:
        import apex_instance
        return apex_instance.current_port(HERE, int(CFG["port"]))
    except Exception:
        return int(CFG["port"])


def running_dash_port():
    try:
        import apex_instance
        p, _who = apex_instance.find_running_dash(HERE, int(CFG["port"]))
        return p
    except Exception:
        return int(CFG["port"]) if port_up(CFG["port"]) else None


def start_bridge():
    if running_dash_port():
        log("bridge already running")
        return
    py = venv_pythonw()
    out = open(HERE / "bridge.log", "a", encoding="utf-8")
    cmd = [str(py), str(HERE / "bridge.py"), "--port", str(CFG["port"])]
    saved = _saved_ptu_dir()
    if saved:
        cmd.extend(["--ptu-dir", str(saved)])
    if CFG.get("ore_ocr", True):
        cmd.append("--ore-ocr")
    CHILDREN_BRIDGE["p"] = _track(subprocess.Popen(cmd, cwd=str(HERE), env=_child_env(),
                     stdout=out, stderr=subprocess.STDOUT, creationflags=0x08000000))  # CREATE_NO_WINDOW
    log("bridge started" + (" (--ore-ocr)" if CFG.get("ore_ocr", True) else ""))


def open_edge_window():
    exe = next((e for e in CFG["edge_exe"] if Path(e).exists()), None)
    if not exe:
        log("msedge.exe not found")
        return
    url = f"http://127.0.0.1:{dash_port()}/?layout=edge&nosplash=1"
    prof = HERE / "edge-profile"
    _track(subprocess.Popen([exe, f"--app={url}", f"--user-data-dir={prof}", "--no-first-run",
                      f"--window-position={CFG['edge_x']},{CFG['edge_y']}",
                      f"--window-size={CFG['edge_w']},{CFG['edge_h']}"]))
    threading.Thread(target=pin_window, daemon=True).start()


def venv_pythonw() -> Path:
    bundled = HERE / "python" / "pythonw.exe"      # Setup.exe installs: Python ships in the python folder
    if bundled.exists():
        return bundled
    py = HERE / ".venv" / "Scripts" / "pythonw.exe"
    return py if py.exists() else Path(sys.executable)


def native_available() -> bool:
    """True if PySide6 widgets import in the venv the dash runs with (checked without opening a console)."""
    py = venv_pythonw()
    try:
        r = subprocess.run([str(py), "-c", "import PySide6.QtWidgets"], cwd=str(HERE), timeout=30,
                           creationflags=0x08000000, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return r.returncode == 0
    except Exception as e:
        log(f"PySide6 check: {e}")
        return False


def choose_window() -> str:
    want = str(CFG.get("dash_window", "auto")).lower()
    if want == "edge":
        return "edge"
    if native_available():
        return "native"
    if want == "native":
        log("native dash requested but PySide6 is not installed in .venv - using the Edge window")
    return "edge"



def restart_native_window():
    """Stop only the native dash process for this folder, then start it again. The bridge stays up."""
    killed = 0
    if os.name == "nt":
        script = (
            "Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -and $_.CommandLine -match 'nativedash\\.py' } "
            "| ForEach-Object { $_.ProcessId.ToString() + '|' + $_.CommandLine }"
        )
        try:
            out = subprocess.check_output(
                ["powershell", "-NoProfile", "-Command", script],
                text=True, stderr=subprocess.DEVNULL, creationflags=0x08000000, timeout=15)
        except Exception as e:
            out = ""
            log(f"restart native dash: could not list processes ({type(e).__name__})")
        root = os.path.normcase(str(HERE))
        for line in out.splitlines():
            if "|" not in line:
                continue
            pid_s, cmd = line.split("|", 1)
            if root not in os.path.normcase(cmd) and "nativedash.py" not in cmd.lower():
                continue
            if root not in os.path.normcase(cmd):
                continue
            try:
                subprocess.run(["taskkill", "/PID", pid_s.strip(), "/F"], stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, creationflags=0x08000000, timeout=10)
                killed += 1
            except Exception:
                pass
    log(f"restart native dash: stopped {killed} process(es)")
    time.sleep(0.8)
    open_native_window()


def open_native_window():
    args = [str(venv_pythonw()), str(HERE / "nativedash.py"), "--port", str(dash_port()),
            "--x", str(CFG["edge_x"]), "--y", str(CFG["edge_y"]), "--w", str(CFG["edge_w"]), "--h", str(CFG["edge_h"])]
    if not CFG.get("native_topmost", True):
        args.append("--no-topmost")
    out = open(HERE / "nativedash.log", "a", encoding="utf-8")
    _track(subprocess.Popen(args, cwd=str(HERE), stdout=out, stderr=subprocess.STDOUT, creationflags=0x08000000, env=_child_env()))
    log("native dash window started (PySide6, never activated)")


def pin_window():
    """Find the dash window, strip its caption, place it on the Edge display and set WS_EX_NOACTIVATE."""
    import ctypes
    from ctypes import wintypes
    u = ctypes.windll.user32
    GWL_STYLE, GWL_EXSTYLE = -16, -20
    WS_CAPTION, WS_THICKFRAME = 0x00C00000, 0x00040000
    WS_EX_NOACTIVATE, WS_EX_TOOLWINDOW, WS_EX_APPWINDOW = 0x08000000, 0x00000080, 0x00040000
    found = []

    def cb(hwnd, _):
        n = u.GetWindowTextLengthW(hwnd)
        if n and u.IsWindowVisible(hwnd):
            b = ctypes.create_unicode_buffer(n + 1)
            u.GetWindowTextW(hwnd, b, n + 1)
            if b.value.startswith("Apex Dynamics Flight Dash"):
                found.append(hwnd)
        return True
    proto = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    done = set()
    end = time.time() + 30
    while time.time() < end:
        found.clear()
        u.EnumWindows(proto(cb), 0)
        for h in found:
            st = u.GetWindowLongW(h, GWL_STYLE)
            u.SetWindowLongW(h, GWL_STYLE, st & ~WS_CAPTION & ~WS_THICKFRAME)
            ex = u.GetWindowLongW(h, GWL_EXSTYLE)
            u.SetWindowLongW(h, GWL_EXSTYLE, (ex | WS_EX_NOACTIVATE | WS_EX_APPWINDOW) & ~WS_EX_TOOLWINDOW)
            try:                                    # ...and on every child window (Chrome's render host, D3D)
                import focusguard
                focusguard.Win32().set_noactivate_tree(h)
            except Exception as e:
                log(f"child no-activate: {e}")
            u.SetWindowPos(h, 0, CFG["edge_x"], CFG["edge_y"], CFG["edge_w"], CFG["edge_h"], 0x0010 | 0x0020 | 0x0004)
            if h not in done:
                log(f"pinned dash window {h} (no-activate)")
                done.add(h)
        time.sleep(1.0)


def splash(seconds=3.0):
    try:
        import tkinter as tk
        r = tk.Tk()
        r.overrideredirect(True)
        r.configure(bg="#04080d")
        try:
            r.iconbitmap(str(HERE / "apex.ico"))
        except Exception:
            pass
        img = tk.PhotoImage(file=str(HERE / "splash.png"))
        tk.Label(r, image=img, bg="#04080d", bd=0).pack()
        tk.Label(r, text="starting bridge...", fg="#6d8aa5", bg="#04080d").pack(pady=6)
        r.update_idletasks()
        w, h = r.winfo_width(), r.winfo_height()
        r.geometry(f"+{(r.winfo_screenwidth() - w) // 2}+{(r.winfo_screenheight() - h) // 2}")
        r.attributes("-topmost", True)
        r.after(int(seconds * 1000), r.destroy)
        r.mainloop()
    except Exception as e:
        log(f"splash: {e}")


def telemetry_toggle_window():
    """Small one-click 'Enable SC 5.0 Telemetry (user.cfg)' toggle (runs beside the splash; closes itself)."""
    try:
        import tkinter as tk
        import dash_extras as dx
    except Exception as e:
        log(f"telemetry toggle: {e}")
        return
    try:
        extra = _saved_ptu_dir() or str(sc_channel_dir())
        root = tk.Tk()
        root.title("Apex Dash - SC 5.0 Telemetry")
        root.configure(bg="#04080d")
        root.attributes("-topmost", True)
        try:
            root.iconbitmap(str(HERE / "apex.ico"))
        except Exception:
            pass
        status = tk.Label(root, text="", fg="#9fc6e6", bg="#04080d", justify="left", wraplength=380)
        btn = tk.Button(root, width=40, height=2, bg="#0c2236", fg="#c6e8ff", font=("Segoe UI", 11, "bold"))

        def refresh(msg=""):
            chans = dx.telemetry_cfg_status(extra)
            lines = [f"{c['channel']}: telemetry {'ON' if c['enabled'] else 'OFF'}" for c in chans] or \
                    ["Star Citizen folder not found (LIVE / PTU)"]
            all_on = bool(chans) and all(c["enabled"] for c in chans)
            btn.config(text="Disable SC 5.0 Telemetry (user.cfg)" if all_on else "Enable SC 5.0 Telemetry (user.cfg)")
            btn.want_on = not all_on
            status.config(text="\n".join(lines + ([msg] if msg else [])))

        def click():
            res = dx.set_telemetry_cfg(getattr(btn, "want_on", True), extra)
            log("telemetry toggle: " + str(res.get("message")))
            refresh(res.get("message", ""))

        btn.config(command=click)
        tk.Label(root, text="SC 5.0 TELEMETRY", fg="#8fe3ff", bg="#04080d", font=("Segoe UI", 12, "bold")).pack(pady=(10, 4))
        btn.pack(padx=14)
        status.pack(padx=14, pady=8)
        refresh()
        root.update_idletasks()
        root.geometry(f"+{root.winfo_screenwidth() - root.winfo_width() - 40}+40")
        root.after(45000, root.destroy)
        root.mainloop()
    except Exception as e:
        log(f"telemetry toggle: {e}")


def launch_starcomms():
    """Optional: launcher.json "auto_launch_starcomms": true starts Star Comms with Dash (starcomms_exe or starcomms://)."""
    if not CFG.get("auto_launch_starcomms", False):
        return
    try:
        import wingman_bridge
        res = wingman_bridge.launch_starcomms(CFG)
        log("Star Comms auto-launch: " + ("ok via " + str(res.get("method")) if res.get("ok") else str(res.get("error"))))
    except Exception as e:
        log(f"Star Comms auto-launch skipped: {type(e).__name__}")


def _companion_running(target: Path) -> bool:
    """Return True if a process matching this companion app (or the .py script inside a .bat) is already running."""
    if os.name != "nt":
        return False
    needles = [target.name.lower()]
    if target.suffix.lower() in (".bat", ".cmd"):
        try:
            import re
            txt = target.read_text(encoding="utf-8", errors="ignore")
            for m in re.findall(r'([A-Za-z0-9_.-]+\.pyw?)', txt, re.I):
                if m.lower() not in needles:
                    needles.append(m.lower())
        except Exception:
            pass
    try:
        out = subprocess.check_output(
            ["powershell", "-NoProfile", "-Command",
             "Get-CimInstance Win32_Process | ForEach-Object { $_.CommandLine }"],
            creationflags=0x08000000, timeout=4, stderr=subprocess.DEVNULL
        ).decode("utf-8", "ignore").lower()
        return any(n in out for n in needles)
    except Exception:
        return False


def launch_companion_apps():
    """Optional: launcher.json "companion_apps": ["C:\\path\\to\\app.bat", ...] starts extra tools with Dash."""
    apps = CFG.get("companion_apps") or []
    if not isinstance(apps, list):
        return
    for entry in apps:
        try:
            if isinstance(entry, str):
                raw, args, cwd, hidden = entry.strip(), [], None, False
            elif isinstance(entry, dict):
                raw = str(entry.get("path") or "").strip()
                args = [str(a) for a in (entry.get("args") or [])]
                cwd = str(entry.get("cwd")).strip() if entry.get("cwd") else None
                hidden = bool(entry.get("hidden", False))
            else:
                continue
            if not raw:
                continue
            target = Path(raw)
            if not target.exists():
                log(f"companion_apps: not found: {raw}")
                continue
            # Skip if already running so restarting Dash never spawns duplicate companion processes
            if _companion_running(target):
                log(f"companion_apps: already running, skipping {target.name}")
                continue
            work_dir = cwd if (cwd and Path(cwd).exists()) else str(target.parent)
            ext = target.suffix.lower()
            if ext in (".bat", ".cmd"):
                flags = 0x08000000 if hidden else 0x00000010  # CREATE_NO_WINDOW vs CREATE_NEW_CONSOLE
                subprocess.Popen(["cmd.exe", "/c", str(target), *args], cwd=work_dir, creationflags=flags)
            elif ext == ".lnk" and hasattr(os, "startfile"):
                os.startfile(str(target))
            else:
                flags = 0x08000000 if hidden else 0
                subprocess.Popen([str(target), *args], cwd=work_dir, creationflags=flags)
            log(f"companion_apps: started {target.name}")
        except Exception as e:
            log(f"companion_apps: skipped ({type(e).__name__}: {e})")


def update_window():
    """Small 'Apex Dash' window with the UPDATE DASH button (launcher.json "update_window": false hides it).

    Shows the installed version and, when GitHub has a newer release, "Update available: vX".
    UPDATE DASH updates this folder (git pull for a git clone, the latest release zip otherwise),
    keeps every personal settings file, and restarts only the Dash. ROLL BACK undoes the last zip update.
    """
    try:
        import tkinter as tk
        from tkinter import messagebox
        import updater
    except Exception as e:
        log(f"update window: {e}")
        return
    try:
        root = tk.Tk()
        root.title("Apex Dash")
        root.configure(bg="#04080d")
        root.resizable(False, False)
        try:
            root.iconbitmap(str(HERE / "apex.ico"))
        except Exception:
            pass
        bg, fg = "#04080d", "#c6e8ff"
        tk.Label(root, text="APEX DASH", fg="#8fe3ff", bg=bg, font=("Segoe UI", 13, "bold")).pack(pady=(12, 0), padx=18)
        ver = tk.Label(root, text="", fg="#9fc6e6", bg=bg, font=("Segoe UI", 10))
        ver.pack()
        notice = tk.Label(root, text="Checking for updates...", fg="#9fc6e6", bg=bg, font=("Segoe UI", 11, "bold"))
        notice.pack(pady=(6, 4), padx=18)
        upd = tk.Button(root, text="UPDATE DASH", width=26, height=2, bg="#0c2236", fg=fg,
                        font=("Segoe UI", 12, "bold"), activebackground="#123a5a", activeforeground=fg)
        upd.pack(padx=18, pady=(4, 4))
        back = tk.Button(root, text="ROLL BACK LAST UPDATE", width=26, bg="#0c2236", fg=fg,
                         font=("Segoe UI", 9), activebackground="#123a5a", activeforeground=fg)
        status = tk.Label(root, text="Your settings are always kept.", fg="#6d8aa5", bg=bg,
                          font=("Segoe UI", 9), wraplength=300, justify="center")
        status.pack(padx=18, pady=(2, 4))
        # Star Citizen folder: shows the detected folder and lets the user point the Dash at it
        tk.Frame(root, bg="#153a54", height=1).pack(fill="x", padx=14, pady=(4, 6))
        tk.Label(root, text="STAR CITIZEN FOLDER", fg="#8fe3ff", bg=bg, font=("Segoe UI", 9, "bold")).pack()
        sc_lbl = tk.Label(root, text="", fg="#9fc6e6", bg=bg, font=("Segoe UI", 8), wraplength=300, justify="center")
        sc_lbl.pack(padx=14, pady=(0, 4))
        sc_row = tk.Frame(root, bg=bg)
        sc_row.pack(pady=(0, 4))

        def sc_refresh(msg=""):
            try:
                import scpaths
                txt = scpaths.folder_status(HERE).get("text", "")
            except Exception:
                txt = ""
            sc_lbl.config(text=(txt + ("\n" + msg if msg else "")).strip())

        def sc_browse():
            try:
                import scpaths
                picked = scpaths.browse_dialog()
                if not picked:
                    return
                res = scpaths.save_dir(picked, HERE)
                sc_refresh(res.get("message", ""))
            except Exception as e:
                sc_refresh(f"Could not save ({type(e).__name__}).")

        def sc_reset():
            try:
                import scpaths
                res = scpaths.reset_dir(HERE)
                sc_refresh(res.get("message", ""))
            except Exception as e:
                sc_refresh(f"Could not save ({type(e).__name__}).")

        tk.Button(sc_row, text="BROWSE", width=12, command=sc_browse, bg="#0c2236", fg=fg).pack(side="left", padx=3)
        tk.Button(sc_row, text="RESET TO AUTO", width=14, command=sc_reset, bg="#0c2236", fg=fg).pack(side="left", padx=3)
        sc_refresh()
        tk.Button(root, text="QUIT DASH", width=14, command=root.destroy, bg="#5a1420", fg="#ffd6dc").pack(pady=(0, 4))
        tk.Label(root, text="Closing this window stops the whole Dash (bridge, windows, OCR).", bg=bg, fg="#9fc6e6").pack(pady=(0, 10))
        busy = {"on": False}

        def ui(fn):
            try:
                root.after(0, fn)
            except Exception:
                pass

        def say(msg):
            log("update: " + msg)
            ui(lambda: status.config(text=msg, fg="#9fc6e6"))

        def show_version():
            kind = " (git copy)" if updater.is_git_clone(HERE) else ""
            ver.config(text=f"Installed: {updater.display_version(updater.local_version(HERE))}{kind}")
            if updater.rollback_available(HERE) and not updater.is_git_clone(HERE):
                back.pack(padx=18, pady=(0, 4), before=status)
            else:
                back.pack_forget()

        def set_busy(on):
            busy["on"] = on
            upd.config(state="disabled" if on else "normal")
            back.config(state="disabled" if on else "normal")

        def check():
            try:
                cur, rel, avail = updater.check_for_update(HERE)
                if avail:
                    txt, col = f"Update available: {updater.display_version(rel['version'])}", "#ffc857"
                else:
                    txt, col = "You're up to date.", "#7fdc9a"
            except updater.UpdateError as e:
                txt, col = str(e), "#9fc6e6"
            except Exception as e:
                txt, col = "Could not check for updates.", "#9fc6e6"
                log(f"update check: {type(e).__name__}: {e}")
            ui(lambda: notice.config(text=txt, fg=col))

        def recheck():
            threading.Thread(target=check, daemon=True).start()

        def finish(msg, ok):
            def f():
                set_busy(False)
                show_version()
                status.config(text=msg, fg="#7fdc9a" if ok else "#ff8a80")
            ui(f)
            if ok:
                recheck()

        def run(fn):
            def work():
                try:
                    res = fn(HERE, say=say)
                    finish(res["message"], True)
                except updater.UpdateError as e:
                    log(f"update stopped: {e}")
                    finish(str(e), False)
                except Exception as e:
                    log(f"update failed: {type(e).__name__}: {e}")
                    finish("Something went wrong during the update. See launcher.log for details.", False)
            set_busy(True)
            threading.Thread(target=work, daemon=True).start()

        def do_update():
            if not busy["on"]:
                run(updater.perform_update)

        def do_rollback():
            if busy["on"]:
                return
            info = updater.rollback_info(HERE) or {}
            v = updater.display_version(info.get("from_version") or "the previous version")
            if messagebox.askyesno("Roll back", f"Put back {v}, the version from before the last update?\n\n"
                                   "Your settings are kept.", parent=root):
                run(updater.perform_rollback)

        upd.config(command=do_update)
        back.config(command=do_rollback)
        show_version()
        recheck()
        root.update_idletasks()
        root.geometry(f"+{root.winfo_screenwidth() - root.winfo_width() - 40}+330")
        root.mainloop()
    except Exception as e:
        log(f"update window: {e}")


_LAUNCHER_LOCK = None


def main():
    global _LAUNCHER_LOCK
    log("launch")
    try:
        import apex_instance
        lk = apex_instance.InstanceLock(HERE, "Launcher")
        if not lk.acquire():
            # the shortcut was double-clicked: just show the dash that is already running
            log("launcher already running - showing the existing dash")
            p = running_dash_port()
            shown = False
            if p:
                shown = apex_instance.request_show(p, timeout=3.0)
            if not shown:
                shown = bool(apex_instance.focus_dash_windows())
            if not shown and p and CFG.get("open_edge_window", True):
                if choose_window() == "native":
                    log("existing dash did not confirm it is visible; restarting the native dash window")
                    restart_native_window()
                else:
                    open_edge_window()
            return
        _LAUNCHER_LOCK = lk
    except Exception as e:
        log(f"launcher single-instance check: {type(e).__name__}")
    try:
        (HERE / ".dash_quit").unlink()
    except OSError:
        pass
    try:
        import apex_lifecycle
        apex_lifecycle.create_kill_on_close_job()
    except Exception as e:
        log(f"job object: {type(e).__name__}")
    launch_starcomms()
    launch_companion_apps()
    if CFG.get("telemetry_toggle_window", True):
        threading.Thread(target=telemetry_toggle_window, daemon=True).start()
    ensure_telemetry()
    start_bridge()
    splash()
    for _ in range(60):
        if running_dash_port():
            break
        time.sleep(0.5)
    if CFG.get("open_edge_window", True):
        if choose_window() == "native":
            open_native_window()
        else:
            open_edge_window()
            time.sleep(32)      # keep pinning the window while Edge settles
    threading.Thread(target=_watch_children, daemon=True).start()
    if CFG.get("update_window", True):
        update_window()         # closing this window quits the whole Dash
    else:
        while True:
            time.sleep(2)
            b = CHILDREN_BRIDGE.get("p")
            if b is not None and b.poll() is not None:
                break
    quit_everything()


if __name__ == "__main__":
    main()
