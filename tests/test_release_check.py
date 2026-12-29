"""Tests for tools/release_check.py (the release safety scan)."""
import importlib.util
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("release_check", ROOT / "tools" / "release_check.py")
rc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rc)

# built at runtime so this test file itself never contains a real-looking secret
FAKE_HOOK = "https://discord.com/api/" + "webhooks/123456789012345678/" + "a" * 40


def test_personal_and_backup_names_are_flagged():
    for p in ["qrf.json", "betty.json", "shard_history.json", "bridge.py.bak-pin-1310", "qrf.json.bak-hook-1149",
              "keybinds.4.10.bak.json", "_deploy-backup-20261227-nb63/apex.py", ".venv/Scripts/python.exe",
              "edge-profile/Default/x", "bridge.log", "maps/stanton1_hurston/cal.png", ".env"]:
        assert rc.name_problem(p), p


def test_shipped_files_are_not_flagged():
    for p in ["bridge.py", "launcher.pyw", "VERSION", "mapping.example.json", "ore_prices.json",
              "locales/en.json", "maps/stanton1_hurston/stanton1_hurston_2048x1024.json", "splash.png",
              "web/apex-a-512.png", "updater.py", "tools/release.ps1"]:
        assert rc.name_problem(p) is None, p


def test_webhook_url_is_found_but_not_printed():
    probs = rc.content_problems("qrf.py", ("HOOK = '" + FAKE_HOOK + "'\n").encode())
    assert probs and "Discord webhook URL" in probs[0]
    assert "a" * 40 not in " ".join(probs)


def test_webhook_regex_in_code_is_fine():
    code = b'r"discord\\.com/api/(?:v\\d+/)?webhooks/(\\d{5,25})/([A-Za-z0-9_-]{20,})"'
    assert rc.content_problems("qrf.py", code) == []


def test_placeholder_secret_assignment_is_fine():
    assert rc.content_problems("x.py", b'passphrase = "your-passphrase-here"') == []
    probs = rc.content_problems("x.py", ("api_" + "key = '" + "Zx91" + "kLm02PqRsTuv88'").encode())
    assert probs and "assignment" in probs[0]


def _zip(path, files):
    with zipfile.ZipFile(path, "w") as zf:
        for n, d in files.items():
            zf.writestr(n, d)
    return path


def test_zip_scan(tmp_path):
    good = _zip(tmp_path / "good.zip", {"Apex-Dash/bridge.py": "x", "Apex-Dash/launcher.pyw": "x",
                                        "Apex-Dash/VERSION": "0.5-beta"})
    assert rc.main(["zip", str(good)]) == 0
    bad = _zip(tmp_path / "bad.zip", {"Apex-Dash/bridge.py": "x", "Apex-Dash/launcher.pyw": "x",
                                      "Apex-Dash/VERSION": "0.5-beta", "Apex-Dash/qrf.json": "{}",
                                      "Apex-Dash/bridge.py.bak-1": "x"})
    assert rc.main(["zip", str(bad)]) == 1
    leak = _zip(tmp_path / "leak.zip", {"Apex-Dash/bridge.py": FAKE_HOOK, "Apex-Dash/launcher.pyw": "x",
                                        "Apex-Dash/VERSION": "0.5-beta"})
    assert rc.main(["zip", str(leak)]) == 1
    flat = _zip(tmp_path / "flat.zip", {"bridge.py": "x", "launcher.pyw": "x", "VERSION": "x"})
    assert rc.main(["zip", str(flat)]) == 1


def test_current_repo_is_clean():
    assert rc.main(["repo", "--root", str(ROOT)]) == 0
