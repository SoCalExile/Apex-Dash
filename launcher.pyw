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


def ensure_telemetry():
    """5.0: the only switch that matters is user.cfg in the PTU folder:
           server.game.telemetry.enabled = 1
       (GRPC_CLIENT_SERVER_ENABLED is the pre-5.0 / 4.10 switch; on 5.0 it does nothing, so it is not written.)
       Note: CIG has the PTU local telemetry service switched off since 5.0.202.35026 (GameGlass: PTU = Disabled).
       The setting is read, but the gRPC service is not registered until CIG turns it back on."""
    cfg = Path(CFG["ptu_dir"]) / "user.cfg"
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
        text = (Path(CFG["ptu_dir"]) / "Game.log").read_text(encoding="utf-8", errors="ignore")
        return "GameTelemetryService' registered" in text or "Local services server is running" in text
    except Exception:
        return False


def port_up(port):
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.3):
            return True
    except OSError:
        return False


def start_bridge():
    if port_up(CFG["port"]):
        log("bridge already running")
        return
    py = venv_pythonw()
    out = open(HERE / "bridge.log", "a", encoding="utf-8")
    cmd = [str(py), str(HERE / "bridge.py"), "--port", str(CFG["port"])]
    if CFG.get("ptu_dir"):
        cmd.extend(["--ptu-dir", str(CFG["ptu_dir"])])
    if CFG.get("ore_ocr", True):
        cmd.append("--ore-ocr")
    subprocess.Popen(cmd, cwd=str(HERE),
                     stdout=out, stderr=subprocess.STDOUT, creationflags=0x08000000)  # CREATE_NO_WINDOW
    log("bridge started" + (" (--ore-ocr)" if CFG.get("ore_ocr", True) else ""))


def open_edge_window():
    exe = next((e for e in CFG["edge_exe"] if Path(e).exists()), None)
    if not exe:
        log("msedge.exe not found")
        return
    url = f"http://127.0.0.1:{CFG['port']}/?layout=edge&nosplash=1"
    prof = HERE / "edge-profile"
    subprocess.Popen([exe, f"--app={url}", f"--user-data-dir={prof}", "--no-first-run",
                      f"--window-position={CFG['edge_x']},{CFG['edge_y']}",
                      f"--window-size={CFG['edge_w']},{CFG['edge_h']}"])
    threading.Thread(target=pin_window, daemon=True).start()


def venv_pythonw() -> Path:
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


def open_native_window():
    args = [str(venv_pythonw()), str(HERE / "nativedash.py"), "--port", str(CFG["port"]),
            "--x", str(CFG["edge_x"]), "--y", str(CFG["edge_y"]), "--w", str(CFG["edge_w"]), "--h", str(CFG["edge_h"])]
    if not CFG.get("native_topmost", True):
        args.append("--no-topmost")
    out = open(HERE / "nativedash.log", "a", encoding="utf-8")
    subprocess.Popen(args, cwd=str(HERE), stdout=out, stderr=subprocess.STDOUT, creationflags=0x08000000)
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
        extra = CFG.get("ptu_dir")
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
        tk.Button(root, text="CLOSE", width=12, command=root.destroy, bg="#0c2236", fg=fg).pack(pady=(0, 12))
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


def main():
    log("launch")
    launch_starcomms()
    launch_companion_apps()
    if CFG.get("telemetry_toggle_window", True):
        threading.Thread(target=telemetry_toggle_window, daemon=True).start()
    ensure_telemetry()
    start_bridge()
    splash()
    for _ in range(60):
        if port_up(CFG["port"]):
            break
        time.sleep(0.5)
    if CFG.get("open_edge_window", True):
        if choose_window() == "native":
            open_native_window()
        else:
            open_edge_window()
            time.sleep(32)      # keep pinning the window while Edge settles
    if CFG.get("update_window", True):
        update_window()         # stays open until closed; the Dash keeps running without it


if __name__ == "__main__":
    main()
