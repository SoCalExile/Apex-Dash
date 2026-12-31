"""Tests for apex_userdata.py (installer settings import / close) and the installer's update path."""
import json
from pathlib import Path

import pytest

import apex_userdata as ud
import updater


def _old_folder(base: Path) -> Path:
    old = base / "Desktop" / "Apex-Dash"
    (old / "maps" / "stanton1_hurston").mkdir(parents=True)
    (old / "edge-profile" / "Default").mkdir(parents=True)
    (old / ".venv" / "Scripts").mkdir(parents=True)
    (old / "bridge.py").write_text("# bridge")
    (old / "betty.json").write_text('{"voice": "old"}')
    (old / "keybinds.json").write_text('{"a": 1}')
    (old / "qrf.json").write_text('{"w": 1}')
    (old / "maps" / "stanton1_hurston" / "mine.png").write_bytes(b"png")
    (old / "maps" / "stanton1_hurston" / "stanton1_hurston_2048x1024.json").write_text("{}")
    (old / "edge-profile" / "Default" / "pref").write_text("edge")
    (old / ".venv" / "Scripts" / "python.exe").write_text("venv")
    (old / "bridge.log").write_text("log")
    return old


def test_personal_list_covers_required_files():
    required = {"ore_config.json", "speedwall.json", "betty.json", "keybinds.json", "launcher.json",
                "power_presets.json", "native_dash.json", "verseguide.json", "nav_pois.json",
                "poi_cache.json", "qrf.json", "wingman.json", "dash_extras.json", "overlay_layout.json",
                "refinery_jobs.json", "org_relay.json", "tactical_config.json", "uex_cache.json",
                "shard_history.json"}
    assert required <= set(ud.PERSONAL_FILES)
    assert required <= updater.PERSONAL_FILES


def test_find_old_folder_detects_desktop_unzip(tmp_path):
    home = tmp_path / "home"
    old = _old_folder(home)
    dest = tmp_path / "Programs" / "Apex Dash"
    dest.mkdir(parents=True)
    found = ud.find_old_folders(dest, home=home, environ={})
    assert [f["path"] for f in found] == [str(old)]
    assert found[0]["files"] == 5


def test_find_old_ignores_folders_without_settings_and_itself(tmp_path):
    home = tmp_path / "home"
    empty = home / "Desktop" / "Apex-Dash"
    empty.mkdir(parents=True)
    (empty / "bridge.py").write_text("#")
    dest = home / "Documents" / "Apex-Dash"
    dest.mkdir(parents=True)
    (dest / "bridge.py").write_text("#")
    (dest / "betty.json").write_text("{}")
    assert ud.find_old_folders(dest, home=home, environ={}) == []


def test_import_copies_settings_maps_and_edge_profile_not_venv(tmp_path):
    old = _old_folder(tmp_path / "home")
    dest = tmp_path / "install"
    dest.mkdir()
    res = ud.import_settings(old, dest)
    assert res["ok"]
    assert (dest / "betty.json").read_text() == '{"voice": "old"}'
    assert (dest / "keybinds.json").exists() and (dest / "qrf.json").exists()
    assert (dest / "maps" / "stanton1_hurston" / "mine.png").read_bytes() == b"png"
    assert (dest / "edge-profile" / "Default" / "pref").read_text() == "edge"
    assert not (dest / ".venv").exists()
    assert not (dest / "bridge.log").exists()
    assert (old / "betty.json").exists()          # the old folder is only read


def test_import_never_overwrites_existing_settings(tmp_path):
    old = _old_folder(tmp_path / "home")
    dest = tmp_path / "install"
    dest.mkdir()
    (dest / "betty.json").write_text('{"voice": "new"}')
    res = ud.import_settings(old, dest)
    assert (dest / "betty.json").read_text() == '{"voice": "new"}'
    assert "betty.json" in res["kept"]
    assert (dest / "keybinds.json").exists()


def test_import_refuses_own_folder_and_missing_folder(tmp_path):
    dest = tmp_path / "install"
    dest.mkdir()
    assert not ud.import_settings(dest, dest)["ok"]
    assert not ud.import_settings(tmp_path / "nope", dest)["ok"]
    other = tmp_path / "random"
    other.mkdir()
    assert not ud.import_settings(other, dest)["ok"]


def test_remove_settings_deletes_personal_only(tmp_path):
    root = tmp_path / "install"
    root.mkdir()
    (root / "betty.json").write_text("{}")
    (root / "bridge.py").write_text("#")
    (root / "maps").mkdir()
    (root / "maps" / "u.png").write_bytes(b"x")
    (root / "maps" / "README.txt").write_text("shipped")
    (root / ud.INSTALL_MARKER).write_text('{"kind": "installer"}')
    ud.remove_settings(root)
    assert not (root / "betty.json").exists()
    assert not (root / "maps" / "u.png").exists()
    assert (root / "maps" / "README.txt").exists()
    assert (root / "bridge.py").exists()


def test_marker_detects_installer_install(tmp_path):
    assert not ud.is_installer_install(tmp_path)
    assert not updater.is_installer_install(tmp_path)
    (tmp_path / ud.INSTALL_MARKER).write_text('{"kind": "installer", "version": "0.5.12-beta"}')
    assert ud.is_installer_install(tmp_path)
    assert updater.is_installer_install(tmp_path)
    (tmp_path / ud.INSTALL_MARKER).write_text("garbage")
    assert not updater.is_installer_install(tmp_path)


def test_cli_find_and_import_write_json(tmp_path):
    old = _old_folder(tmp_path / "home")
    dest = tmp_path / "install"
    dest.mkdir()
    out = tmp_path / "o.json"
    assert ud.main(["import", "--from", str(old), "--dest", str(dest), "--out", str(out)]) == 0
    assert json.loads(out.read_text())["ok"]


# ------------------------------------------------------------ closing the Dash
ROOT = Path("/inst/Apex Dash")


def _procs():
    r = str(ROOT)
    return [
        {"ProcessId": 1, "Name": "pythonw.exe", "CommandLine": f'"{r}\\python\\pythonw.exe" "{r}\\bridge.py" --port 8765'},
        {"ProcessId": 2, "Name": "pythonw.exe", "CommandLine": f'"{r}\\python\\pythonw.exe" "{r}\\launcher.pyw"'},
        {"ProcessId": 3, "Name": "pythonw.exe", "CommandLine": f'"{r}\\python\\pythonw.exe" "{r}\\nativedash.py" --port 8765'},
        {"ProcessId": 4, "Name": "python.exe", "CommandLine": f'"{r}\\python\\python.exe" -m target_ocr --worker'},
        {"ProcessId": 5, "Name": "msedge.exe", "CommandLine": f'msedge.exe --app=http://127.0.0.1:8765/ --user-data-dir={r}\\edge-profile'},
        {"ProcessId": 6, "Name": "StarCitizen.exe", "CommandLine": r'"C:\Games\StarCitizen\LIVE\Bin64\StarCitizen.exe"'},
        {"ProcessId": 7, "Name": "RSI Launcher.exe", "CommandLine": r'"C:\Program Files\Roberts Space Industries\RSI Launcher\RSI Launcher.exe"'},
        {"ProcessId": 8, "Name": "pythonw.exe", "CommandLine": '"C:\\Other\\Apex-Dash\\.venv\\Scripts\\pythonw.exe" "C:\\Other\\Apex-Dash\\bridge.py"'},
        {"ProcessId": 9, "Name": "msedge.exe", "CommandLine": "msedge.exe https://example.com"},
        {"ProcessId": 10, "Name": "pythonw.exe", "CommandLine": f'"{r}\\python\\pythonw.exe" "{r}\\apex_userdata.py" close'},
    ]


def test_classify_only_this_installs_dash(monkeypatch):
    monkeypatch.setattr(ud.os.path, "normcase", lambda s: s.lower())
    monkeypatch.setattr(Path, "resolve", lambda self, strict=False: self)
    pids = ud.classify_dash_processes(_procs(), ROOT)
    assert sorted(pids) == [1, 2, 3, 4, 5]


def test_close_dash_graceful_then_force(monkeypatch):
    alive = {1, 2}
    killed = []
    procs = [p for p in _procs() if p["ProcessId"] in (1, 2, 6)]
    monkeypatch.setattr(ud, "classify_dash_processes", lambda procs, root: [p["ProcessId"] for p in procs if p["ProcessId"] in (1, 2)])
    clock = {"t": 0.0}

    def sleep(s):
        clock["t"] += s

    monkeypatch.setattr(ud.time, "time", lambda: clock["t"])
    res = ud.close_dash(ROOT, timeout=3, list_procs=lambda: procs, kill=lambda pid: (killed.append(pid), alive.discard(pid)),
                        alive=lambda pid: pid in alive, graceful=lambda root: True, sleep=sleep)
    assert res["was_running"] and sorted(killed) == [1, 2]
    assert 6 not in killed


def test_close_dash_nothing_running():
    res = ud.close_dash(ROOT, list_procs=lambda: [], graceful=lambda root: False)
    assert res == {"ok": True, "was_running": False, "forced": []}


# ------------------------------------------------------------ updater on installer installs
def _setup_rel(tag, name=updater.SETUP_ASSET_NAME, data=b"MZ"):
    return {"tag_name": tag, "draft": False, "name": tag,
            "assets": [{"name": name, "browser_download_url": f"https://example/{tag}/{name}", "size": len(data)}]}


def test_pick_latest_setup_release():
    rels = [_setup_rel("v0.5.12-beta"), _setup_rel("v0.6.0-beta", name="other.exe"),
            {"tag_name": "v0.9.0", "assets": [{"name": updater.ASSET_NAME}]}]
    assert updater.pick_latest_setup_release(rels)["version"] == "0.5.12-beta"


def test_installer_update_downloads_and_launches_setup(tmp_path, monkeypatch):
    (tmp_path / "VERSION").write_text("0.5.11-beta\n")
    (tmp_path / updater.INSTALL_MARKER).write_text('{"kind": "installer"}')
    data = b"MZ" + b"\0" * 10
    listing = json.dumps([_setup_rel("v0.5.12-beta", data=data)]).encode()

    def fetch(url, **k):
        return listing if "api.github.com" in url else data

    launched = []
    monkeypatch.setattr(updater, "update_dir", lambda: tmp_path / "dl")
    (tmp_path / "dl").mkdir()
    monkeypatch.setattr(updater, "perform_installer_update",
                        lambda root, say=None, fetch=fetch: updater.__dict__["_piu"](root, say=say, fetch=fetch,
                                                                                  launch=lambda p, r: launched.append((p, r))))
    cur, rel, avail = updater.check_for_update(tmp_path, fetch=fetch)
    assert avail and rel["version"] == "0.5.12-beta"
    res = updater.perform_update(tmp_path, fetch=fetch, restart=True,
                                 restart_fn=lambda *a, **k: pytest.fail("installer update must not restart in place"))
    assert res["ok"] and res["changed"] and res.get("installer_started")
    assert launched and launched[0][0].name == "Apex-Dash-Setup.exe"
    assert launched[0][0].read_bytes() == data


updater._piu = updater.perform_installer_update


def test_installer_update_rejects_non_exe(tmp_path, monkeypatch):
    (tmp_path / "VERSION").write_text("0.5.11-beta\n")
    (tmp_path / updater.INSTALL_MARKER).write_text('{"kind": "installer"}')
    listing = json.dumps([_setup_rel("v0.5.12-beta", data=b"<html>")]).encode()
    fetch = lambda url, **k: listing if "api.github.com" in url else b"<html>"
    monkeypatch.setattr(updater, "update_dir", lambda: tmp_path)
    with pytest.raises(updater.UpdateError):
        updater.perform_installer_update(tmp_path, fetch=fetch, launch=lambda p, r: None)


def test_installer_update_up_to_date(tmp_path):
    (tmp_path / "VERSION").write_text("0.5.12-beta\n")
    (tmp_path / updater.INSTALL_MARKER).write_text('{"kind": "installer"}')
    listing = json.dumps([_setup_rel("v0.5.12-beta")]).encode()
    res = updater.perform_installer_update(tmp_path, fetch=lambda url, **k: listing,
                                           launch=lambda p, r: pytest.fail("should not launch"))
    assert res["ok"] and not res["changed"]


def test_launch_setup_arguments(tmp_path):
    seen = []
    args = updater.launch_setup(tmp_path / "Apex-Dash-Setup.exe", tmp_path / "app", spawn=seen.append)
    assert "/SILENT" in args and "/RELAUNCHDASH=1" in args
    assert any(a.startswith("/DIR=") for a in args)
    assert seen == [args]


def test_zip_install_still_uses_zip(tmp_path, monkeypatch):
    (tmp_path / "VERSION").write_text("0.5.11-beta\n")
    called = []
    monkeypatch.setattr(updater, "latest_release", lambda fetch: called.append("zip") or {"version": "0.5.11-beta"})
    res = updater.perform_update(tmp_path, fetch=lambda *a, **k: b"")
    assert called == ["zip"] and not res["changed"]
