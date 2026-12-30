"""CONFIG stays openable after pop-out overlays are shown from CONFIG or the drawer."""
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


def _pop_out_from_config(dash):
    dash.cfgBtn.click()
    assert not dash.config.isHidden()
    page = dash.config.overlayPage
    page.allOnBtn.click()
    if not dash.overlays.any_visible():
        page.popOutBtn.click()
    assert all(dash.overlays.is_enabled(k) for k in page.kindBtns)
    dash.config.close_panel()
    assert dash.config.isHidden()


def test_overlay_update_skips_fpsmap_without_raising(dash, qt_app):
    import overlays as ov
    mgr = dash.overlays
    for kind in ov.KINDS:
        mgr.set_chosen(kind, True)
        mgr.set_enabled(kind, True)
    _flush(qt_app)
    assert mgr.windows["fpsmap"].isVisible()
    # Must not raise KeyError('fpsmap'); fpsmap is updated by its own path.
    mgr.update(dash.m, {})
    data = ov.build_overlay_data(dash.m, {})
    assert "fpsmap" not in data


def test_config_opens_after_popout_from_config_screen(dash, qt_app):
    _pop_out_from_config(dash)
    _flush(qt_app)
    dash.cfgBtn.click()
    _flush(qt_app)
    assert not dash.config.isHidden()
    dash.config.close_panel()

    dash.configTab.click()
    _flush(qt_app)
    assert dash.configDrawer.isVisible()
    dash.configDrawerBtns["open"].click()
    _flush(qt_app)
    assert not dash.config.isHidden()


def test_drawer_reopens_after_overlay_quick_toggle(dash, qt_app):
    import overlays as ov
    for kind in ov.KINDS:
        dash.overlays.set_chosen(kind, True)
        dash.overlays.set_enabled(kind, False)
    dash.overlays.popped_out = False
    dash.configTab.click()
    _flush(qt_app)
    assert dash.configDrawer.isVisible()
    dash.configDrawerBtns["overlays"].click()
    _flush(qt_app)
    # First click shows the overlays (all were off); the rebuild must not delete the theme box.
    assert dash.overlays.any_visible()
    dash.configDrawerBtns["overlays"].click()  # hide again, second rebuild
    _flush(qt_app)
    dash.configTab.click()  # close
    _flush(qt_app)
    assert not dash.configDrawer.isVisible()

    dash.configTab.click()  # reopen: used to raise on deleted drawerThemeBox
    _flush(qt_app)
    assert dash._drawer_open["config"]
    assert dash.configDrawer.isVisible()
    assert "open" in dash.configDrawerBtns
    dash.configDrawerBtns["open"].click()
    _flush(qt_app)
    assert not dash.config.isHidden()

    dash.config.close_panel()
    dash.cfgBtn.click()
    _flush(qt_app)
    assert not dash.config.isHidden()


def test_second_drawer_open_keeps_theme_box(dash, qt_app):
    from shiboken6 import isValid
    dash.configTab.click()
    _flush(qt_app)
    dash.configTab.click()
    _flush(qt_app)
    dash.configTab.click()
    _flush(qt_app)
    assert dash.configDrawer.isVisible()
    assert isValid(dash.drawerThemeBox)
    assert dash.drawerThemeBox.isVisible()
