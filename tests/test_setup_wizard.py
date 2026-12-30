"""First-run setup wizard: state, first-run rule, flag persistence, step completion."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import setup_checklist
import setup_guide
import setup_wizard as sw


def _write(root: Path, name: str, data):
    (root / name).write_text(json.dumps(data), encoding="utf-8")


def test_new_user_is_shown_and_decision_is_saved(tmp_path):
    d = sw.should_show(tmp_path)
    assert d["show"] is True
    assert d["done"] is False
    assert d["reason"] == "first run"
    saved = json.loads((tmp_path / "setup_wizard.json").read_text(encoding="utf-8"))
    assert saved["setup_wizard_done"] is False
    # later personal files do not flip a saved first-run decision
    _write(tmp_path, "betty.json", {"voice": "aegis"})
    again = sw.should_show(tmp_path)
    assert again["show"] is True
    assert again["reason"] == "not finished"


def test_existing_personal_config_is_treated_as_done(tmp_path):
    _write(tmp_path, "qrf.json", {"relay_url": "https://example.invalid"})
    d = sw.should_show(tmp_path)
    assert d["show"] is False
    assert d["done"] is True
    assert d["reason"] == "existing user"
    assert sw.read_flag(tmp_path) is True


def test_auto_cached_launcher_folder_is_not_an_existing_user(tmp_path):
    _write(tmp_path, "launcher.json", {"ptu_dir": r"D:\Games\StarCitizen", "ptu_dir_manual": False})
    assert sw.personal_config_present(tmp_path) is False
    d = sw.should_show(tmp_path)
    assert d["show"] is True


def test_manual_launcher_folder_is_an_existing_user(tmp_path):
    _write(tmp_path, "launcher.json", {"ptu_dir": r"D:\Games\StarCitizen", "ptu_dir_manual": True})
    assert sw.should_show(tmp_path)["show"] is False


def test_folder_and_telemetry_together_count_as_existing(tmp_path):
    assert sw.existing_user(tmp_path, folder_found=True, telemetry_on=False) is False
    assert sw.existing_user(tmp_path, folder_found=False, telemetry_on=True) is False
    assert sw.existing_user(tmp_path, folder_found=True, telemetry_on=True) is True
    d = sw.should_show(tmp_path, folder_found=True, telemetry_on=True)
    assert d["show"] is False
    assert d["reason"] == "existing user"


def test_mark_done_persists_and_rerun_does_not_clear_it(tmp_path):
    sw.should_show(tmp_path)
    assert sw.read_flag(tmp_path) is False
    sw.mark_done(tmp_path)
    assert sw.read_flag(tmp_path) is True
    d = sw.should_show(tmp_path)
    assert d["show"] is False
    assert d["done"] is True
    # RUN SETUP AGAIN is a UI action and does not rewrite the flag
    assert json.loads((tmp_path / "setup_wizard.json").read_text(encoding="utf-8"))["setup_wizard_done"] is True


def test_empty_personal_file_does_not_count(tmp_path):
    _write(tmp_path, "betty.json", {})
    _write(tmp_path, "dash_extras.json", {"_comment": "x"})
    assert sw.personal_config_present(tmp_path) is False


def test_step_completion_follows_setup_status():
    status = {"steps": {
        "folder": {"ok": True, "detail": "D:/SC"},
        "telemetry": {"ok": False},
        "pairing": {"ok": True},
        "discord": {"ok": True, "detail": "Signed in as Pilot"},
    }}
    c = sw.step_completion(status, lan_client=False, betty_voice="aegis")
    assert c["folder"] is True
    assert c["telemetry"] is False
    assert c["phone"] is False
    assert c["discord"] is True
    assert c["betty"] is True
    c2 = sw.step_completion(status, lan_client=True, betty_voice=None)
    assert c2["phone"] is True
    assert c2["betty"] is True  # Apex default counts as set
    status["steps"]["telemetry"]["ok"] = True
    assert sw.step_completion(status)["telemetry"] is True


def test_testers_step_shown_for_real_invite_and_hidden_for_placeholder(monkeypatch):
    monkeypatch.delenv("APEX_TESTER_DISCORD_INVITE", raising=False)
    assert setup_checklist.TESTER_DISCORD_INVITE == "https://discord.gg/5wUKbwYUcw"
    assert setup_checklist.tester_invite() == "https://discord.gg/5wUKbwYUcw"
    assert "testers" in sw.wizard_steps(setup_checklist.tester_invite())
    monkeypatch.setenv("APEX_TESTER_DISCORD_INVITE", "https://discord.gg/REPLACE_ME")
    assert setup_checklist.tester_invite() == ""
    assert "testers" not in sw.wizard_steps(setup_checklist.tester_invite())
    monkeypatch.setenv("APEX_TESTER_DISCORD_INVITE", "https://discord.gg/apex-testers")
    assert setup_checklist.tester_invite() == "https://discord.gg/apex-testers"
    steps = sw.wizard_steps(setup_checklist.tester_invite())
    assert steps.index("testers") == steps.index("discord") + 1
    assert steps.index("betty") == steps.index("testers") + 1
    g = setup_guide.guide()
    assert g["tester_invite"] == "https://discord.gg/apex-testers"
    monkeypatch.setenv("APEX_TESTER_DISCORD_INVITE", "")
    assert "tester_invite" not in setup_guide.guide()


def test_discord_guide_connect_is_one_step():
    qrf = next(c for c in setup_guide.GUIDE if c["id"] == "qrf")
    joined = " ".join(qrf["steps"])
    assert joined.count("CONNECT DISCORD") == 1
    assert "tap CONNECT DISCORD once" in joined


def test_wizard_voice_buttons_fit_their_labels():
    import os
    import pytest
    pytest.importorskip("PySide6.QtWidgets")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    import nativedash as nd
    import setup_wizard_ui
    import config_layout

    app = QApplication.instance() or QApplication([])
    nd.NativeDash.quit_all = lambda self, *a, **k: None
    w = nd.NativeDash(None, geom=(0, 0, 2560, 720), topmost=False, probe=True)
    w.resize(2560, 720)
    w.show()
    w.extras_call = lambda *a, **k: None
    for _ in range(8):
        app.processEvents()
    wiz = setup_wizard_ui.SetupWizard(w)
    wiz.open_wizard()
    wiz.timer.stop()
    wiz.steps = list(setup_wizard_ui.STEPS)
    wiz.index = wiz.steps.index("betty")
    wiz.render()
    for _ in range(8):
        app.processEvents()
    wiz._fit_voices()
    assert wiz._voices
    for name, b in wiz._voices.items():
        need_w, _need_h = config_layout._text_need(b)
        assert b.width() >= need_w, f"{name} {b.text()!r} is {b.width()}px, label needs {need_w}px"
        assert b.minimumWidth() >= need_w
    w.hide()
