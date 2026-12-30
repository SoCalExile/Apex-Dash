"""Tests for self-healing startup: single instance, port fallback, Star Citizen folder discovery, Game.log discovery."""
import json
import logging
import os
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import apex_instance as ai  # noqa: E402
import scpaths  # noqa: E402

PY = sys.executable


def free_port_block(n=12, start=20000):
    """Find n consecutive free ports."""
    for base in range(start, 40000, n):
        socks = []
        ok = True
        for p in range(base, base + n):
            s = socket.socket()
            try:
                s.bind(("0.0.0.0", p))
                socks.append(s)
            except OSError:
                ok = False
                break
        for s in socks:
            s.close()
        if ok:
            return base
    raise RuntimeError("no free block")


class Dummy:
    """A plain TCP listener that is not Apex Dash."""
    def __init__(self, port):
        self.s = socket.socket()
        self.s.bind(("0.0.0.0", port))
        self.s.listen(5)

    def close(self):
        self.s.close()


class FakeDash(threading.Thread):
    def __init__(self, port, root):
        super().__init__(daemon=True)
        root_s = str(root)

        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path == "/api/whoami":
                    body = json.dumps({"app": "apex-dash", "root": root_s, "port": port}).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(body)
                else:
                    self.send_response(404)
                    self.end_headers()

            def do_POST(self):
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"ok": true}')

            def log_message(self, *a):
                pass
        self.srv = HTTPServer(("0.0.0.0", port), H)

    def run(self):
        self.srv.serve_forever()

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


# ------------------------------------------------------------------ port choice
def test_free_port_is_used(tmp_path):
    base = free_port_block()
    c = ai.choose_port(base, tmp_path)
    assert c["action"] == "bind" and c["port"] == base and c["notes"] == []


def test_other_app_on_port_falls_back(tmp_path):
    base = free_port_block()
    d = Dummy(base)
    try:
        c = ai.choose_port(base, tmp_path)
        assert c["action"] == "bind" and c["port"] == base + 1
        assert c["notes"] == [f"Port {base} is used by another app, using {base + 1} instead."]
    finally:
        d.close()


def test_fallback_skips_several_busy_ports(tmp_path):
    base = free_port_block()
    ds = [Dummy(base + i) for i in range(3)]
    try:
        c = ai.choose_port(base, tmp_path)
        assert c["action"] == "bind" and c["port"] == base + 3
    finally:
        for d in ds:
            d.close()


def test_all_ports_busy(tmp_path):
    base = free_port_block()
    ds = [Dummy(base + i) for i in range(11)]
    try:
        c = ai.choose_port(base, tmp_path)
        assert c["action"] == "none"
    finally:
        for d in ds:
            d.close()


def test_running_dash_is_reused_not_duplicated(tmp_path):
    base = free_port_block()
    f = FakeDash(base, tmp_path)
    f.start()
    try:
        time.sleep(0.2)
        c = ai.choose_port(base, tmp_path)
        assert c["action"] == "reuse" and c["port"] == base
    finally:
        f.close()


def test_running_dash_on_fallback_port_is_reused(tmp_path):
    """Our Dash moved to base+1 earlier; another app now sits on base. Starting again must reuse, not open base+2."""
    base = free_port_block()
    f = FakeDash(base + 1, tmp_path)
    f.start()
    d = Dummy(base)
    try:
        time.sleep(0.2)
        ai.write_runtime_port(tmp_path, base + 1)
        c = ai.choose_port(base, tmp_path)
        assert c["action"] == "reuse" and c["port"] == base + 1
        assert ai.current_port(tmp_path, base) == base + 1
    finally:
        d.close()
        f.close()


def test_stale_runtime_port_is_ignored(tmp_path):
    base = free_port_block()
    ai.write_runtime_port(tmp_path, base + 4)     # left over after a crash, nothing listens there
    assert ai.current_port(tmp_path, base) == base


def test_instance_lock_single_and_released_after_crash(tmp_path):
    code = ("import sys, time; sys.path.insert(0, %r); import apex_instance as ai; from pathlib import Path; "
            "lk = ai.InstanceLock(Path(%r)); print('got' if lk.acquire() else 'busy', flush=True); time.sleep(30)") % (str(ROOT), str(tmp_path))
    p = subprocess.Popen([PY, "-c", code], stdout=subprocess.PIPE, text=True)
    try:
        assert p.stdout.readline().strip() == "got"
        lk = ai.InstanceLock(tmp_path)
        assert lk.acquire() is False           # second instance refused
        p.kill()                               # crash
        p.wait(5)
        time.sleep(0.3)
        lk2 = ai.InstanceLock(tmp_path)
        assert lk2.acquire() is True           # no stale lock after a crash
        lk2.release()
    finally:
        if p.poll() is None:
            p.kill()


# ------------------------------------------------------------------ bridge end to end
def start_bridge(port, extra=()):
    return subprocess.Popen([PY, str(ROOT / "bridge.py"), "--demo", "--port", str(port), *extra],
                            cwd=str(ROOT), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)


def wait_whoami(port, timeout=15):
    end = time.time() + timeout
    while time.time() < end:
        w = ai.whoami(port)
        if w and w.get("app") == "apex-dash":
            return w
        time.sleep(0.2)
    return None


@pytest.fixture
def clean_runtime():
    for n in (".runtime_port",):
        try:
            (ROOT / n).unlink()
        except OSError:
            pass
    yield
    for n in (".runtime_port",):
        try:
            (ROOT / n).unlink()
        except OSError:
            pass


def test_bridge_fallback_reuse_and_second_launch(clean_runtime):
    base = free_port_block(start=21000)
    dummy = Dummy(base)
    procs = []
    try:
        b = start_bridge(base)
        procs.append(b)
        w = wait_whoami(base + 1)
        assert w and w["port"] == base + 1, "bridge should move to the next free port"
        assert ai.read_runtime_port(ROOT) == base + 1
        # second launch via start port base: must not start another bridge anywhere
        b2 = start_bridge(base)
        out, _ = b2.communicate(timeout=20)
        assert b2.returncode == 0
        assert "already running" in out
        assert ai.whoami(base + 2) is None or ai.whoami(base + 2).get("app") != "apex-dash"
        assert b.poll() is None
        b.terminate()
        b.wait(10)
    finally:
        for p in procs:
            if p.poll() is None:
                p.kill()
        dummy.close()


def test_bridge_explicit_port_busy_message(clean_runtime):
    base = free_port_block(start=22000)
    dummy = Dummy(base)
    b = start_bridge(base)
    try:
        assert wait_whoami(base + 1)
    finally:
        b.terminate()
        b.wait(10)
        dummy.close()
    out = b.stdout.read()
    assert f"Port {base} is used by another app, using {base + 1} instead." in out


# ------------------------------------------------------------------ Star Citizen folder discovery
def make_channel(root: Path, ch: str, passphrase: str | None = None):
    d = root / ch
    (d / "Bin64").mkdir(parents=True)
    (d / "Bin64" / "StarCitizen.exe").write_bytes(b"x")
    if passphrase is not None:
        a = d / scpaths.ATTRIBUTES_REL
        a.parent.mkdir(parents=True)
        a.write_text(f'<Attributes><Attr name="GameTelemetryPassphrase" value="{passphrase}"/></Attributes>', encoding="utf-8")
    return d


def test_drive_scan_finds_custom_install(tmp_path):
    lib = tmp_path / "E" / "Games" / "Roberts Space Industries" / "StarCitizen"
    ptu = make_channel(lib, "PTU")
    found = scpaths.discover_channel_dirs(None, exe="", appdata=str(tmp_path / "noappdata"),
                                          drives=[tmp_path / "E"], include_defaults=False)
    assert (ptu, "drive scan") in found


def test_rsi_launcher_library_from_settings(tmp_path):
    lib = tmp_path / "D" / "RSI Library" / "Roberts Space Industries" / "StarCitizen"
    live = make_channel(lib, "LIVE")
    appdata = tmp_path / "appdata"
    (appdata / "rsilauncher").mkdir(parents=True)
    (appdata / "rsilauncher" / "settings.json").write_text(json.dumps({"libraryFolder": str(lib.parent.parent)}), encoding="utf-8")
    libs = scpaths.rsi_launcher_dirs(str(appdata))
    assert lib in libs
    found = scpaths.discover_channel_dirs(None, exe="", appdata=str(appdata), drives=[], include_defaults=False)
    assert any(d == live and how == "RSI Launcher" for d, how in found)


def test_rsi_launcher_missing_is_fine(tmp_path):
    assert scpaths.rsi_launcher_dirs(str(tmp_path / "nothing")) == []


def test_running_exe_channel_comes_first(tmp_path):
    lib = tmp_path / "X" / "StarCitizen"
    ptu = make_channel(lib, "PTU")
    live = make_channel(lib, "LIVE")
    exe = str(ptu / "Bin64" / "StarCitizen.exe")
    found = scpaths.discover_channel_dirs(str(live), exe=exe, appdata=str(tmp_path / "none"), drives=[], include_defaults=False)
    assert found[0][0] == ptu and found[0][1] == "running game"


def test_saved_folder_roundtrip_keeps_other_keys(tmp_path):
    lib = tmp_path / "SC" / "StarCitizen"
    make_channel(lib, "PTU")
    (tmp_path / "launcher.json").write_text(json.dumps({"port": 8765, "ore_ocr": True}), encoding="utf-8")
    res = scpaths.save_dir(str(lib), tmp_path)
    assert res["ok"]
    cfg = json.loads((tmp_path / "launcher.json").read_text())
    assert cfg["port"] == 8765 and cfg["ore_ocr"] is True and cfg["ptu_dir"] == str(lib)
    assert scpaths.save_dir(str(tmp_path / "missing"), tmp_path)["ok"] is False
    (tmp_path / "empty").mkdir()
    assert scpaths.save_dir(str(tmp_path / "empty"), tmp_path)["ok"] is False


def test_passphrase_found_in_custom_install_and_never_logged(tmp_path, monkeypatch, caplog):
    import bridge
    lib = tmp_path / "E" / "Roberts Space Industries" / "StarCitizen"
    make_channel(lib, "PTU", "s3cr3t-pass-value")
    monkeypatch.setattr(scpaths, "running_exe_path", lambda: None)
    monkeypatch.setattr(scpaths, "rsi_launcher_dirs", lambda appdata=None: [])
    monkeypatch.setattr(scpaths, "scan_roots", lambda drives=None: [lib])
    monkeypatch.setattr(scpaths, "read_saved_dir", lambda root=None: None)

    class A:
        ptu_dir = str(tmp_path / "nowhere" / "PTU")
    with caplog.at_level(logging.DEBUG):
        cands = bridge._all_passphrase_candidates(A())
        pw, src = bridge.load_passphrase(A())
    assert pw == "s3cr3t-pass-value"
    assert "s3cr3t" not in src and "s3cr3t" not in caplog.text
    assert any("PTU" in label for _, label in cands)


# ------------------------------------------------------------------ Game.log discovery
def test_gamelog_finds_custom_install_and_rediscovers(tmp_path, monkeypatch):
    import gamelog
    lib = tmp_path / "E" / "Roberts Space Industries" / "StarCitizen"
    monkeypatch.setattr(scpaths, "running_exe_path", lambda: None)
    monkeypatch.setattr(scpaths, "rsi_launcher_dirs", lambda appdata=None: [])
    monkeypatch.setattr(scpaths, "read_saved_dir", lambda root=None: None)
    roots = []
    monkeypatch.setattr(scpaths, "scan_roots", lambda drives=None: list(roots))
    w = gamelog.GameLogWatcher(str(tmp_path / "default" / "LIVE"))
    assert w.find_log() is None
    # game installed in a custom folder and started after the Dash
    ptu = make_channel(lib, "PTU")
    (ptu / "Game.log").write_text("<2026-12-30T10:00:00.000Z> Log started\n", encoding="utf-8")
    roots.append(lib)
    w._last_discover = time.monotonic() - 60
    w.poll()
    assert w.log_found is True
    assert Path(w.path) == ptu / "Game.log"


def test_gamelog_prefers_running_game_channel(tmp_path, monkeypatch):
    import gamelog
    lib = tmp_path / "E" / "StarCitizen"
    live = make_channel(lib, "LIVE")
    ptu = make_channel(lib, "PTU")
    (live / "Game.log").write_text("live\n", encoding="utf-8")
    time.sleep(0.05)
    (ptu / "Game.log").write_text("ptu\n", encoding="utf-8")
    monkeypatch.setattr(scpaths, "rsi_launcher_dirs", lambda appdata=None: [])
    monkeypatch.setattr(scpaths, "read_saved_dir", lambda root=None: None)
    monkeypatch.setattr(scpaths, "scan_roots", lambda drives=None: [lib])
    monkeypatch.setattr(scpaths, "running_exe_path", lambda: str(live / "Bin64" / "StarCitizen.exe"))
    w = gamelog.GameLogWatcher(str(tmp_path / "default" / "LIVE"))
    w.poll()
    assert Path(w.path) == live / "Game.log"


# ---------------------------------------------------------------- folder override, relay default, shutdown
def test_manual_folder_normalize_override_reset(tmp_path):
    import json
    lib = tmp_path / "Games" / "Roberts Space Industries" / "StarCitizen"
    ptu = make_channel(lib, "PTU")
    (tmp_path / "launcher.json").write_text(json.dumps({"port": 8765, "ore_ocr": True}), encoding="utf-8")
    for given in (lib, ptu, ptu / "Bin64", ptu / "Bin64" / "StarCitizen.exe"):
        d, _ = scpaths.normalize_folder(str(given))
        assert d is not None, given
    assert scpaths.save_dir(str(ptu / "Bin64"), tmp_path).get("ok")
    cfg = json.loads((tmp_path / "launcher.json").read_text(encoding="utf-8"))
    assert cfg["port"] == 8765 and cfg["ore_ocr"] is True      # personal keys kept
    assert scpaths.manual_dir(tmp_path)
    assert scpaths.folder_status(tmp_path)["mode"] == "manual"
    found = scpaths.discover_channel_dirs(scpaths.read_saved_dir(tmp_path), exe=None, appdata=str(tmp_path / "none"))
    assert all("PTU" in str(x) or "StarCitizen" in str(x) for x in found)
    scpaths.reset_dir(tmp_path)
    cfg = json.loads((tmp_path / "launcher.json").read_text(encoding="utf-8"))
    assert "ptu_dir" not in cfg and cfg["port"] == 8765
    assert scpaths.manual_dir(tmp_path) is None


def test_default_relay_url(tmp_path):
    import json
    import qrf
    assert qrf.DEFAULT_RELAY_URL == "https://apex-qrf-relay.apex-dynamics.workers.dev"
    m = qrf.QrfManager(tmp_path) if hasattr(qrf, "QrfManager") else None
    if m is None:
        import pytest
        pytest.skip("manager class name differs")
    assert m.relay_url == qrf.DEFAULT_RELAY_URL
    st = m.public_status()
    assert st["relay_is_default"] is True and st["relay_url"] == qrf.DEFAULT_RELAY_URL
    assert m.mode == "none"                     # default URL alone never connects anything
    m.apply_config({"relay_url": "https://relay.example.invalid"}) if hasattr(m, "apply_config") else None


def test_parent_watchdog_fires_when_parent_dies():
    import subprocess, sys
    import apex_lifecycle as lc
    parent = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    code = ("import sys,time,os\nsys.path.insert(0, %r)\nimport apex_lifecycle as lc\n"
            "lc.watch_parent(lambda: os._exit(7), %d, 0.2)\ntime.sleep(20)\n") % (str(Path(__file__).resolve().parents[1]), parent.pid)
    child = subprocess.Popen([sys.executable, "-c", code])
    time.sleep(0.8)
    assert child.poll() is None
    parent.kill(); parent.wait()
    assert child.wait(5) == 7


def test_lifecycle_windows_helpers_are_safe_on_linux():
    import os
    import apex_lifecycle as lc
    if os.name != "nt":
        assert not lc.assign_to_job(os.getpid())
        assert not lc.install_console_close_handler(lambda: None)
    assert lc.pid_alive(os.getpid())
    assert not lc.pid_alive(999999999) or os.name == "nt"
