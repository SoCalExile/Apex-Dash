"""Tests for updater.py (UPDATE DASH). No network, no real git remote, no processes are stopped."""
import io
import json
import subprocess
import zipfile
from pathlib import Path

import pytest

import updater


# ------------------------------------------------------------ versions
@pytest.mark.parametrize("a,b,want", [
    ("v0.5.1-beta", "0.5-beta", 1),
    ("0.5-beta", "v0.5-beta", 0),
    ("v0.6-beta", "0.5.9-beta", 1),
    ("0.6", "0.6-beta", 1),
    ("0.6-beta", "0.6", -1),
    ("v0.10-beta", "v0.9-beta", 1),
    ("0.5", "0.5.0", 0),
    ("v0.4-playtest", "0.5-beta", -1),
    ("Dash", "0.5-beta", 0),
])
def test_compare_versions(a, b, want):
    assert updater.compare_versions(a, b) == want


def test_is_newer():
    assert updater.is_newer("v0.5.1-beta", "0.5-beta")
    assert not updater.is_newer("v0.5-beta", "0.5-beta")
    assert not updater.is_newer("v0.4-playtest", "0.5-beta")


def test_local_version(tmp_path):
    assert updater.local_version(tmp_path) == "0.5-beta"
    (tmp_path / "VERSION").write_text("0.5.1-beta\n")
    assert updater.local_version(tmp_path) == "0.5.1-beta"


def _rel(tag, draft=False, asset=updater.ASSET_NAME):
    return {"tag_name": tag, "draft": draft, "name": tag,
            "assets": [{"name": asset, "browser_download_url": f"https://example/{tag}", "size": 1}]}


def test_pick_latest_release_skips_drafts_and_other_assets():
    rels = [_rel("v0.4-playtest"), _rel("v0.9-beta", draft=True), _rel("v0.8-beta", asset="other.zip"),
            _rel("v0.5-beta"), _rel("Dash"), _rel("v0.5.1-beta")]
    assert updater.pick_latest_release(rels)["version"] == "0.5.1-beta"


def test_check_for_update(tmp_path):
    (tmp_path / "VERSION").write_text("0.5-beta")
    fetch = lambda url, **k: json.dumps([_rel("v0.5-beta"), _rel("v0.6-beta")]).encode()
    cur, rel, avail = updater.check_for_update(tmp_path, fetch=fetch)
    assert (cur, rel["version"], avail) == ("0.5-beta", "0.6-beta", True)


# ------------------------------------------------------------ zip install
PERSONAL = {
    "qrf.json": "mine-qrf", "betty.json": "mine-betty", "launcher.json": '{"port": 8765}',
    "power_presets.json": "mine-power", "keybinds.json": "mine-keys", "ore_config.json": "mine-ore",
    "shard_history.json": "mine-shards", "maps/stanton1_hurston/cal.png": "my-calibration",
    ".venv/Scripts/pythonw.exe": "venv", "edge-profile/Default/prefs": "edge",
    "bridge.log": "log", "nav_pois.json": "mine-pois",
}


def make_zip(path, files, top="Apex-Dash/"):
    with zipfile.ZipFile(path, "w") as zf:
        for name, data in files.items():
            zf.writestr(top + name, data)
    return path


def make_install(root):
    root.mkdir(parents=True, exist_ok=True)
    (root / "VERSION").write_text("0.5-beta\n")
    (root / "bridge.py").write_text("old bridge")
    (root / "launcher.pyw").write_text("old launcher")
    (root / "web").mkdir()
    (root / "web" / "apex.html").write_text("old html")
    for rel, data in PERSONAL.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(data)
    return root


NEW = {"VERSION": "0.6-beta\n", "bridge.py": "new bridge", "launcher.pyw": "new launcher",
       "web/apex.html": "old html", "web/new.js": "added file", "updater.py": "updater",
       # a bad zip that tries to ship personal files
       "qrf.json": "their-qrf", "betty.json": "their-betty", "maps/stanton1_hurston/cal.png": "their-map",
       ".venv/Scripts/pythonw.exe": "their-venv", "edge-profile/x": "their-edge", "bridge.log": "their-log"}


def test_zip_extraction_skips_personal_files(tmp_path):
    root = make_install(tmp_path / "dash")
    z = make_zip(tmp_path / "u.zip", NEW)
    res = updater.apply_zip(z, root, from_version="0.5-beta", to_version="0.6-beta")
    for rel, data in PERSONAL.items():
        assert (root / rel).read_text() == data, rel
    assert (root / "bridge.py").read_text() == "new bridge"
    assert (root / "VERSION").read_text().strip() == "0.6-beta"
    assert (root / "web" / "new.js").read_text() == "added file"
    assert "qrf.json" in res["skipped"] and ".venv/Scripts/pythonw.exe" in res["skipped"]
    assert "web/apex.html" not in res["replaced"]  # unchanged files are left alone


def test_rollback_restores_previous_files(tmp_path):
    root = make_install(tmp_path / "dash")
    z = make_zip(tmp_path / "u.zip", NEW)
    updater.apply_zip(z, root, from_version="0.5-beta", to_version="0.6-beta")
    assert updater.rollback_available(root)
    info = updater.rollback(root)
    assert info["from_version"] == "0.5-beta"
    assert (root / "bridge.py").read_text() == "old bridge"
    assert (root / "launcher.pyw").read_text() == "old launcher"
    assert (root / "VERSION").read_text().strip() == "0.5-beta"
    assert not (root / "web" / "new.js").exists()
    assert not (root / "updater.py").exists()
    for rel, data in PERSONAL.items():
        assert (root / rel).read_text() == data, rel
    assert not updater.rollback_available(root)
    with pytest.raises(updater.UpdateError):
        updater.rollback(root)


def test_zip_slip_and_bad_zip_refused(tmp_path):
    root = make_install(tmp_path / "dash")
    z = tmp_path / "evil.zip"
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("Apex-Dash/bridge.py", "x")
        zf.writestr("Apex-Dash/launcher.pyw", "x")
        zf.writestr("Apex-Dash/../outside.py", "evil")
    with pytest.raises(updater.UpdateError):
        updater.apply_zip(z, root)
    assert (root / "bridge.py").read_text() == "old bridge"
    bad = tmp_path / "bad.zip"
    bad.write_bytes(b"not a zip")
    with pytest.raises(updater.UpdateError):
        updater.apply_zip(bad, root)
    missing = make_zip(tmp_path / "m.zip", {"readme.txt": "hi"})
    with pytest.raises(updater.UpdateError):
        updater.apply_zip(missing, root)


def test_download_checks_size_and_digest(tmp_path):
    z = make_zip(tmp_path / "src.zip", NEW)
    data = z.read_bytes()
    rel = {"version": "0.6-beta", "url": "https://example/z", "size": len(data) + 5}
    with pytest.raises(updater.UpdateError):
        updater.download_release(rel, tmp_path / "d.zip", fetch=lambda u, **k: data)
    rel = {"version": "0.6-beta", "url": "https://example/z", "size": len(data), "digest": "sha256:" + "0" * 64}
    with pytest.raises(updater.UpdateError):
        updater.download_release(rel, tmp_path / "d.zip", fetch=lambda u, **k: data)


def test_perform_update_zip_mode(tmp_path):
    root = make_install(tmp_path / "dash")
    z = make_zip(tmp_path / "src.zip", NEW)
    data = z.read_bytes()
    listing = json.dumps([dict(_rel("v0.6-beta"), assets=[{"name": updater.ASSET_NAME,
                                                          "browser_download_url": "https://example/z",
                                                          "size": len(data)}])]).encode()

    def fetch(url, **k):
        return data if url == "https://example/z" else listing

    calls = []
    res = updater.perform_update(root, fetch=fetch, restart_fn=lambda r, say=None: calls.append(r))
    assert res["changed"] and "0.6-beta" in res["message"]
    assert calls == [root]
    assert (root / "qrf.json").read_text() == "mine-qrf"
    # second click: already up to date, nothing changes
    res = updater.perform_update(root, fetch=fetch, restart_fn=lambda r, say=None: calls.append(r))
    assert not res["changed"] and len(calls) == 1


# ------------------------------------------------------------ git mode
class FakeGit:
    def __init__(self, status="", branch="dev", before="aaa", after="bbb", pull_rc=0, pull_err=""):
        self.status, self.branch = status, branch
        self.heads = [before, after]
        self.pull_rc, self.pull_err = pull_rc, pull_err
        self.calls = []

    def __call__(self, cmd, **kw):
        self.calls.append(cmd[1:])
        args = cmd[1:]
        out, rc, err = "", 0, ""
        if args[:1] == ["status"]:
            out = self.status
        elif args[:2] == ["rev-parse", "--abbrev-ref"] and args[-1] == "HEAD":
            out = self.branch + "\n"
        elif args[:1] == ["rev-parse"] and args[-1] == "@{u}":
            out = "origin/" + self.branch + "\n"
        elif args[:1] == ["rev-parse"]:
            out = self.heads.pop(0) + "\n"
        elif args[:1] == ["pull"]:
            rc, err = self.pull_rc, self.pull_err
        return subprocess.CompletedProcess(cmd, rc, out, err)


def test_git_mode_refuses_dirty_tree(tmp_path):
    (tmp_path / ".git").mkdir()
    g = FakeGit(status=" M bridge.py\nM  qrf.py\n?? notes.txt\n")
    with pytest.raises(updater.UpdateError) as e:
        updater.git_update(tmp_path, runner=g)
    msg = str(e.value)
    assert "not saved to git" in msg and "bridge.py" in msg and "qrf.py" in msg
    assert ["pull", "--ff-only"] not in g.calls and ["fetch", "origin"] not in g.calls
    assert not any(c[0] in ("stash", "reset", "checkout") for c in g.calls)


def test_git_mode_ignores_untracked_and_pulls_ff_only(tmp_path):
    (tmp_path / ".git").mkdir()
    g = FakeGit(status="?? notes.txt\n")
    res = updater.git_update(tmp_path, runner=g)
    assert res["changed"] and res["branch"] == "dev"
    assert ["fetch", "origin"] in g.calls and ["pull", "--ff-only"] in g.calls


def test_git_mode_diverged_is_friendly(tmp_path):
    (tmp_path / ".git").mkdir()
    g = FakeGit(pull_rc=1, pull_err="fatal: Not possible to fast-forward, aborting.")
    with pytest.raises(updater.UpdateError) as e:
        updater.git_update(tmp_path, runner=g)
    assert "manual merge" in str(e.value)


def test_git_mode_real_repo_dirty(tmp_path):
    """Same refusal against a real git repo (no remote needed: it stops before fetching)."""
    root = tmp_path / "clone"
    root.mkdir()
    run = lambda *a: subprocess.run(["git", *a], cwd=root, capture_output=True, text=True, check=True)
    run("init", "-q")
    run("config", "user.email", "t@example.com")
    run("config", "user.name", "t")
    (root / "bridge.py").write_text("a")
    run("add", "bridge.py")
    run("commit", "-q", "-m", "init")
    (root / "bridge.py").write_text("changed")
    with pytest.raises(updater.UpdateError) as e:
        updater.perform_update(root, restart=False)
    assert "bridge.py" in str(e.value)
    assert (root / "bridge.py").read_text() == "changed"


# ------------------------------------------------------------ processes
ROOT = r"C:\Users\me\Desktop\DASH\sc-dash"
PROCS = [
    {"ProcessId": 10, "ParentProcessId": 1, "Name": "pythonw.exe",
     "CommandLine": r"C:\Users\me\Desktop\DASH\sc-dash\.venv\Scripts\pythonw.exe C:\Users\me\Desktop\DASH\sc-dash\bridge.py --port 8765 --ore-ocr"},
    {"ProcessId": 11, "ParentProcessId": 10, "Name": "pythonw.exe",
     "CommandLine": r"C:\Users\me\Desktop\DASH\sc-dash\.venv\Scripts\pythonw.exe -m target_ocr --worker"},
    {"ProcessId": 12, "ParentProcessId": 1, "Name": "pythonw.exe",
     "CommandLine": r"C:\Users\me\Desktop\DASH\sc-dash\.venv\Scripts\pythonw.exe C:\Users\me\Desktop\DASH\sc-dash\nativedash.py --port 8765"},
    {"ProcessId": 13, "ParentProcessId": 1, "Name": "pythonw.exe",
     "CommandLine": r"C:\Users\me\Desktop\DASH\sc-dash\.venv\Scripts\pythonw.exe C:\Users\me\Desktop\DASH\sc-dash\launcher.pyw"},
    {"ProcessId": 14, "ParentProcessId": 1, "Name": "StarCitizen.exe",
     "CommandLine": r"C:\Program Files\Roberts Space Industries\StarCitizen\LIVE\Bin64\StarCitizen.exe"},
    {"ProcessId": 15, "ParentProcessId": 1, "Name": "RSI Launcher.exe", "CommandLine": r"C:\RSI Launcher\RSI Launcher.exe"},
    {"ProcessId": 16, "ParentProcessId": 1, "Name": "python.exe", "CommandLine": r"D:\other\bridge.py"},
]


def test_classify_processes_only_this_dash():
    f = updater.classify_processes(PROCS, ROOT)
    assert f == {"bridge": [10], "native": [12], "ocr": [11], "edge": []}


def test_restart_dash_stops_only_dash_processes(tmp_path, monkeypatch):
    monkeypatch.setattr(updater, "_port_up", lambda port: False)
    killed, spawned = [], []
    res = updater.restart_dash(ROOT, list_procs=lambda: PROCS, kill=killed.append,
                               spawn=lambda a, r, l: spawned.append(a), sleep=lambda s: None)
    assert sorted(killed) == [10, 12]  # bridge (+ its OCR child via /T), nativedash; never launcher, game, other copies
    assert any(str(a[1]).endswith("bridge.py") for a in spawned)
    assert any(str(a[1]).endswith("nativedash.py") for a in spawned)
    assert res["restarted"]
