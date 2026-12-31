"""CONFIG drawer CHECK FOR UPDATE reuses the GitHub Latest release check."""
import os
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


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
    w = nd.NativeDash(None, geom=(0, 0, 2560, 720), topmost=False, probe=False)
    w.resize(2560, 720)
    w.show()
    w.extras_call = lambda path, body=None, done=None, method=None: None
    yield w
    w.hide()


def _flush(app):
    from PySide6.QtCore import QEvent
    app.processEvents()
    app.sendPostedEvents(None, QEvent.DeferredDelete)
    app.processEvents()


def _wait_label(dash, app, prefix, timeout=3.0):
    end = time.time() + timeout
    while time.time() < end:
        _flush(app)
        b = dash.configDrawerBtns.get("update")
        if b is not None and b.text().startswith(prefix):
            return b
        time.sleep(0.02)
    b = dash.configDrawerBtns.get("update")
    raise AssertionError(f"label stayed {None if b is None else b.text()!r}")


def _open_drawer(dash, app):
    dash.configTab.click()
    _flush(app)
    assert dash.configDrawer.isVisible()


def test_drawer_has_check_for_update_and_keeps_theme_box(dash, qt_app):
    import shiboken6
    _open_drawer(dash, qt_app)
    b = dash.configDrawerBtns["update"]
    assert b.text() == "CHECK FOR UPDATE"
    theme = dash.drawerThemeBox
    assert shiboken6.isValid(theme)
    dash.set_drawer("config", False)
    _flush(qt_app)
    dash.configTab.click()
    _flush(qt_app)
    assert shiboken6.isValid(dash.drawerThemeBox)
    assert dash.drawerThemeBox is theme
    assert dash.configDrawerBtns["update"].text() == "CHECK FOR UPDATE"


def test_check_shows_up_to_date_and_update_available(dash, qt_app, monkeypatch):
    import updater
    _open_drawer(dash, qt_app)

    monkeypatch.setattr(updater, "check_for_update", lambda *a, **k: ("0.5.11-beta", {"version": "0.5.11-beta"}, False))
    dash.configDrawerBtns["update"].click()
    b = _wait_label(dash, qt_app, "Up to date")
    assert b.text() == "Up to date (v0.5.11-beta)"

    monkeypatch.setattr(updater, "check_for_update", lambda *a, **k: ("0.5.11-beta", {"version": "0.5.12-beta"}, True))
    dash._drawer_upd = {"phase": "idle", "text": "CHECK FOR UPDATE"}
    dash.configDrawerBtns["update"].setText("CHECK FOR UPDATE")
    dash.configDrawerBtns["update"].click()
    b = _wait_label(dash, qt_app, "Update available")
    assert b.text() == "Update available: v0.5.12-beta"


def test_available_tap_runs_perform_update(dash, qt_app, monkeypatch):
    import updater
    calls = []
    monkeypatch.setattr(updater, "perform_update", lambda *a, **k: calls.append(1) or {"ok": True, "changed": True, "message": "Updated"})
    _open_drawer(dash, qt_app)
    dash._set_drawer_update("Update available: v0.5.12-beta", "available", "0.5.12-beta")
    dash.configDrawerBtns["update"].click()
    end = time.time() + 3
    while time.time() < end and not calls:
        _flush(qt_app)
        time.sleep(0.02)
    assert calls == [1]
    _wait_label(dash, qt_app, "UPDATE INSTALLED")


def test_update_labels_fit_drawer_at_2560x720(dash, qt_app):
    import config_layout
    _open_drawer(dash, qt_app)
    b = dash.configDrawerBtns["update"]
    for text in ("CHECK FOR UPDATE", "Up to date (v0.5.11-beta)", "Update available: v0.5.12-beta"):
        b.setText(text)
        config_layout.fit_buttons(dash.configDrawer)
        dash._constrain_drawer_update_btn()
        _flush(qt_app)
        from PySide6.QtWidgets import QScrollArea
        from PySide6.QtCore import QPoint
        sa = b.parentWidget()
        while sa is not None and not isinstance(sa, QScrollArea):
            sa = sa.parentWidget()
        vp = sa.viewport()
        vl = vp.mapTo(dash.configDrawer, QPoint(0, 0)).x()
        vr = vp.mapTo(dash.configDrawer, QPoint(vp.width(), 0)).x()
        left = b.mapTo(dash.configDrawer, QPoint(0, 0)).x()
        right = b.mapTo(dash.configDrawer, QPoint(b.width(), 0)).x()
        assert left >= vl - 1, (text, left, vl)
        assert right <= vr + 1, (text, right, vr, b.width())
        assert b.height() >= 44
