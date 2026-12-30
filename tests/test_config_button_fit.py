"""CONFIG buttons must be at least as big as their labels on the 2560x720 Edge panel."""
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

PAD_W = 16   # horizontal padding around the label (chamfer + breathing room)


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
    for _ in range(10):
        qt_app.processEvents()
    yield w
    w.hide()


def _label_width(b):
    from PySide6.QtGui import QFont, QFontMetrics
    f = QFont(b.font())
    f.setBold(True)          # Btn paints its label in bold
    fm = QFontMetrics(f)
    lines = (b.text() or "").replace("&", "").split("\n")
    return max(fm.horizontalAdvance(ln) for ln in lines)


def _label_height(b):
    fm = b.fontMetrics()
    lines = max(1, len((b.text() or "").split("\n")))
    return fm.height() * lines


def _squeezed(root):
    from PySide6.QtWidgets import QPushButton
    bad = []
    for b in root.findChildren(QPushButton):
        if not b.isVisible() or not (b.text() or "").strip():
            continue
        tw = _label_width(b)
        th = _label_height(b)
        if b.width() < tw + PAD_W or b.height() < th:
            bad.append(f"{b.text()!r} {b.width()}x{b.height()} label {tw}x{th}")
    return bad


def test_config_buttons_fit_their_labels(dash, qt_app):
    cfg = dash.config
    cfg.open()
    sections = ["setup", "display", "betty", "addons", "advanced",
                "panels", "overlays", "orgrelay", "controls", "batch", "pair", "alarms"]
    failures = {}
    for key in sections:
        cfg.open()
        cfg.show_section(key)
        for _ in range(12):
            qt_app.processEvents()
        bad = _squeezed(cfg)
        if bad:
            failures[key] = bad
    assert not failures, failures


def test_config_drawer_buttons_fit_their_labels(dash, qt_app):
    dash.toggle_config_drawer()
    for _ in range(12):
        qt_app.processEvents()
    bad = _squeezed(dash.configDrawer)
    assert not bad, bad
