"""Apex Dash updater: the logic behind the launcher's UPDATE DASH button.

Two kinds of install are handled automatically:

* Git clone (the developer's PC, a .git folder is present):
  git fetch, then git pull --ff-only on the current branch. If tracked files have
  local changes, the update stops and says so. Nothing is stashed, reset or discarded.
* Zip install (members who extracted Apex-Dash-Playtest.zip):
  the latest GitHub Release is read from the public GitHub API (no login), its
  Apex-Dash-Playtest.zip is downloaded and checked, and its files are copied over the
  install. Personal settings files and .venv are never overwritten. Every file that
  gets replaced is first copied to _update-backup/ so ROLL BACK can put it back.

Afterwards only the Dash processes are restarted (bridge.py, nativedash.py and a
standalone -m target_ocr if one is running). The launcher and Star Citizen are never
touched.

Standard library only, so it also runs before any packages are installed.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath

HERE = Path(__file__).resolve().parent
REPO = "SoCalExile/Apex-Dash"
ASSET_NAME = "Apex-Dash-Playtest.zip"
ZIP_TOP = "Apex-Dash/"
RELEASES_API = f"https://api.github.com/repos/{REPO}/releases?per_page=30"
RELEASES_PAGE = f"https://github.com/{REPO}/releases"
FALLBACK_VERSION = "0.5-beta"
BACKUP_DIR = "_update-backup"
BACKUP_MANIFEST = "manifest.json"
USER_AGENT = "Apex-Dash-Updater"

# Personal files: never overwritten by an update, never shipped.
PERSONAL_FILES = {
    "ore_config.json", "speedwall.json", "betty.json", "keybinds.json", "launcher.json",
    "power_presets.json", "native_dash.json", "verseguide.json", "nav_pois.json",
    "poi_cache.json", "qrf.json", "wingman.json", "dash_extras.json", "overlay_layout.json",
    "refinery_jobs.json", "org_relay.json", "tactical_config.json", "uex_cache.json",
    "shard_history.json", "mapping.json", "attributes.xml",
}
PERSONAL_DIRS = {".venv", "venv", "edge-profile", ".git", BACKUP_DIR, "_old-backups", "poi_db"}
MAP_IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp"}


class UpdateError(Exception):
    """An error whose message is safe and friendly to show to the user."""


# ---------------------------------------------------------------- versions
_VER_RE = re.compile(r"^\s*[vV]?(\d+(?:\.\d+)*)\s*(.*)$")


def parse_version(text):
    """'v0.5.1-beta' -> ((0, 5, 1), 'beta'). Returns None if there is no number."""
    m = _VER_RE.match(str(text or ""))
    if not m:
        return None
    nums = tuple(int(x) for x in m.group(1).split("."))
    label = m.group(2).strip().lstrip("- ").lower()
    return nums, label


def compare_versions(a, b):
    """-1 if a < b, 0 if equal, 1 if a > b. A final release beats its own pre-release
    (0.6 > 0.6-beta). Unknown versions compare as equal so nothing odd is offered."""
    pa, pb = parse_version(a), parse_version(b)
    if pa is None or pb is None:
        return 0
    na, la = pa
    nb, lb = pb
    width = max(len(na), len(nb))
    na = na + (0,) * (width - len(na))
    nb = nb + (0,) * (width - len(nb))
    if na != nb:
        return 1 if na > nb else -1
    if la == lb:
        return 0
    if not la:
        return 1
    if not lb:
        return -1
    return 1 if la > lb else -1


def is_newer(candidate, current):
    return compare_versions(candidate, current) > 0


def display_version(text):
    text = str(text or "").strip()
    return text if text.lower().startswith("v") else "v" + text


def local_version(root=HERE):
    try:
        v = (Path(root) / "VERSION").read_text(encoding="utf-8-sig").strip()
        if v:
            return v.splitlines()[0].strip()
    except OSError:
        pass
    return FALLBACK_VERSION


# ---------------------------------------------------------------- GitHub releases
def _http_get(url, timeout=20, max_bytes=200 * 1024 * 1024):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT,
                                               "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = r.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise UpdateError("The download was larger than expected, so the update was stopped.")
    return data


def pick_latest_release(releases):
    """Newest published release (drafts skipped; pre-releases count, the Dash is a beta)."""
    best = None
    for rel in releases or []:
        if not isinstance(rel, dict) or rel.get("draft"):
            continue
        tag = rel.get("tag_name") or ""
        if parse_version(tag) is None:
            continue
        asset = next((a for a in rel.get("assets") or [] if a.get("name") == ASSET_NAME), None)
        if asset is None:
            continue
        if best is None or is_newer(tag, best["version"]):
            best = {
                "version": tag.lstrip("vV"),
                "tag": tag,
                "name": rel.get("name") or tag,
                "url": asset.get("browser_download_url"),
                "size": asset.get("size"),
                "digest": asset.get("digest"),
                "page": rel.get("html_url") or RELEASES_PAGE,
            }
    return best


def pick_latest_setup_release(releases):
    """Newest published release that has the Windows installer (Setup.exe) attached."""
    best = None
    for rel in releases or []:
        if not isinstance(rel, dict) or rel.get("draft"):
            continue
        tag = rel.get("tag_name") or ""
        if parse_version(tag) is None:
            continue
        asset = next((a for a in rel.get("assets") or [] if a.get("name") == SETUP_ASSET_NAME), None)
        if asset is None:
            continue
        if best is None or is_newer(tag, best["version"]):
            best = {
                "version": tag.lstrip("vV"),
                "tag": tag,
                "name": rel.get("name") or tag,
                "url": asset.get("browser_download_url"),
                "size": asset.get("size"),
                "digest": asset.get("digest"),
                "page": rel.get("html_url") or RELEASES_PAGE,
            }
    return best


def _releases(fetch):
    try:
        raw = fetch(RELEASES_API)
    except urllib.error.HTTPError as e:
        if e.code == 403:
            raise UpdateError("GitHub is limiting update checks right now. Please try again in a little while.")
        raise UpdateError(f"GitHub answered with an error ({e.code}). Please try again later.")
    except (urllib.error.URLError, socket.timeout, OSError):
        raise UpdateError("Could not reach GitHub. Check your internet connection and try again.")
    try:
        return json.loads(raw.decode("utf-8"))
    except Exception:
        raise UpdateError("GitHub sent an answer the updater could not read. Please try again later.")


def latest_setup_release(fetch=_http_get):
    rel = pick_latest_setup_release(_releases(fetch))
    if rel is None:
        raise UpdateError("No installer download was found on GitHub.")
    return rel


def latest_release(fetch=_http_get):
    try:
        raw = fetch(RELEASES_API)
    except urllib.error.HTTPError as e:
        if e.code == 403:
            raise UpdateError("GitHub is limiting update checks right now. Please try again in a little while.")
        raise UpdateError(f"GitHub answered with an error ({e.code}). Please try again later.")
    except (urllib.error.URLError, socket.timeout, OSError):
        raise UpdateError("Could not reach GitHub. Check your internet connection and try again.")
    try:
        releases = json.loads(raw.decode("utf-8"))
    except Exception:
        raise UpdateError("GitHub sent an answer the updater could not read. Please try again later.")
    rel = pick_latest_release(releases)
    if rel is None:
        raise UpdateError("No downloadable release was found on GitHub.")
    return rel


def check_for_update(root=HERE, fetch=_http_get):
    """Returns (current_version, latest_release, update_available)."""
    cur = local_version(root)
    if is_installer_install(root) and not is_git_clone(root):
        rel = latest_setup_release(fetch)
        return cur, rel, is_newer(rel["version"], cur)
    rel = latest_release(fetch)
    return cur, rel, is_newer(rel["version"], cur)


# ---------------------------------------------------------------- install kind
INSTALL_MARKER = "apex-install.json"     # written by Setup.exe
SETUP_ASSET_NAME = "Apex-Dash-Setup.exe"


def is_git_clone(root=HERE):
    return (Path(root) / ".git").exists()


def is_installer_install(root=HERE):
    """True when this folder was installed with Setup.exe (apex-install.json marker)."""
    try:
        data = json.loads((Path(root) / INSTALL_MARKER).read_text(encoding="utf-8-sig"))
        return isinstance(data, dict) and data.get("kind") == "installer"
    except Exception:
        return False


def _git(root, *args, runner=subprocess.run, timeout=120):
    flags = 0x08000000 if os.name == "nt" else 0  # CREATE_NO_WINDOW
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", GIT_ASKPASS="", GCM_INTERACTIVE="never")
    try:
        return runner(["git", *args], cwd=str(root), capture_output=True, text=True,
                      timeout=timeout, creationflags=flags, env=env)
    except FileNotFoundError:
        raise UpdateError("Git is not installed, so this copy can't update itself from GitHub.")
    except subprocess.TimeoutExpired:
        raise UpdateError("Git took too long to answer. Check your internet connection and try again.")


def git_dirty_files(root=HERE, runner=subprocess.run):
    """Tracked files with uncommitted changes (staged or not). Untracked files don't count."""
    r = _git(root, "status", "--porcelain", "--untracked-files=no", runner=runner)
    if r.returncode != 0:
        raise UpdateError("Git could not read the state of this folder.")
    out = []
    for line in (r.stdout or "").splitlines():
        if len(line) > 3 and line[:2] != "??":
            out.append(line[3:].strip())
    return out


def git_update(root=HERE, runner=subprocess.run, say=lambda m: None):
    dirty = git_dirty_files(root, runner)
    if dirty:
        names = ", ".join(dirty[:6]) + (" ..." if len(dirty) > 6 else "")
        raise UpdateError("Update stopped: some Dash files were changed on this PC and not saved to git yet "
                          f"({names}). Nothing was changed. Save or commit those changes first, then try again.")
    br = _git(root, "rev-parse", "--abbrev-ref", "HEAD", runner=runner)
    branch = (br.stdout or "").strip()
    if br.returncode != 0 or not branch or branch == "HEAD":
        raise UpdateError("This copy is not on a git branch, so it can't be updated automatically.")
    say(f"Checking GitHub for updates ({branch})...")
    f = _git(root, "fetch", "origin", runner=runner)
    if f.returncode != 0:
        raise UpdateError("Could not reach GitHub to check for updates. Check your internet connection.")
    up = _git(root, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}", runner=runner)
    if up.returncode != 0:
        raise UpdateError(f"The '{branch}' branch is not linked to GitHub, so it can't be updated automatically.")
    before = (_git(root, "rev-parse", "HEAD", runner=runner).stdout or "").strip()
    say("Downloading the newest files...")
    p = _git(root, "pull", "--ff-only", runner=runner)
    if p.returncode != 0:
        msg = (p.stderr or "") + (p.stdout or "")
        if "Not possible to fast-forward" in msg or "diverg" in msg.lower():
            raise UpdateError("Update stopped: this PC and GitHub both have changes that don't match. "
                              "Nothing was changed. This needs a manual merge.")
        if "would be overwritten" in msg:
            raise UpdateError("Update stopped: the update would overwrite files in this folder. Nothing was changed.")
        raise UpdateError("Git could not update this folder. Nothing was changed.")
    after = (_git(root, "rev-parse", "HEAD", runner=runner).stdout or "").strip()
    return {"changed": before != after, "branch": branch, "before": before, "after": after}


# ---------------------------------------------------------------- zip install
def is_personal(relpath):
    """True for files an update must never write or overwrite."""
    rel = str(relpath).replace("\\", "/").strip("/")
    parts = [p for p in rel.split("/") if p]
    if not parts:
        return True
    low = [p.lower() for p in parts]
    if low[0] in PERSONAL_DIRS or ".git" in low:
        return True
    if any(p.startswith("_deploy-backup") for p in low):
        return True
    name = low[-1]
    if name in PERSONAL_FILES or name.endswith(".log") or ".bak" in name:
        return True
    if low[0] == "maps" and os.path.splitext(name)[1] in MAP_IMAGE_EXT:
        return True
    if name.startswith(".env"):
        return True
    return False


def safe_members(zf):
    """Yield (zipinfo, relative path) for files under Apex-Dash/, refusing unsafe paths."""
    names = zf.namelist()
    tops = {n.split("/", 1)[0] + "/" for n in names if n}
    strip = ZIP_TOP if tops == {ZIP_TOP} else ""
    if not strip and any("/" in n for n in names):
        raise UpdateError("The downloaded update has an unexpected layout, so it was not installed.")
    for info in zf.infolist():
        n = info.filename
        if n.endswith("/"):
            continue
        rel = n[len(strip):] if strip else n
        pp = PurePosixPath(rel)
        if (not rel or pp.is_absolute() or ".." in pp.parts or "\\" in rel or ":" in rel
                or rel.startswith("/")):
            raise UpdateError("The downloaded update contains an unsafe file path, so it was not installed.")
        if (info.external_attr >> 16) & 0o170000 == 0o120000:  # symlink
            continue
        yield info, rel


def verify_zip(path, release=None):
    path = Path(path)
    if release and release.get("size") and path.stat().st_size != int(release["size"]):
        raise UpdateError("The download was incomplete. Please try the update again.")
    digest = (release or {}).get("digest") or ""
    if digest.startswith("sha256:"):
        h = hashlib.sha256(path.read_bytes()).hexdigest()
        if h.lower() != digest.split(":", 1)[1].lower():
            raise UpdateError("The download did not match GitHub's checksum. Please try the update again.")
    if not zipfile.is_zipfile(path):
        raise UpdateError("The downloaded update is not a valid zip file. Please try again.")
    with zipfile.ZipFile(path) as zf:
        bad = zf.testzip()
        if bad is not None:
            raise UpdateError("The downloaded update is damaged. Please try again.")
        files = [rel for _, rel in safe_members(zf)]
    for must in ("bridge.py", "launcher.pyw"):
        if must not in files:
            raise UpdateError("The downloaded update is missing Dash files, so it was not installed.")
    return files


def download_release(release, dest, fetch=_http_get, say=lambda m: None):
    if not release.get("url"):
        raise UpdateError("The latest release has no download file.")
    say(f"Downloading {display_version(release['version'])}...")
    try:
        data = fetch(release["url"], timeout=120)
    except UpdateError:
        raise
    except Exception:
        raise UpdateError("The download failed. Check your internet connection and try again.")
    Path(dest).write_bytes(data)
    verify_zip(dest, release)
    return Path(dest)


def _backup_root(root):
    return Path(root) / BACKUP_DIR


def apply_zip(zip_path, root=HERE, from_version=None, to_version=None, say=lambda m: None):
    """Copy the zip's files over the install, keeping personal files and a rollback copy."""
    root = Path(root)
    verify_zip(zip_path)
    staging = root / (BACKUP_DIR + ".new")
    if staging.exists():
        shutil.rmtree(staging)
    (staging / "files").mkdir(parents=True)
    replaced, added, skipped = [], [], []
    say("Installing the update...")
    try:
        with zipfile.ZipFile(zip_path) as zf:
            for info, rel in safe_members(zf):
                if is_personal(rel):
                    skipped.append(rel)
                    continue
                dest = root / rel
                data = zf.read(info)
                if dest.exists():
                    if dest.is_dir():
                        skipped.append(rel)
                        continue
                    if dest.read_bytes() == data:
                        continue
                    b = staging / "files" / rel
                    b.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(dest, b)
                    replaced.append(rel)
                else:
                    added.append(rel)
                dest.parent.mkdir(parents=True, exist_ok=True)
                tmp = dest.with_name(dest.name + ".update-tmp")
                tmp.write_bytes(data)
                os.replace(tmp, dest)
        manifest = {"from_version": from_version or local_version(root), "to_version": to_version,
                    "time": time.strftime("%Y-%m-%d %H:%M:%S"), "replaced": replaced, "added": added}
        (staging / BACKUP_MANIFEST).write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    except Exception as e:
        for rel in replaced:
            b = staging / "files" / rel
            if b.exists():
                shutil.copy2(b, root / rel)
        for rel in added:
            try:
                (root / rel).unlink()
            except OSError:
                pass
        shutil.rmtree(staging, ignore_errors=True)
        if isinstance(e, UpdateError):
            raise
        if isinstance(e, PermissionError):
            raise UpdateError("Windows would not let the updater replace a file. Close the Dash and try again.")
        raise UpdateError(f"The update could not be installed ({type(e).__name__}). Your previous files were put back.")
    backup = _backup_root(root)
    if backup.exists():
        shutil.rmtree(backup)
    staging.rename(backup)
    return {"replaced": replaced, "added": added, "skipped": skipped}


def rollback_available(root=HERE):
    return (_backup_root(root) / BACKUP_MANIFEST).exists()


def rollback_info(root=HERE):
    try:
        return json.loads((_backup_root(root) / BACKUP_MANIFEST).read_text(encoding="utf-8"))
    except Exception:
        return None


def rollback(root=HERE, say=lambda m: None):
    """Undo the last zip update: restore replaced files, remove files the update added."""
    root = Path(root)
    info = rollback_info(root)
    if not info:
        raise UpdateError("There is no previous version saved to roll back to.")
    backup = _backup_root(root)
    say("Putting the previous version back...")
    for rel in info.get("replaced", []):
        if is_personal(rel):
            continue
        b = backup / "files" / rel
        if b.exists():
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(b, root / rel)
    for rel in info.get("added", []):
        if is_personal(rel):
            continue
        try:
            (root / rel).unlink()
        except OSError:
            pass
    shutil.rmtree(backup, ignore_errors=True)
    return info


# ---------------------------------------------------------------- restarting the Dash
def _ps_list_processes():
    cmd = ["powershell", "-NoProfile", "-NonInteractive", "-Command",
           "Get-CimInstance Win32_Process | Select-Object ProcessId,ParentProcessId,Name,CommandLine | ConvertTo-Json -Compress"]
    out = subprocess.check_output(cmd, creationflags=0x08000000, timeout=30)
    data = json.loads(out.decode("utf-8", "ignore") or "[]")
    return data if isinstance(data, list) else [data]


def _linux_list_processes():
    res = []
    for d in Path("/proc").iterdir():
        if not d.name.isdigit():
            continue
        try:
            cl = (d / "cmdline").read_bytes().replace(b"\0", b" ").decode("utf-8", "ignore")
            stat = (d / "stat").read_text()
            ppid = int(stat.rsplit(")", 1)[1].split()[1])
        except Exception:
            continue
        res.append({"ProcessId": int(d.name), "ParentProcessId": ppid, "CommandLine": cl})
    return res


def classify_processes(procs, root=HERE):
    """Pick out this install's Dash processes. Never matches the launcher, Star Citizen or the RSI Launcher."""
    root_s = str(Path(root)).replace("\\", "/").lower().rstrip("/")
    found = {"bridge": [], "native": [], "ocr": [], "edge": []}
    for p in procs:
        cl = (p.get("CommandLine") or "")
        low = cl.replace("\\", "/").lower()
        name = (p.get("Name") or "").lower()
        pid = int(p.get("ProcessId"))
        if "launcher.pyw" in low or "starcitizen" in low or "rsi launcher" in low:
            continue
        in_root = root_s in low
        if "msedge" in name or "msedge.exe" in low:
            if in_root and "edge-profile" in low and "--app=" in low:
                found["edge"].append(pid)
            continue
        if "python" not in (name or low):
            continue
        if not in_root and (re.search(r"[a-z]:/", low) or re.search(r"(^|\s)/", low)):
            continue  # an absolute path outside this install: another copy of the Dash
        if re.search(r"(^|[\s/\"])bridge\.py(\s|\"|$)", low):
            found["bridge"].append(pid)
        elif re.search(r"(^|[\s/\"])nativedash\.py(\s|\"|$)", low):
            found["native"].append(pid)
        elif re.search(r"-m\s+target_ocr(\s|$)", low):
            found["ocr"].append(pid)
    return found


def _port_up(port):
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.3):
            return True
    except OSError:
        return False


def _launcher_cfg(root):
    cfg = {"port": 8765, "ptu_dir": "", "edge_x": 0, "edge_y": 1440, "edge_w": 2560, "edge_h": 720,
           "dash_window": "auto", "native_topmost": True, "ore_ocr": True,
           "edge_exe": [r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
                        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"]}
    try:
        cfg.update(json.loads((Path(root) / "launcher.json").read_text(encoding="utf-8-sig")))
    except Exception:
        pass
    return cfg


def _pythonw(root):
    root = Path(root)
    for c in (root / "python" / "pythonw.exe", root / ".venv" / "Scripts" / "pythonw.exe",
              root / ".venv" / "bin" / "python"):
        if c.exists():
            return str(c)
    return sys.executable


def _kill(pid):
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, creationflags=0x08000000)
    else:
        try:
            os.kill(pid, 15)
        except OSError:
            pass


def _spawn(args, root, logname):
    flags = 0x08000000 if os.name == "nt" else 0
    out = open(Path(root) / logname, "a", encoding="utf-8")
    subprocess.Popen(args, cwd=str(root), stdout=out, stderr=subprocess.STDOUT, creationflags=flags)


def restart_dash(root=HERE, say=lambda m: None, list_procs=None, kill=_kill, spawn=_spawn, sleep=time.sleep):
    """Stop and start only this install's Dash processes, the same way the launcher starts them."""
    root = Path(root)
    list_procs = list_procs or (_ps_list_processes if os.name == "nt" else _linux_list_processes)
    say("Restarting the Dash...")
    try:
        procs = list_procs()
    except Exception:
        procs = []
    found = classify_processes(procs, root)
    parents = {}
    for p in procs:
        try:
            parents[int(p["ProcessId"])] = int(p.get("ParentProcessId") or 0)
        except Exception:
            pass
    bridge_pids = set(found["bridge"])
    # the OCR worker is normally a child of the bridge and stops with it
    lone_ocr = [p for p in found["ocr"] if parents.get(p) not in bridge_pids]
    was_running = bool(found["bridge"] or found["native"] or found["edge"])
    killed = found["native"] + found["bridge"] + lone_ocr + found["edge"]
    for pid in killed:
        kill(pid)
    cfg = _launcher_cfg(root)
    port = int(cfg.get("port", 8765))
    try:   # the bridge may have moved to the next port if another app owned this one
        import apex_instance
        port = apex_instance.current_port(root, port)
    except Exception:
        pass
    for _ in range(40):
        if not _port_up(port):
            break
        sleep(0.25)
    if not was_running:
        return {"restarted": False, "killed": killed}
    py = _pythonw(root)
    cmd = [py, str(root / "bridge.py"), "--port", str(port)]
    if cfg.get("ptu_dir"):
        cmd += ["--ptu-dir", str(cfg["ptu_dir"])]
    if cfg.get("ore_ocr", True):
        cmd.append("--ore-ocr")
    if found["bridge"]:
        spawn(cmd, root, "bridge.log")
        for _ in range(60):
            try:
                import apex_instance
                if apex_instance.find_running_dash(root, port)[0]:
                    break
            except Exception:
                if _port_up(port):
                    break
            sleep(0.5)
        try:
            import apex_instance
            port = apex_instance.current_port(root, port)
        except Exception:
            pass
    if found["native"]:
        args = [py, str(root / "nativedash.py"), "--port", str(port), "--x", str(cfg["edge_x"]),
                "--y", str(cfg["edge_y"]), "--w", str(cfg["edge_w"]), "--h", str(cfg["edge_h"])]
        if not cfg.get("native_topmost", True):
            args.append("--no-topmost")
        spawn(args, root, "nativedash.log")
    elif found["edge"]:
        exe = next((e for e in cfg["edge_exe"] if Path(e).exists()), None)
        if exe:
            url = f"http://127.0.0.1:{port}/?layout=edge&nosplash=1"
            spawn([exe, f"--app={url}", f"--user-data-dir={root / 'edge-profile'}", "--no-first-run",
                   f"--window-position={cfg['edge_x']},{cfg['edge_y']}",
                   f"--window-size={cfg['edge_w']},{cfg['edge_h']}"], root, "launcher.log")
    if lone_ocr:
        spawn([py, "-m", "target_ocr", "--worker"], root, "launcher.log")
    return {"restarted": True, "killed": killed, "native": bool(found["native"]), "edge": bool(found["edge"])}


# ---------------------------------------------------------------- installer installs
def download_setup(release, dest, fetch=_http_get, say=lambda m: None):
    """Download Setup.exe from the release and check its size, checksum and that it is a Windows program."""
    if not release.get("url"):
        raise UpdateError("The latest release has no installer download.")
    say(f"Downloading {display_version(release['version'])}...")
    try:
        data = fetch(release["url"], timeout=300, max_bytes=600 * 1024 * 1024)
    except UpdateError:
        raise
    except Exception:
        raise UpdateError("The download failed. Check your internet connection and try again.")
    dest = Path(dest)
    dest.write_bytes(data)
    if release.get("size") and dest.stat().st_size != int(release["size"]):
        raise UpdateError("The download was incomplete. Please try the update again.")
    digest = release.get("digest") or ""
    if digest.startswith("sha256:"):
        if hashlib.sha256(data).hexdigest().lower() != digest.split(":", 1)[1].lower():
            raise UpdateError("The download did not match GitHub's checksum. Please try the update again.")
    if not data.startswith(b"MZ"):
        raise UpdateError("The downloaded installer is damaged. Please try the update again.")
    return dest


def launch_setup(setup_path, root=HERE, spawn=None):
    """Start Setup.exe silently, outside the Dash's process group, so it keeps running after the Dash closes.

    Setup.exe closes this install's Dash itself, replaces the program files, keeps every settings
    file and starts the Dash again (/RELAUNCHDASH=1)."""
    setup_path = Path(setup_path)
    args = [str(setup_path), "/SILENT", "/SP-", "/NORESTART", "/SUPPRESSMSGBOXES", "/RELAUNCHDASH=1",
            f"/DIR={Path(root)}", f"/LOG={setup_path.parent / 'setup-update.log'}"]
    if spawn is not None:
        spawn(args)
        return args
    flags = 0
    if os.name == "nt":
        # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP | CREATE_BREAKAWAY_FROM_JOB
        flags = 0x00000008 | 0x00000200 | 0x01000000
    try:
        subprocess.Popen(args, cwd=str(setup_path.parent), close_fds=True, creationflags=flags)
    except OSError:
        if os.name != "nt":
            raise
        # The job refused breakaway: ask the WMI service to start Setup.exe, so it is not part of the Dash.
        line = subprocess.list2cmdline(args).replace("'", "''")
        subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                        "Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments "
                        "@{CommandLine='" + line + "'} | Out-Null"],
                       check=True, capture_output=True, creationflags=0x08000000, timeout=60)
    return args


def update_dir():
    d = Path(tempfile.gettempdir()) / "ApexDashSetup"
    d.mkdir(parents=True, exist_ok=True)
    return d


def perform_installer_update(root=HERE, say=lambda m: None, fetch=_http_get, launch=launch_setup):
    root = Path(root)
    cur = local_version(root)
    rel = latest_setup_release(fetch)
    if not is_newer(rel["version"], cur):
        return {"ok": True, "changed": False,
                "message": f"The Dash is already up to date ({display_version(cur)})."}
    setup = download_setup(rel, update_dir() / SETUP_ASSET_NAME, fetch=fetch, say=say)
    say("Installing the update. The Dash will close and open again by itself...")
    launch(setup, root)
    return {"ok": True, "changed": True, "installer_started": True,
            "message": f"Installing {display_version(rel['version'])}. The Dash will close and open again "
                       "by itself. Your settings are kept."}


# ---------------------------------------------------------------- one-click flows
def perform_update(root=HERE, say=lambda m: None, fetch=_http_get, runner=subprocess.run, restart=True,
                   restart_fn=None):
    """The UPDATE DASH click. Returns a dict with 'ok', 'message', 'changed'."""
    root = Path(root)
    restart_fn = restart_fn or restart_dash
    cur = local_version(root)
    if is_git_clone(root):
        res = git_update(root, runner=runner, say=say)
        new = local_version(root)
        if not res["changed"]:
            return {"ok": True, "changed": False,
                    "message": f"The Dash is already up to date ({display_version(new)}, branch {res['branch']})."}
        if restart:
            restart_fn(root, say=say)
        return {"ok": True, "changed": True,
                "message": f"Updated to {display_version(new)} (branch {res['branch']}). Your settings were kept."}
    if is_installer_install(root):
        return perform_installer_update(root, say=say, fetch=fetch)
    rel = latest_release(fetch)
    if not is_newer(rel["version"], cur):
        return {"ok": True, "changed": False,
                "message": f"The Dash is already up to date ({display_version(cur)})."}
    with tempfile.TemporaryDirectory() as td:
        zp = Path(td) / ASSET_NAME
        download_release(rel, zp, fetch=fetch, say=say)
        apply_zip(zp, root, from_version=cur, to_version=rel["version"], say=say)
    if restart:
        restart_fn(root, say=say)
    return {"ok": True, "changed": True,
            "message": f"Updated to {display_version(rel['version'])}. Your settings were kept. "
                       "If something looks wrong, use ROLL BACK."}


def perform_rollback(root=HERE, say=lambda m: None, restart=True, restart_fn=None):
    restart_fn = restart_fn or restart_dash
    info = rollback(root, say=say)
    if restart:
        restart_fn(root, say=say)
    v = info.get("from_version") or local_version(root)
    return {"ok": True, "changed": True,
            "message": f"Rolled back to {display_version(v)}. Your settings were kept."}
