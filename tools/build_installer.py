#!/usr/bin/env python3
"""Build Apex-Dash-Setup.exe (the one-click Windows installer).

  python tools/build_installer.py [--out dist] [--iscc PATH] [--cache DIR]

What it does:
  1. Exports the files git would ship (same exclusions as tools/release.ps1: tests/, maps/**/*.json)
     and runs the release safety scan on them.
  2. Downloads a private Python 3.13 for Windows (python-build-standalone, includes tkinter) and the
     Windows wheels for every package the Dash uses, and puts them into staging/python.
  3. Compiles installer/apexdash.iss with Inno Setup (ISCC.exe) into <out>/Apex-Dash-Setup.exe.

Runs on Windows, or on Linux/macOS with Inno Setup installed under Wine.
Nothing is published. Downloads are cached, and versions are pinned for repeatable builds.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import subprocess
import sys
import tarfile
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

PY_RELEASE = "20261215"
PY_VERSION = "3.13.18"
PY_URL = (f"https://github.com/astral-sh/python-build-standalone/releases/download/{PY_RELEASE}/"
          f"cpython-{PY_VERSION}%2B{PY_RELEASE}-x86_64-pc-windows-msvc-install_only_stripped.tar.gz")
PY_SHA256 = ""   # filled in below after first download check; empty = no check

# Exact versions, so a rebuild gives the same installer.
PACKAGES = [
    "aiohttp==3.14.5", "grpcio==1.86.1", "grpcio-tools==1.86.1", "grpcio-reflection==1.86.1",
    "protobuf==7.37.1", "PySide6_Essentials==6.12.1",
    "mss==10.2.0", "pillow==13.0.0", "numpy==2.6.0", "pytesseract==0.3.13",
    "winrt-runtime==4.2.1", "winrt-Windows.Media.Ocr==4!10.0.28000.3231",
    "winrt-Windows.Graphics.Imaging==4!10.0.28000.3231", "winrt-Windows.Storage.Streams==4!10.0.28000.3231",
    "winrt-Windows.Foundation==4!10.0.28000.3231", "winrt-Windows.Foundation.Collections==4!10.0.28000.3231",
    "winrt-Windows.Globalization==4!10.0.28000.3231",
    "cryptography==51.0.1",
]

EXPORT_EXCLUDES = ["tests", "maps/**/*.json", "installer/staging"]


def log(msg):
    print(f"[installer] {msg}", flush=True)


def download(url: str, dest: Path) -> Path:
    if dest.exists() and dest.stat().st_size > 0:
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    log(f"downloading {url}")
    tmp = dest.with_suffix(dest.suffix + ".part")
    with urllib.request.urlopen(url, timeout=300) as r, open(tmp, "wb") as f:
        shutil.copyfileobj(r, f)
    tmp.replace(dest)
    return dest


def app_file_list(worktree: bool) -> list[str]:
    """Relative paths that ship: tracked files (HEAD, or the working tree) minus the release exclusions."""
    if worktree:
        out = subprocess.run(["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
                             cwd=ROOT, check=True, capture_output=True).stdout.decode("utf-8")
    else:
        out = subprocess.run(["git", "ls-tree", "-r", "--name-only", "-z", "HEAD"],
                             cwd=ROOT, check=True, capture_output=True).stdout.decode("utf-8")
    import fnmatch
    files = []
    for rel in out.split("\0"):
        if not rel:
            continue
        parts = rel.split("/")
        if parts[0] in ("tests", ".github", "installer") or rel.startswith("installer/staging") or rel.startswith("installer/.cache"):
            return_skip = True
        else:
            return_skip = False
        if return_skip:
            continue
        if parts[0] == "maps" and fnmatch.fnmatch(parts[-1], "*.json"):
            continue
        if worktree and not (ROOT / rel).is_file():
            continue
        files.append(rel)
    return files


def export_app(staging: Path, worktree: bool = False) -> None:
    """Copy the shipped app files into staging/app, then run the release safety scan."""
    app = staging / "app"
    if app.exists():
        shutil.rmtree(app)
    app.mkdir(parents=True)
    files = app_file_list(worktree)
    entries = []
    for rel in files:
        if worktree:
            data = (ROOT / rel).read_bytes()
        else:
            data = subprocess.run(["git", "show", f"HEAD:{rel}"], cwd=ROOT, check=True, capture_output=True).stdout
        dst = app / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(data)
        entries.append((rel, data))
    if not worktree:
        dirty = subprocess.run(["git", "status", "--porcelain", "--untracked-files=all"], cwd=ROOT,
                               capture_output=True, text=True).stdout.strip()
        if dirty:
            log("note: there are uncommitted changes; the installer is built from the last commit (HEAD). "
                "Use --worktree to include them.")
    sys.path.insert(0, str(ROOT / "tools"))
    import release_check
    problems = release_check.scan_entries(entries)
    if problems:
        raise SystemExit("Safety scan failed:\n  " + "\n  ".join(problems))
    for must in ("bridge.py", "launcher.pyw", "VERSION", "apex_userdata.py"):
        if must not in files:
            raise SystemExit(f"The app files are missing {must}.")
    log(f"app files: {len(entries)} (safety scan passed)")


def stage_python(staging: Path, cache: Path) -> None:
    tgz = download(PY_URL, cache / f"cpython-{PY_VERSION}-{PY_RELEASE}-win64.tar.gz")
    if PY_SHA256:
        h = hashlib.sha256(tgz.read_bytes()).hexdigest()
        if h != PY_SHA256:
            raise SystemExit("The Python download did not match its checksum.")
    pyroot = staging / "app" / "python"
    if pyroot.exists():
        shutil.rmtree(pyroot)
    tmp = staging / "pytmp"
    if tmp.exists():
        shutil.rmtree(tmp)
    tmp.mkdir()
    with tarfile.open(tgz) as tf:
        tf.extractall(tmp)
    shutil.move(str(tmp / "python"), str(pyroot))
    shutil.rmtree(tmp)
    # trim files the Dash never needs
    for rel in ("include", "libs", "Scripts"):
        shutil.rmtree(pyroot / rel, ignore_errors=True)
    for pat in ("Lib/test", "Lib/idlelib", "Lib/turtledemo", "Lib/ensurepip"):
        shutil.rmtree(pyroot / pat, ignore_errors=True)
    site = pyroot / "Lib" / "site-packages"
    site.mkdir(parents=True, exist_ok=True)
    log("installing Windows packages")
    uv = shutil.which("uv")
    if uv:
        cmd = [uv, "pip", "install", "--target", str(site), "--python-platform", "x86_64-pc-windows-msvc",
               "--python-version", "3.13", "--only-binary=:all:", *PACKAGES]
    else:
        cmd = [sys.executable, "-m", "pip", "install", "--target", str(site), "--platform", "win_amd64",
               "--python-version", "3.13", "--only-binary=:all:", "--upgrade", *PACKAGES]
    subprocess.run(cmd, check=True)
    # drop caches / pip leftovers
    for d in site.rglob("__pycache__"):
        shutil.rmtree(d, ignore_errors=True)
    shutil.rmtree(site / "bin", ignore_errors=True)
    log(f"python staged: {sum(p.stat().st_size for p in pyroot.rglob('*') if p.is_file()) // (1024*1024)} MB")


def find_iscc(given: str | None) -> list[str]:
    if given:
        return [given]
    for name in ("ISCC.exe", "iscc"):
        p = shutil.which(name)
        if p:
            return [p]
    if os.name == "nt":
        for base in (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles"),
                     os.environ.get("LOCALAPPDATA", "") + r"\Programs"):
            if not base:
                continue
            for sub in ("Inno Setup 7", "Inno Setup 6"):
                c = Path(base) / sub / "ISCC.exe"
                if c.exists():
                    return [str(c)]
    wine = shutil.which("wine")
    if wine:
        for c in (Path.home() / ".wine/drive_c/Program Files/Inno Setup 7/ISCC.exe",
                  Path.home() / ".wine/drive_c/Program Files (x86)/Inno Setup 6/ISCC.exe"):
            if c.exists():
                return [wine, str(c)]
    raise SystemExit("Inno Setup compiler (ISCC.exe) was not found. Install Inno Setup 6.3+ or pass --iscc.")


def winpath(p: Path, use_wine: bool) -> str:
    if use_wine and os.name != "nt":
        return subprocess.run(["winepath", "-w", str(p)], check=True, capture_output=True, text=True).stdout.strip()
    return str(p)


def numeric_version(v: str) -> str:
    nums = []
    for part in v.split("-")[0].split("."):
        nums.append(str(int(part)) if part.isdigit() else "0")
    nums = (nums + ["0", "0", "0", "0"])[:4]
    return ".".join(nums)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", default=str(ROOT / "dist"))
    ap.add_argument("--iscc", default=None)
    ap.add_argument("--cache", default=str(ROOT / "installer" / ".cache"))
    ap.add_argument("--version", default=None)
    ap.add_argument("--worktree", action="store_true", help="build from the working tree instead of the last commit")
    a = ap.parse_args(argv)

    version = a.version or (ROOT / "VERSION").read_text(encoding="utf-8-sig").strip().splitlines()[0]
    staging = ROOT / "installer" / "staging"
    staging.mkdir(parents=True, exist_ok=True)
    export_app(staging, a.worktree)
    stage_python(staging, Path(a.cache))

    out = Path(a.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    iscc = find_iscc(a.iscc)
    use_wine = Path(iscc[0]).name == "wine"
    cmd = iscc + [f"/DAppVersion={version}", f"/DSetupVersion={numeric_version(version)}",
                  f"/DStageDir={winpath(staging / 'app', use_wine)}",
                  f"/DOutputDir={winpath(out, use_wine)}",
                  winpath(ROOT / "installer" / "apexdash.iss", use_wine)]
    log("compiling " + " ".join(cmd))
    env = dict(os.environ)
    if use_wine:
        env.setdefault("WINEDEBUG", "-all")
    subprocess.run(cmd, check=True, env=env)
    setup = out / "Apex-Dash-Setup.exe"
    if not setup.exists():
        raise SystemExit("ISCC finished but Apex-Dash-Setup.exe was not created.")
    digest = hashlib.sha256(setup.read_bytes()).hexdigest()
    (out / "Apex-Dash-Setup.exe.sha256").write_text(f"{digest}  Apex-Dash-Setup.exe\n", encoding="utf-8")
    log(f"built {setup} ({setup.stat().st_size / (1024*1024):.1f} MB) sha256 {digest}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
