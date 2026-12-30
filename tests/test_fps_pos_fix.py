"""FPS screen POS FIX uses the same NAV /showlocation path."""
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


@pytest.fixture
def dash(qt_app):
    import nativedash as nd
    nd.NativeDash.quit_all = lambda self, *a, **k: None
    w = nd.NativeDash(None, geom=(0, 0, 2560, 720), topmost=False, probe=False)
    w.resize(2560, 720)
    w.show()
    w.set_view_mode("FPS")
    w.render()
    qt_app.processEvents()
    yield w
    w.hide()


def test_fps_pos_fix_button_is_prominent_and_reuses_nav(dash):
    assert dash.fpsRight.isVisible()
    btn = dash.fpsPosFixBtn
    assert btn.text() == "POS FIX"
    assert btn.isVisible()
    assert btn.height() >= 60
    assert btn.y() < dash.fpsAfkBtn.y()
    assert {n: b.text() for n, b in dash.presetBtns.items()} == {"1": "1", "2": "2", "3": "3"}
    calls = []
    dash.navPanel.pos_fix = lambda: calls.append("nav")
    btn.click()
    assert calls == ["nav"]


def test_fps_shows_last_position_fix(dash):
    assert dash.fpsPosLbl.text() == "NO POSITION FIX"
    dash.apply_vg({
        "spot": {"lat_deg": -12.3456, "lon_deg": 45.6789, "body_name": "Daymar"},
        "link": {"hint": "FIX · Daymar (3s ago)"},
    })
    text = dash.fpsPosLbl.text()
    assert "Daymar" in text
    assert "LAT -12.3456" in text
    assert "LON 45.6789" in text


def test_nav_pos_fix_still_posts_same_endpoint():
    src = Path(__file__).resolve().parents[1].joinpath("nativedash.py").read_text(encoding="utf-8")
    assert 'self.dash.extras_call("/api/nav/pos-fix", {}, self._after)' in src
    assert "nav.pos_fix()" in src
