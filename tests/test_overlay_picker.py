"""CONFIG overlay checklist: choose which pop-out overlays to use."""
import json
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


@pytest.fixture(scope="module")
def qt_app():
    pytest.importorskip("PySide6.QtWidgets")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def _mgr(tmp_path, data=None):
    import overlays as ov
    path = tmp_path / "overlay_layout.json"
    if data is not None:
        path.write_text(json.dumps(data), encoding="utf-8")
    return ov.OverlayManager(path)


def test_migration_keeps_positions_and_choices(qt_app, tmp_path):
    import overlays as ov
    old = {
        "schema": ov.SCHEMA,
        "overlays": {
            "flight": {"enabled": True, "x": 111, "y": 222, "w": 380, "h": 230},
            "nav": {"enabled": False, "x": 333, "y": 44, "w": 440, "h": 220},
            "fpsmap": {"enabled": False, "x": 500, "y": 80, "w": 380, "h": 400},
        },
    }
    lay = ov.sanitize_layout(old)
    assert lay["overlays"]["flight"]["chosen"] is True
    assert lay["overlays"]["nav"]["chosen"] is False
    assert lay["overlays"]["flight"]["x"] == 111
    assert lay["overlays"]["flight"]["y"] == 222
    assert lay["overlays"]["nav"]["x"] == 333
    assert lay["overlays"]["fpsmap"]["y"] == 80

    hidden = {
        "schema": ov.SCHEMA,
        "overlays": {k: {"enabled": False, "x": 10 + i, "y": 20 + i, "w": 300, "h": 200}
                      for i, k in enumerate(ov.KINDS)},
    }
    lay = ov.sanitize_layout(hidden)
    assert all(lay["overlays"][k]["chosen"] is True for k in ov.KINDS)
    assert lay["overlays"]["combat"]["x"] == 10 + ov.KINDS.index("combat")


def test_chosen_survives_save_and_positions_stay(qt_app, tmp_path):
    import overlays as ov
    mgr = _mgr(tmp_path, {
        "schema": ov.SCHEMA,
        "overlays": {"shields": {"enabled": False, "x": 402, "y": 30, "w": 360, "h": 260}},
    })
    mgr.set_chosen("shields", False)
    mgr.set_chosen("nav", True)
    mgr.save()
    saved = json.loads(mgr.layout_path.read_text(encoding="utf-8"))
    assert saved["overlays"]["shields"]["chosen"] is False
    assert saved["overlays"]["shields"]["x"] == 402
    assert saved["overlays"]["shields"]["y"] == 30
    again = ov.load_layout(mgr.layout_path)
    assert again["overlays"]["shields"]["chosen"] is False
    assert again["overlays"]["nav"]["chosen"] is True
    assert again["overlays"]["shields"]["x"] == 402
    mgr.close_all()


def test_pop_out_opens_only_chosen(qt_app, tmp_path):
    import overlays as ov
    mgr = _mgr(tmp_path)
    for k in ov.KINDS:
        mgr.set_chosen(k, k in ("nav", "power"))
    assert mgr.pop_out_chosen() is True
    shown = [k for k in ov.KINDS if k in mgr.windows and mgr.windows[k].isVisible()]
    assert shown == ["nav", "power"] or set(shown) == {"nav", "power"}
    assert not mgr.is_enabled("flight")
    mgr.hide_popouts()
    assert not mgr.any_visible()
    assert mgr.is_chosen("nav") and not mgr.is_chosen("flight")
    mgr.close_all()


def test_choice_while_popped_out_opens_and_closes(qt_app, tmp_path):
    mgr = _mgr(tmp_path)
    mgr.set_all_chosen(False)
    mgr.set_chosen("flight", True)
    assert mgr.pop_out_chosen()
    assert mgr.windows["flight"].isVisible()
    mgr.set_chosen("nav", True)
    assert mgr.windows["nav"].isVisible()
    mgr.set_chosen("flight", False)
    assert not mgr.windows["flight"].isVisible()
    assert mgr.is_chosen("flight") is False
    mgr.close_all()


def test_pop_out_with_none_chosen_does_nothing(qt_app, tmp_path):
    import overlays as ov
    mgr = _mgr(tmp_path)
    mgr.set_all_chosen(False)
    assert mgr.pop_out_chosen() is False
    assert not any(k in mgr.windows and mgr.windows[k].isVisible() for k in ov.KINDS)
    mgr.close_all()


def test_config_checklist_and_buttons(qt_app, tmp_path):
    import overlays as ov
    mgr = _mgr(tmp_path)
    page = ov.OverlayConfigPage(mgr)
    page.resize(900, 680)
    page.show()
    qt_app.processEvents()
    assert set(page.kindBtns) == set(ov.KINDS)
    for k in ov.KINDS:
        assert page.kindNames[k].text()
        assert page.kindDescs[k].text()
    page.allOffBtn.click()
    assert mgr.chosen_kinds() == []
    page.popOutBtn.click()
    assert "No overlays are chosen" in page.status.text()
    page.allOnBtn.click()
    assert set(mgr.chosen_kinds()) == set(ov.KINDS)
    page.kindBtns["combat"].click()
    assert mgr.is_chosen("combat") is False
    page.popOutBtn.click()
    assert mgr.windows["nav"].isVisible()
    assert "combat" not in mgr.windows or not mgr.windows["combat"].isVisible()
    page.close()
    mgr.close_all()


def test_drawer_pop_out_uses_choices_and_hints(qt_app):
    import nativedash as nd
    import overlays as ov
    nd.NativeDash.quit_all = lambda self, *a, **k: None
    w = nd.NativeDash(None, geom=(0, 0, 2560, 720), topmost=False, probe=False)
    w.resize(2560, 720)
    w.show()
    mgr = w.overlays
    mgr.hide_popouts()
    for k in ov.KINDS:
        mgr.set_chosen(k, k == "shields")
    w._drawer_toggle_overlays()
    assert mgr.windows["shields"].isVisible()
    assert "flight" not in mgr.windows or not mgr.windows["flight"].isVisible()
    w._drawer_toggle_overlays()
    assert not mgr.any_visible()
    mgr.set_all_chosen(False)
    seen = []
    w.toast = lambda text: seen.append(text)
    w._drawer_toggle_overlays()
    assert seen and "No overlays are chosen" in seen[0]
    assert not mgr.any_visible()
    w.hide()
    mgr.close_all()
