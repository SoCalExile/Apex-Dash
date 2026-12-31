"""Apex Dash - personal settings: what they are, moving them from an old folder, closing the Dash.

Used by the Windows installer (installer\\apexdash.iss), the first-run wizard and the tests.
Standard library only, so it runs with the Python that ships inside Setup.exe.

* Personal files live next to the program, as they always have (betty.json, launcher.json, ...).
  The installer installs per user into %LOCALAPPDATA%\\Programs\\Apex Dash, which the user can write,
  and upgrades only replace program files, so settings stay where they are.
* Import: copy personal files from an old zip folder (Apex-Dash) into this install.
  Files that already exist here are never overwritten.
* Close: stop only this install's Dash (bridge, native window, launcher, OCR worker, its Edge window)
  before an upgrade or uninstall. Star Citizen and the RSI Launcher are never touched.

Command line (the installer calls these):
  python apex_userdata.py find-old --dest DIR [--extra DIR] [--out FILE]
  python apex_userdata.py import --from DIR --dest DIR [--out FILE]
  python apex_userdata.py close --root DIR [--out FILE]
  python apex_userdata.py remove-settings --root DIR
Results go to --out as JSON when given (pythonw has no console), otherwise to stdout.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
INSTALL_MARKER = "apex-install.json"      # written by Setup.exe: {"kind": "installer", ...}

# Personal settings and saved state. Never shipped, never replaced by an upgrade.
PERSONAL_FILES = (
    "ore_config.json", "speedwall.json", "betty.json", "keybinds.json", "launcher.json",
    "power_presets.json", "native_dash.json", "verseguide.json", "nav_pois.json",
    "poi_cache.json", "qrf.json", "wingman.json", "dash_extras.json", "overlay_layout.json",
    "refinery_jobs.json", "org_relay.json", "tactical_config.json", "uex_cache.json",
    "shard_history.json", "mapping.json", "setup_wizard.json",
)
# Personal folders copied whole on import (.venv is not: the installer brings its own Python).
PERSONAL_DIRS = ("edge-profile", "poi_db", "vosk-model")
MAP_IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp"}

# Things an uninstall removes only when the user chooses "remove my settings".
RUNTIME_FILES = (INSTALL_MARKER, ".runtime_port", ".dash_quit", ".bridge.lock",
                 ".dash_show_request", ".dash_show_ack")
LOG_FILES = ("bridge.log", "launcher.log", "nativedash.log", "ore.log", "sig.log")


def is_installer_install(root: Path = HERE) -> bool:
    """True when this folder was installed by Setup.exe (marker written by the installer)."""
    try:
        data = json.loads((Path(root) / INSTALL_MARKER).read_text(encoding="utf-8-sig"))
        return isinstance(data, dict) and data.get("kind") == "installer"
    except Exception:
        return False


# ------------------------------------------------------------------ personal files
def personal_items(root: Path) -> list[Path]:
    """Existing personal files / folders in a Dash folder."""
    root = Path(root)
    out = []
    for name in PERSONAL_FILES:
        p = root / name
        if p.is_file():
            out.append(p)
    for name in PERSONAL_DIRS:
        p = root / name
        if p.is_dir():
            out.append(p)
    maps = root / "maps"
    if maps.is_dir():
        for p in sorted(maps.rglob("*")):
            if p.is_file() and p.suffix.lower() in MAP_IMAGE_EXT:
                out.append(p)
    for p in sorted(root.glob("vosk-model-*")):
        if p.is_dir():
            out.append(p)
    return out


def looks_like_dash_folder(path: Path) -> bool:
    path = Path(path)
    try:
        return path.is_dir() and ((path / "bridge.py").is_file() or (path / "launcher.pyw").is_file()
                                  or (path / "VERSION").is_file())
    except OSError:
        return False


def _same(a: Path, b: Path) -> bool:
    try:
        return os.path.normcase(str(Path(a).resolve())) == os.path.normcase(str(Path(b).resolve()))
    except OSError:
        return False


def _inside(child: Path, parent: Path) -> bool:
    try:
        c = os.path.normcase(str(Path(child).resolve()))
        p = os.path.normcase(str(Path(parent).resolve())).rstrip("\\/")
        return c == p or c.startswith(p + os.sep) or c.startswith(p + "/") or c.startswith(p + "\\")
    except OSError:
        return False


def candidate_old_folders(extra: list[Path] | None = None, home: Path | None = None,
                          environ: dict | None = None) -> list[Path]:
    """Places where members usually unzipped Apex-Dash-Playtest.zip."""
    env = os.environ if environ is None else environ
    home = Path(home) if home else Path.home()
    bases = [home / "Desktop", home / "Documents", home / "Downloads", home]
    for key in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial"):
        if env.get(key):
            od = Path(env[key])
            bases += [od / "Desktop", od / "Documents", od]
    if env.get("PUBLIC"):
        bases.append(Path(env["PUBLIC"]) / "Desktop")
    names = ("Apex-Dash", "Apex-Dash-Playtest", "Apex Dash", "sc-dash", "Apex-Dash-Playtest/Apex-Dash",
             "Apex-Dash/Apex-Dash")
    out = [Path(e) for e in (extra or []) if str(e).strip()]
    for b in bases:
        for n in names:
            out.append(b / n)
    seen, uniq = set(), []
    for p in out:
        k = os.path.normcase(str(p)).rstrip("\\/")
        if k not in seen:
            seen.add(k)
            uniq.append(p)
    return uniq


def find_old_folders(dest: Path, extra: list[Path] | None = None, home: Path | None = None,
                     environ: dict | None = None) -> list[dict]:
    """Old Dash folders (not this install) that hold at least one personal file, most files first."""
    found = []
    for p in candidate_old_folders(extra, home, environ):
        if not looks_like_dash_folder(p) or _same(p, dest):
            continue
        if _inside(dest, p):
            continue          # never import from a folder that contains this install
        items = personal_items(p)
        if items:
            found.append({"path": str(p), "files": len(items)})
    found.sort(key=lambda d: -d["files"])
    return found


def import_settings(src: Path, dest: Path, overwrite: bool = False) -> dict:
    """Copy personal files from an old Dash folder into this install. Existing files are kept."""
    src, dest = Path(src), Path(dest)
    if not src.is_dir():
        return {"ok": False, "message": "That folder was not found.", "copied": [], "kept": []}
    if _same(src, dest) or _inside(dest, src):
        return {"ok": False, "message": "That is this Dash's own folder.", "copied": [], "kept": []}
    if not looks_like_dash_folder(src) and not personal_items(src):
        return {"ok": False, "message": "That folder does not look like an Apex Dash folder.",
                "copied": [], "kept": []}
    copied, kept, failed = [], [], []
    for item in personal_items(src):
        rel = item.relative_to(src)
        target = dest / rel
        try:
            if item.is_dir():
                for f in sorted(item.rglob("*")):
                    if not f.is_file() or f.is_symlink():
                        continue
                    t = target / f.relative_to(item)
                    r = str((rel / f.relative_to(item)).as_posix())
                    if t.exists() and not overwrite:
                        kept.append(r)
                        continue
                    t.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(f, t)
                    copied.append(r)
                continue
            if item.is_symlink():
                continue
            r = rel.as_posix()
            if target.exists() and not overwrite:
                kept.append(r)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(item, target)
            copied.append(r)
        except OSError:
            failed.append(rel.as_posix())
    ok = not failed
    if copied:
        msg = f"Copied {len(copied)} settings file(s) from {src}."
    elif kept:
        msg = "Your settings were already here, so nothing was changed."
    else:
        msg = "No settings were found in that folder."
    return {"ok": ok, "message": msg, "copied": copied, "kept": kept, "failed": failed, "from": str(src)}


def remove_settings(root: Path) -> dict:
    """Uninstall with 'remove my settings': delete personal files, logs and runtime files of this install."""
    root = Path(root)
    removed = 0
    for p in personal_items(root):
        try:
            if p.is_dir():
                shutil.rmtree(p, ignore_errors=True)
            else:
                p.unlink()
            removed += 1
        except OSError:
            pass
    for name in RUNTIME_FILES + LOG_FILES:
        try:
            (root / name).unlink()
        except OSError:
            pass
    for d in ("_update-backup", "certs"):
        shutil.rmtree(root / d, ignore_errors=True)
    return {"ok": True, "removed": removed}


# ------------------------------------------------------------------ closing the Dash
PROTECTED = ("starcitizen", "rsi launcher", "rsilauncher")


def classify_dash_processes(procs: list[dict], root: Path) -> list[int]:
    """PIDs of this install's Dash processes, the launcher included. Never Star Citizen / RSI Launcher."""
    root_s = os.path.normcase(str(Path(root).resolve())).replace("\\", "/").rstrip("/")
    pids = []
    for p in procs or []:
        cl = str(p.get("CommandLine") or "")
        low = os.path.normcase(cl).replace("\\", "/")
        name = str(p.get("Name") or "").lower()
        try:
            pid = int(p.get("ProcessId"))
        except Exception:
            continue
        if any(x in low or x in name for x in PROTECTED):
            continue
        if root_s not in low:
            continue
        if "msedge" in name or "msedge.exe" in low:
            if "edge-profile" in low and "--app=" in low:
                pids.append(pid)
            continue
        if "python" not in (name or low):
            continue
        if any(s in low for s in ("bridge.py", "nativedash.py", "launcher.pyw", "-m target_ocr")):
            pids.append(pid)
    return pids


def _list_processes() -> list[dict]:
    if os.name == "nt":
        cmd = ["powershell", "-NoProfile", "-NonInteractive", "-Command",
               "Get-CimInstance Win32_Process | Select-Object ProcessId,ParentProcessId,Name,CommandLine | ConvertTo-Json -Compress"]
        out = subprocess.check_output(cmd, creationflags=0x08000000, timeout=30)
        data = json.loads(out.decode("utf-8", "ignore") or "[]")
        return data if isinstance(data, list) else [data]
    res = []
    for d in Path("/proc").iterdir():
        if not d.name.isdigit():
            continue
        try:
            cl = (d / "cmdline").read_bytes().replace(b"\0", b" ").decode("utf-8", "ignore")
            name = (d / "comm").read_text().strip()
        except Exception:
            continue
        res.append({"ProcessId": int(d.name), "CommandLine": cl, "Name": name})
    return res


def _kill(pid: int) -> None:
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, creationflags=0x08000000)
    else:
        try:
            os.kill(pid, 15)
        except OSError:
            pass


def _alive(pid: int) -> bool:
    if os.name == "nt":
        try:
            out = subprocess.check_output(["tasklist", "/FI", f"PID eq {pid}", "/NH", "/FO", "CSV"],
                                          creationflags=0x08000000, timeout=15).decode("utf-8", "ignore")
            return f'"{pid}"' in out
        except Exception:
            return False
    try:
        os.kill(pid, 0)
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] != "Z"
    except Exception:
        return False


def _runtime_port(root: Path) -> int | None:
    try:
        p = int(json.loads((Path(root) / ".runtime_port").read_text(encoding="utf-8")).get("port"))
        return p if 0 < p < 65536 else None
    except Exception:
        return None


def _graceful_stop(root: Path) -> bool:
    """POST /api/shutdown on this install's own bridge (it writes .dash_quit so the launcher exits too)."""
    port = _runtime_port(root)
    if not port:
        return False
    try:
        import apex_instance
        if apex_instance.is_our_dash(port, root) != "same":
            return False
    except Exception:
        pass
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{port}/api/shutdown", data=b"", method="POST")
        with urllib.request.urlopen(req, timeout=3):
            return True
    except Exception:
        return False


def close_dash(root: Path = HERE, timeout: float = 12.0, list_procs=_list_processes, kill=_kill,
               alive=_alive, graceful=_graceful_stop, sleep=time.sleep) -> dict:
    """Close this install's Dash cleanly. Returns {"ok", "was_running", "forced"}."""
    root = Path(root)
    try:
        pids = classify_dash_processes(list_procs(), root)
    except Exception:
        pids = []
    if not pids:
        return {"ok": True, "was_running": False, "forced": []}
    graceful(root)
    end = time.time() + timeout
    while time.time() < end:
        left = [p for p in pids if alive(p)]
        if not left:
            break
        sleep(0.5)
    forced = []
    try:
        # anything of this install still running (and anything that restarted meanwhile)
        left = sorted(set(p for p in pids if alive(p)) | set(classify_dash_processes(list_procs(), root)))
    except Exception:
        left = [p for p in pids if alive(p)]
    for pid in left:
        kill(pid)
        forced.append(pid)
    if forced:
        sleep(1.0)
    try:
        still = classify_dash_processes(list_procs(), root)
    except Exception:
        still = []
    return {"ok": not still, "was_running": True, "forced": forced}


# ------------------------------------------------------------------ command line
def _arg(argv, name, default=None):
    if name in argv:
        i = argv.index(name)
        if i + 1 < len(argv):
            return argv[i + 1]
    return default


def _args_all(argv, name):
    return [argv[i + 1] for i, a in enumerate(argv) if a == name and i + 1 < len(argv)]


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        return 2
    cmd = argv[0]
    out = _arg(argv, "--out")
    if cmd == "find-old":
        dest = Path(_arg(argv, "--dest", HERE))
        res = {"folders": find_old_folders(dest, _args_all(argv, "--extra"))}
    elif cmd == "import":
        res = import_settings(Path(_arg(argv, "--from", "")), Path(_arg(argv, "--dest", HERE)))
    elif cmd == "close":
        res = close_dash(Path(_arg(argv, "--root", HERE)))
    elif cmd == "remove-settings":
        res = remove_settings(Path(_arg(argv, "--root", HERE)))
    elif cmd == "is-installer":
        res = {"installer": is_installer_install(Path(_arg(argv, "--root", HERE)))}
    else:
        return 2
    text = json.dumps(res, indent=1)
    if out:
        Path(out).write_text(text, encoding="utf-8")
    else:
        try:
            print(text)
        except Exception:
            pass
    return 0 if res.get("ok", True) else 1


if __name__ == "__main__":
    sys.exit(main())
