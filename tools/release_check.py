#!/usr/bin/env python3
"""Safety scan for Apex Dash releases (used by tools/release.ps1, runs on Windows and Linux).

  python tools/release_check.py repo [--root DIR]
      Checks the files git would ship (tracked files, plus anything staged):
      no personal settings, backups or logs by name, and no webhook URLs, tokens or keys in the content.
  python tools/release_check.py zip PATH
      Checks a built Apex-Dash-Playtest.zip the same way, and that it has the Apex-Dash/ top folder.

Exit code 0 = clean, 1 = problems found (listed on screen). Secret values are never printed,
only the file and the kind of secret.
"""
from __future__ import annotations

import argparse
import fnmatch
import re
import subprocess
import sys
import zipfile
from pathlib import Path, PurePosixPath

PERSONAL_NAMES = {
    "ore_config.json", "speedwall.json", "betty.json", "keybinds.json", "launcher.json",
    "power_presets.json", "native_dash.json", "verseguide.json", "nav_pois.json",
    "poi_cache.json", "qrf.json", "wingman.json", "dash_extras.json", "overlay_layout.json",
    "refinery_jobs.json", "org_relay.json", "tactical_config.json", "uex_cache.json",
    "shard_history.json", "mapping.json", "attributes.xml",
}
PERSONAL_DIRS = {".venv", "venv", "edge-profile", ".git", "_update-backup", "_old-backups", "poi_db",
                 "__pycache__", "_try", "dev"}
MAP_IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp"}
BACKUP_PATTERNS = ["*.bak*", "*.orig", "*.rej", "*.pre-*", "*.tmp", "*~"]

SECRET_PATTERNS = [
    ("Discord webhook URL", re.compile(
        r"discord(?:app)?\.com/api/(?:v\d+/)?webhooks/\d{5,}/[A-Za-z0-9_-]{20,}", re.I)),
    ("Discord webhook URL", re.compile(
        r"(?:ptb\.|canary\.)discord(?:app)?\.com/api/(?:v\d+/)?webhooks/\d{5,}/[A-Za-z0-9_-]{20,}", re.I)),
    ("Discord bot token", re.compile(r"\b[MNO][A-Za-z\d_-]{23,}\.[\w-]{6}\.[\w-]{27,}\b")),
    ("GitHub token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{30,}\b|\bgithub_pat_[A-Za-z0-9_]{30,}\b")),
    ("AWS access key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("private key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("Slack token", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b")),
    ("OpenAI-style API key", re.compile(r"\bsk-[A-Za-z0-9_-]{32,}\b")),
    ("Cloudflare API token assignment", re.compile(
        r"(?i)\b(?:api_token|cloudflare_api_token|cf_api_token)\b\s*[:=]\s*[\"'][A-Za-z0-9_-]{30,}[\"']")),
    ("password / passphrase / secret assignment", re.compile(
        r"(?i)\b(?:passphrase|password|passwd|client_secret|api_key|apikey|secret)\b\s*[:=]\s*"
        r"[\"'](?![\"'])([^\"'\s]{12,})[\"']")),
]
# Values that look like secrets but are plainly placeholders or code.
PLACEHOLDER = re.compile(
    r"(?i)example|placeholder|your[_-]|xxx|\*\*\*|\.\.\.|<[^>]*>|\{|\}|changeme|dummy|sample|test|none|null")


def name_problem(rel: str):
    """Why this path must not ship, or None."""
    rel = rel.replace("\\", "/").strip("/")
    parts = [p for p in rel.split("/") if p]
    if not parts:
        return None
    low = [p.lower() for p in parts]
    name = low[-1]
    for p in low[:-1] + ([low[0]] if len(low) == 1 and "." not in low[0] else []):
        if p in PERSONAL_DIRS or p.startswith("_deploy-backup"):
            return f"inside a local-only folder ({p})"
    if low[0] in PERSONAL_DIRS or low[0].startswith("_deploy-backup"):
        return f"inside a local-only folder ({low[0]})"
    if name in PERSONAL_NAMES:
        return "personal settings file"
    if name.endswith(".log"):
        return "log file"
    if any(fnmatch.fnmatch(name, pat) for pat in BACKUP_PATTERNS) or ".bak" in name:
        return "backup file"
    if name.startswith(".env"):
        return "environment / secrets file"
    if low[0] == "maps" and PurePosixPath(name).suffix in MAP_IMAGE_EXT:
        return "personal map image"
    return None


def content_problems(rel: str, data: bytes):
    if b"\0" in data[:8000]:
        return []
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        text = data.decode("latin-1", "ignore")
    found = []
    for label, rx in SECRET_PATTERNS:
        for m in rx.finditer(text):
            value = m.group(1) if m.groups() else m.group(0)
            if label.endswith("assignment") and PLACEHOLDER.search(value):
                continue
            line = text.count("\n", 0, m.start()) + 1
            found.append(f"{rel}:{line}: possible {label}")
            break  # one report per kind per file is enough
    return found


def scan_entries(entries):
    """entries: iterable of (relative path, bytes). Returns a list of problems."""
    problems = []
    for rel, data in entries:
        why = name_problem(rel)
        if why:
            problems.append(f"{rel}: {why}")
        problems.extend(content_problems(rel, data))
    return problems


def repo_files(root: Path):
    out = subprocess.run(["git", "ls-files", "-z", "--cached"], cwd=root, capture_output=True, check=True).stdout
    names = sorted({n for n in out.decode("utf-8").split("\0") if n})
    for n in names:
        p = root / n
        if p.is_file():
            yield n, p.read_bytes()


def zip_entries(path: Path):
    with zipfile.ZipFile(path) as zf:
        names = zf.namelist()
        tops = {n.split("/", 1)[0] + "/" for n in names if n}
        problems = []
        if tops != {"Apex-Dash/"}:
            problems.append(f"zip top folder should be Apex-Dash/ only, found: {', '.join(sorted(tops))}")
        entries = []
        for info in zf.infolist():
            if info.filename.endswith("/"):
                continue
            rel = info.filename[len("Apex-Dash/"):] if info.filename.startswith("Apex-Dash/") else info.filename
            entries.append((rel, zf.read(info)))
        for must in ("bridge.py", "launcher.pyw", "VERSION"):
            if must not in {r for r, _ in entries}:
                problems.append(f"zip is missing {must}")
        return entries, problems


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("mode", choices=["repo", "zip"])
    ap.add_argument("path", nargs="?")
    ap.add_argument("--root", default=None)
    a = ap.parse_args(argv)
    if a.mode == "repo":
        root = Path(a.root or a.path or ".").resolve()
        problems = scan_entries(repo_files(root))
        what = "repository"
    else:
        if not a.path:
            ap.error("zip mode needs the zip path")
        entries, problems = zip_entries(Path(a.path))
        problems += scan_entries(entries)
        what = f"zip {a.path}"
    if problems:
        print(f"RELEASE CHECK FAILED for the {what}:")
        for p in problems:
            print("  - " + p)
        return 1
    print(f"Release check passed for the {what}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
