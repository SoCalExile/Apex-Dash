r"""Find where Star Citizen is installed (LIVE / PTU / EPTU / HOTFIX / TECH-PREVIEW), read-only.

Order:
 1. the folder of the running StarCitizen.exe (process snapshot + QueryFullProcessImageNameW, no PowerShell)
 2. the folder saved in launcher.json "ptu_dir" (CONFIG > STAR CITIZEN 5.0 TELEMETRY > STAR CITIZEN FOLDER)
 3. the RSI Launcher's library folders (%APPDATA%\rsilauncher settings / logs, best effort)
 4. the default folders and fixed drives: <drive>\Roberts Space Industries\StarCitizen,
    <drive>\Program Files\..., <drive>\Games\..., <drive>\StarCitizen, ...
Never writes to the game folders and never returns or logs the telemetry passphrase.
"""
from __future__ import annotations

import json
import os
import re
import string
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
CHANNELS = ("LIVE", "PTU", "EPTU", "HOTFIX", "TECH-PREVIEW")
ATTRIBUTES_REL = Path("user") / "client" / "0" / "Profiles" / "default" / "attributes.xml"
DEFAULT_ROOTS = [r"C:\Program Files\Roberts Space Industries\StarCitizen",
                 r"C:\Program Files (x86)\Roberts Space Industries\StarCitizen"]

_cache: dict = {"t": 0.0, "exe": None}


# ------------------------------------------------------------------ running game
def running_exe_path() -> str | None:
    """Full path of the running StarCitizen.exe, or None. Read-only; cached for 10 s."""
    if sys.platform != "win32":
        return None
    now = time.monotonic()
    if now - _cache["t"] < 10:
        return _cache["exe"]
    exe = None
    try:
        sys.path.insert(0, str(HERE / "vendor"))
        try:
            import make_proto  # type: ignore
        finally:
            sys.path.pop(0)
        exe = make_proto.find_exe_path()
    except Exception:
        exe = None
    _cache.update(t=now, exe=exe)
    return exe


def channel_dir_of_exe(exe: str | None) -> Path | None:
    if not exe:
        return None
    p = Path(exe)
    if p.parent.name.lower() == "bin64":
        return p.parent.parent
    return p.parent


# ------------------------------------------------------------------ helpers
def _is_channel_dir(d: Path) -> bool:
    try:
        return d.is_dir() and ((d / "Bin64").is_dir() or (d / "Game.log").exists() or (d / ATTRIBUTES_REL).exists()
                               or (d / "data.p4k").exists())
    except OSError:
        return False


def channels_under(root: Path) -> list[Path]:
    """Channel folders inside a StarCitizen root (or [root] if root itself is a channel folder)."""
    out: list[Path] = []
    try:
        if root.name.upper() in CHANNELS and _is_channel_dir(root):
            return [root]
        for ch in CHANNELS:
            d = root / ch
            if _is_channel_dir(d):
                out.append(d)
    except OSError:
        pass
    return out


def _fixed_drives() -> list[Path]:
    if os.name != "nt":
        return []
    drives = []
    try:
        import ctypes
        mask = ctypes.windll.kernel32.GetLogicalDrives()
        for i, letter in enumerate(string.ascii_uppercase):
            if mask & (1 << i):
                root = f"{letter}:\\"
                if ctypes.windll.kernel32.GetDriveTypeW(root) == 3:   # DRIVE_FIXED
                    drives.append(Path(root))
    except Exception:
        drives = [Path("C:\\")]
    return drives


# ------------------------------------------------------------------ RSI Launcher libraries
_PATH_RX = re.compile(r'"((?:[A-Za-z]:|\\\\\\\\)[^"\r\n]{2,240})"')


def rsi_launcher_dirs(appdata: str | None = None) -> list[Path]:
    """Library folders mentioned in the RSI Launcher's own files under %APPDATA%\\rsilauncher.

    The exact settings format is not documented, so this reads every small .json/.log/.config file there
    and keeps Windows paths that contain a StarCitizen or "Roberts Space Industries" folder. Missing
    folder or unreadable files are fine: returns []."""
    base = appdata or os.environ.get("APPDATA")
    if not base:
        return []
    top = Path(base) / "rsilauncher"
    if not top.is_dir():
        return []
    found: list[Path] = []
    files: list[Path] = []
    try:
        for p in top.rglob("*"):
            try:
                if p.is_file() and p.suffix.lower() in (".json", ".log", ".config", "") and p.stat().st_size < 8_000_000:
                    files.append(p)
            except OSError:
                continue
            if len(files) > 60:
                break
    except OSError:
        return []
    for p in files:
        try:
            text = p.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        cands: list[str] = []
        if p.suffix.lower() == ".json":
            try:
                cands += list(_json_strings(json.loads(text)))
            except Exception:
                pass
        cands += [m.group(1) for m in _PATH_RX.finditer(text)]
        cands += [m.group(1).replace("\\\\", "\\") for m in _PATH_RX.finditer(text)]
        for c in cands:
            root = _library_root(c)
            if root and root not in found:
                found.append(root)
    return found


def _json_strings(obj):
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, dict):
        for v in obj.values():
            yield from _json_strings(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _json_strings(v)


def _library_root(s: str) -> Path | None:
    """Turn a path found in launcher files into the StarCitizen root folder, if it looks like one."""
    s = s.strip()
    posix = os.name != "nt" and s.startswith("/")
    if not posix:
        s = s.replace("/", "\\")
        if not re.match(r"^[A-Za-z]:\\", s):
            return None
    sep = "/" if posix else "\\"
    parts = [x for x in s.split(sep) if x]
    low = [x.lower() for x in parts]

    def join(n):
        head = sep.join(parts[:n])
        return Path(sep + head) if posix else Path(head + ("\\" if n == 1 else ""))

    if "starcitizen" in low:
        i = len(low) - 1 - low[::-1].index("starcitizen")
        return join(i + 1)
    if "roberts space industries" in low:
        i = low.index("roberts space industries")
        return join(i + 1) / "StarCitizen"
    # a bare library folder
    p = Path(s)
    for sub in (p / "Roberts Space Industries" / "StarCitizen", p / "StarCitizen"):
        try:
            if sub.is_dir():
                return sub
        except OSError:
            pass
    return None


# ------------------------------------------------------------------ drive scan
def scan_roots(drives: list[Path] | None = None) -> list[Path]:
    drives = _fixed_drives() if drives is None else drives
    out: list[Path] = []
    for d in drives:
        for rel in ("Roberts Space Industries/StarCitizen",
                    "Program Files/Roberts Space Industries/StarCitizen",
                    "Program Files (x86)/Roberts Space Industries/StarCitizen",
                    "Games/Roberts Space Industries/StarCitizen",
                    "Games/StarCitizen",
                    "StarCitizen",
                    "Program Files/StarCitizen",
                    "RSI/StarCitizen",
                    "Games/RSI/StarCitizen"):
            p = d / rel
            try:
                if p.is_dir() and p not in out:
                    out.append(p)
            except OSError:
                pass
    return out


# ------------------------------------------------------------------ all channel dirs
def discover_channel_dirs(saved: str | None = None, *, exe: str | None = None, appdata: str | None = None,
                          drives: list[Path] | None = None, include_defaults: bool = True) -> list[tuple[Path, str]]:
    """Ordered, de-duplicated [(channel_dir, how_found)]."""
    out: list[tuple[Path, str]] = []
    seen: set[str] = set()

    def add(d: Path | None, how: str):
        if not d:
            return
        k = os.path.normcase(str(d))
        if k not in seen:
            seen.add(k)
            out.append((d, how))

    manual = manual_dir()
    if manual:
        p = Path(manual)
        if p.name.lower() == "bin64":
            p = p.parent
        if p.is_dir() and p.name.upper() in CHANNELS:
            add(p, "manual")
        for d in channels_under(p):
            add(d, "manual")
        if out:
            return out          # a manual choice overrides automatic detection
    run = channel_dir_of_exe(exe if exe is not None else running_exe_path())
    if run and run.is_dir():
        add(run, "running game")
        for d in channels_under(run.parent):
            add(d, "running game")
    if saved and not manual:
        p = Path(saved)
        if p.name.lower() == "bin64":
            p = p.parent
        for d in channels_under(p):
            add(d, "cached folder")
        if p.is_dir() and p.name.upper() in CHANNELS:
            add(p, "cached folder")
    for lib in rsi_launcher_dirs(appdata):
        for d in channels_under(lib):
            add(d, "RSI Launcher")
    if include_defaults and os.name == "nt":
        for r in DEFAULT_ROOTS:
            for d in channels_under(Path(r)):
                add(d, "default folder")
    for r in scan_roots(drives):
        for d in channels_under(r):
            add(d, "drive scan")
    return out


def best_channel_dir(saved: str | None = None, **kw) -> Path | None:
    """The channel most likely in use: running game first, else the one whose Game.log changed last."""
    dirs = discover_channel_dirs(saved, **kw)
    if not dirs:
        return None
    if dirs[0][1] == "running game":
        return dirs[0][0]
    best, best_m = None, -1.0
    for d, _ in dirs:
        try:
            m = (d / "Game.log").stat().st_mtime
        except OSError:
            m = 0.0
        if m > best_m:
            best, best_m = d, m
    return best


# ------------------------------------------------------------------ launcher.json (saved folder)
def _read_launcher(root: Path = HERE) -> dict:
    try:
        cfg = json.loads((Path(root) / "launcher.json").read_text(encoding="utf-8-sig"))
        return cfg if isinstance(cfg, dict) else {}
    except Exception:
        return {}


def _write_launcher(cfg: dict, root: Path = HERE) -> None:
    f = Path(root) / "launcher.json"
    tmp = f.with_name("launcher.json.tmp")
    tmp.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    os.replace(tmp, f)


def manual_dir(root: Path = HERE) -> str | None:
    """The folder the user picked (CONFIG / UPDATE DASH window), or None for auto.
    launcher.json "ptu_dir" counts as manual when "ptu_dir_manual" is true, or when that key is missing
    (older installs where the user set ptu_dir by hand). Auto-detected folders are cached with
    "ptu_dir_manual": false."""
    cfg = _read_launcher(root)
    v = cfg.get("ptu_dir")
    if not v:
        return None
    if cfg.get("ptu_dir_manual", True):
        return str(v)
    return None


def read_saved_dir(root: Path = HERE) -> str | None:
    """Manual folder if set, else the cached auto-detected folder, else None."""
    m = manual_dir(root)
    if m:
        return m
    v = _read_launcher(root).get("ptu_dir")
    return str(v) if v else None


def normalize_folder(path: str) -> tuple[Path | None, str]:
    """Accept the StarCitizen root, a channel folder (LIVE / PTU / ...), Bin64 or StarCitizen.exe.
    Returns (channel_or_root_folder, error_message)."""
    raw = str(path or "").strip().strip('"').strip()
    if not raw:
        return None, "Type or browse to the Star Citizen folder first."
    p = Path(raw)
    try:
        if p.is_file():
            p = p.parent
    except OSError:
        pass
    if p.name.lower() == "bin64":
        p = p.parent
    if not p.is_dir():
        return None, "That folder doesn't exist. Check the path and try again."
    if p.name.upper() in CHANNELS:
        return p, ""
    if channels_under(p):
        return p, ""
    if (p / "Bin64").is_dir():
        return p, ""
    for sub in (p / "StarCitizen", p / "Roberts Space Industries" / "StarCitizen"):
        if channels_under(sub):
            return sub, ""
    return None, ("That folder doesn't look like Star Citizen. Pick the StarCitizen folder, "
                  "or the LIVE / PTU folder inside it.")


def save_dir(path: str, root: Path = HERE) -> dict:
    """Save a manual Star Citizen folder to launcher.json "ptu_dir", keeping every other key."""
    f = Path(root) / "launcher.json"
    if f.exists():
        try:
            cfg = json.loads(f.read_text(encoding="utf-8-sig"))
            if not isinstance(cfg, dict):
                return {"ok": False, "message": "launcher.json has an unexpected format; nothing was changed."}
        except Exception:
            return {"ok": False, "message": "launcher.json could not be read (it may be damaged); nothing was changed."}
    else:
        cfg = {}
    p, err = normalize_folder(path)
    if err:
        return {"ok": False, "message": err}
    cfg["ptu_dir"] = str(p)
    cfg["ptu_dir_manual"] = True
    _write_launcher(cfg, root)
    return {"ok": True, "message": "Saved. The dash now uses this folder.", "path": str(p)}


def reset_dir(root: Path = HERE) -> dict:
    """Back to automatic detection."""
    cfg = _read_launcher(root)
    cfg.pop("ptu_dir", None)
    cfg.pop("ptu_dir_manual", None)
    try:
        if cfg or (Path(root) / "launcher.json").exists():
            _write_launcher(cfg, root)
    except Exception as e:
        return {"ok": False, "message": f"Could not save ({type(e).__name__})."}
    return {"ok": True, "message": "Back to automatic detection."}


def folder_status(root: Path = HERE, **kw) -> dict:
    """What the CONFIG row shows: path in use, source (manual / auto / not found), channels."""
    m = manual_dir(root)
    if m and Path(m).is_dir():
        chans = channels_under(Path(m))
        return {"mode": "manual", "path": m, "channels": [c.name for c in chans] or [Path(m).name],
                "text": f"{m}  (manual)"}
    dirs = discover_channel_dirs(None, **kw)
    if not dirs:
        return {"mode": "none", "path": "", "channels": [],
                "text": "Star Citizen not found automatically. Tap BROWSE and pick the folder."}
    best = best_channel_dir(None, **kw) or dirs[0][0]
    root_dir = best.parent if best.name.upper() in CHANNELS else best
    chans = sorted({d.name for d, _ in dirs if d.parent == root_dir})
    return {"mode": "auto", "path": str(root_dir), "channels": chans,
            "text": f"{root_dir}  (auto: {dirs[0][1]})"}


def browse_dialog(initial: str | None = None) -> str | None:
    """Native folder picker on the PC. Returns the chosen folder or None."""
    try:
        import tkinter as tk
        from tkinter import filedialog
        r = tk.Tk()
        r.withdraw()
        r.attributes("-topmost", True)
        try:
            p = filedialog.askdirectory(parent=r, title="Pick your StarCitizen folder or the LIVE / PTU folder",
                                        initialdir=initial or None, mustexist=True)
        finally:
            r.destroy()
        return p or None
    except Exception:
        return None


def cache_discovered(root: Path = HERE) -> Path | None:
    """Remember the auto-detected channel in launcher.json (marked as auto) so later starts are instant."""
    m = manual_dir(root)
    if m and Path(m).is_dir():
        return Path(m)
    best = best_channel_dir(None)
    if not best:
        return None
    if any(os.path.normcase(str(best.parent)) == os.path.normcase(r) for r in DEFAULT_ROOTS):
        return best
    cfg = _read_launcher(root)
    try:
        if cfg.get("ptu_dir") != str(best) or cfg.get("ptu_dir_manual") is not False:
            cfg["ptu_dir"] = str(best)
            cfg["ptu_dir_manual"] = False
            _write_launcher(cfg, root)
    except Exception:
        pass
    return best
