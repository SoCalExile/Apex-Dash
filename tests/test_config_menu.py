"""CONFIG regrouping: SETUP checklist status, native menu / drawer wiring, settings round-trip."""
import json
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import setup_checklist as SC

ROOT = Path(__file__).resolve().parents[1]


# ---------------------------------------------------------------- checklist status logic
FOUND = {"mode": "auto", "path": "D:/Games/StarCitizen/LIVE"}


def test_all_good():
    r = SC.build(FOUND, [{"channel": "LIVE", "enabled": True}], False, "http://192.168.1.5:8765/",
                 {"relay_connected": True, "discord_user": "pilot"})
    assert not r["any_red"]
    assert r["ready"] == 4 and r["total"] == 4
    assert all(s["ok"] for s in r["steps"].values())


def test_missing_folder_is_red():
    r = SC.build({"mode": "none"}, [], False, "http://192.168.1.5:8765/", {})
    assert r["any_red"]
    assert not r["steps"]["folder"]["ok"]
    assert "BROWSE" in r["steps"]["folder"]["detail"]


def test_live_telemetry_counts_as_on():
    r = SC.build(FOUND, [{"channel": "LIVE", "enabled": False}], True, "http://10.0.0.2:8765/", {})
    assert r["steps"]["telemetry"]["ok"]


def test_telemetry_off_is_red():
    r = SC.build(FOUND, [{"channel": "LIVE", "enabled": False}], False, "http://10.0.0.2:8765/", {})
    assert not r["steps"]["telemetry"]["ok"] and r["any_red"]


def test_no_lan_address_is_red():
    r = SC.build(FOUND, [], True, "", {})
    assert not r["steps"]["pairing"]["ok"] and r["any_red"]


def test_discord_not_connected_is_optional():
    r = SC.build(FOUND, [], True, "http://10.0.0.2:8765/", {})
    d = r["steps"]["discord"]
    assert not d["ok"] and d["optional"]
    assert not r["any_red"]


def test_webhook_counts_as_discord_connected():
    r = SC.build(FOUND, [], True, "http://10.0.0.2:8765/", {"mode": "webhook"})
    assert r["steps"]["discord"]["ok"]


def test_manual_folder_counts_as_found():
    r = SC.build({"mode": "manual", "path": "E:/SC/LIVE"}, [], True, "http://10.0.0.2:8765/", {})
    assert r["steps"]["folder"]["ok"]


# ---------------------------------------------------------------- native menu + drawer wiring
@pytest.fixture(scope="module")
def qt_app():
    pytest.importorskip("PySide6.QtWidgets")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    yield app


@pytest.fixture
def dash(qt_app):
    import nativedash as nd
    nd.NativeDash.quit_all = lambda self, *a, **k: None
    w = nd.NativeDash(None, geom=(0, 0, 2560, 720), topmost=False, probe=True)
    w.resize(2560, 720)
    w.show()
    w.extras_call = lambda path, body=None, done=None, method=None: None
    yield w
    w.hide()


def _visible_buttons(widget):
    from nativedash import Btn
    return [b for b in widget.findChildren(Btn) if not b.isHidden()]


def test_native_config_has_five_sections_and_header(dash):
    cfg = dash.config
    cfg.open()
    assert getattr(cfg, "_regrouped", False)
    assert list(cfg.newNav) == ["setup", "display", "betty", "addons", "advanced"]
    for b in cfg._oldNav.values():
        assert b[0].isHidden()
    assert cfg.hdrGuide.text() == "SETUP GUIDE"
    assert cfg.hdrQuit.text() == "QUIT DASH"
    # exactly one SETUP GUIDE in the panel
    guides = [b for b in _visible_buttons(cfg) if b.text().strip().upper() == "SETUP GUIDE"]
    assert len(guides) == 1
    quits = [b for b in _visible_buttons(cfg) if b.text().strip().upper() == "QUIT DASH"]
    assert len(quits) == 1


def test_old_section_keys_still_open_their_new_home(dash):
    import config_layout
    cfg = dash.config
    cfg.open()
    for old, (new, _tab) in config_layout.OLD_TO_NEW.items():
        if old == "ship":
            continue
        cfg.show_section(old)
        assert cfg._current_new == new, old
        assert cfg.stack.currentWidget() is cfg.newPages[new]


def test_pages_land_in_the_right_tabs(dash):
    cfg = dash.config
    cfg.open()
    pages = cfg.sectionPages
    dt = cfg.tabs["display"]
    assert dt.stack.widget(0) is pages["panels"]
    if "overlays" in pages:
        assert dt.stack.widget(1) is pages["overlays"]
    at = cfg.tabs["addons"]
    assert at.stack.widget(0) is pages["addons"]
    vt = cfg.tabs["advanced"]
    assert vt.stack.widget(0) is pages["controls"]
    assert vt.stack.widget(1) is pages["batch"]
    assert vt.stack.widget(2) is pages["pair"]


def test_opens_on_setup_while_red_else_last_section(dash):
    import config_layout
    cfg = dash.config
    cfg.open()
    red = SC.build({"mode": "none"}, [], False, "", {})
    config_layout.apply_status(cfg, red)
    cfg.show_section("betty")
    cfg.open()
    assert cfg._current_new == "setup"
    green = SC.build(FOUND, [], True, "http://10.0.0.2:8765/", {})
    cfg.show_section("betty")
    config_layout.apply_status(cfg, green)
    cfg.open()
    assert cfg._current_new == "betty"
    # status not known yet at open: SETUP first, then last section once the check comes back green
    cfg._last_status = None
    cfg.open()
    assert cfg._current_new == "setup"
    config_layout.apply_status(cfg, green)
    assert cfg._current_new == "betty"


def test_ship_toggles_moved_to_modes_drawer(dash):
    cfg = dash.config
    assert cfg.shipPage.parentWidget() is dash.modesDrawer
    assert cfg.stack.indexOf(cfg.shipPage) == -1
    assert set(cfg.shipToggles) == {"grav", "prox", "stability", "wind", "lightamp", "advhud"}


def test_drawer_has_only_quick_toggles_and_open_config(dash):
    dash.set_drawer("config", True)
    keys = set(dash.configDrawerBtns)
    assert "open" in keys
    assert keys <= {"open", "betty_mute", "overlays", "afk", "update"}
    assert "update" in keys
    labels = [b.text() for b in dash.configDrawerBtns.values()]
    assert not any("GUIDE" in t for t in labels)
    assert dash.drawerThemeBtns, "theme quick toggle stays in the drawer"
    # moved settings are no longer shown in the drawer
    assert dash.cfgDrawerSettings.parentWidget() is not dash.configDrawer
    assert not dash.configDrawer.isAncestorOf(dash.ovOpacity)
    dash.set_drawer("config", False)


def test_drawer_open_config_opens_panel(dash):
    dash.set_drawer("config", True)
    dash.configDrawerBtns["open"].click()
    assert dash.config.isVisible()
    assert not dash.configDrawer.isVisible()


def test_drawer_overlay_quick_toggle_round_trip(dash):
    mgr = getattr(dash, "overlays", None)
    if mgr is None:
        pytest.skip("no overlay manager")
    import overlays as ov
    mgr.set_enabled(ov.KINDS[0], True)
    dash._drawer_toggle_overlays()
    assert not mgr.any_visible()
    dash._drawer_toggle_overlays()
    assert mgr.is_enabled(ov.KINDS[0])
    mgr.set_enabled(ov.KINDS[0], False)


def test_display_theme_uses_same_saved_key(dash, tmp_path, monkeypatch):
    import nativedash as nd
    prefs = tmp_path / "native_dash.json"
    prefs.write_text(json.dumps({"theme": "neon", "keep_me": 7}), encoding="utf-8")
    monkeypatch.setattr(nd, "PREFS", prefs)
    cfg = dash.config
    cfg.open()
    assert cfg.dispThemeBtns
    tid = [t for t in cfg.dispThemeBtns if t != "neon"][0]
    cfg.dispThemeBtns[tid].click()
    data = json.loads(prefs.read_text(encoding="utf-8"))
    assert data["theme"] == tid
    assert data["keep_me"] == 7


# ---------------------------------------------------------------- settings round-trip
def test_prefs_round_trip_keeps_unknown_keys(tmp_path, monkeypatch):
    import nativedash as nd
    prefs = tmp_path / "native_dash.json"
    saved = {"theme": "tactical", "bfs_sep_km": 1.5, "bfs_sep_alarm": False, "closing_beep": False,
             "overlay_opacity": 0.6, "custom_future_key": {"a": 1}}
    prefs.write_text(json.dumps(saved), encoding="utf-8")
    monkeypatch.setattr(nd, "PREFS", prefs)
    p = nd.load_prefs()
    assert p == saved
    p["overlay_opacity"] = 0.9
    nd.save_prefs(p)
    again = json.loads(prefs.read_text(encoding="utf-8"))
    assert again["overlay_opacity"] == 0.9
    for k, v in saved.items():
        if k != "overlay_opacity":
            assert again[k] == v


def test_overlay_layout_round_trip(tmp_path):
    import overlays as ov
    lay = {"opacity": 0.55, "locked": True,
           "overlays": {ov.KINDS[0]: {"enabled": True, "x": 10, "y": 20, "w": 300, "h": 200}}}
    clean = ov.sanitize_layout(lay)
    assert clean["opacity"] == 0.55 and clean["locked"] is True
    assert clean["overlays"][ov.KINDS[0]]["enabled"] is True


# ---------------------------------------------------------------- web CONFIG
def test_web_config_menu_sections():
    html = (ROOT / "web" / "apex.html").read_text(encoding="utf-8")
    js = (ROOT / "web" / "config_menu.js").read_text(encoding="utf-8")
    assert "/static/config_menu.js" in html
    for s in ("SETUP", "DISPLAY", "BETTY", "ADD-ONS", "ADVANCED"):
        assert '"' + s + '"' in js
    assert "TURN ON TELEMETRY" in js
    assert "/api/setup-status" in js
