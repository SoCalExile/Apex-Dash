"""Edge CONFIG > ADD-ONS > DISCORD QRF: the Org Relay URL field can be typed into / pasted,
and the AUTO-PING LOCATION ON MAYDAY toggle is shown. Offscreen Qt; no network, no game."""
import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import Qt, QEvent  # noqa: E402
from PySide6.QtGui import QGuiApplication, QKeyEvent  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402


def _dash():
    app = QApplication.instance() or QApplication([])
    import nativedash as nd
    client = nd.BridgeClient("ws://127.0.0.1:9/ws", autostart=False)
    w = nd.NativeDash(client, (0, 0, 2560, 720), topmost=False)
    w.resize(2560, 720)
    w.show()
    return app, nd, w


def test_relay_field_is_editable_and_accepts_typing():
    app, nd, w = _dash()
    cfg = w.config
    e = cfg.qrfRelay
    assert not e.isReadOnly()
    assert e.focusPolicy() == Qt.StrongFocus
    assert e in cfg._typing_fields
    # the window normally refuses activation; a press on the field switches typing mode on
    assert bool(w.windowFlags() & Qt.WindowDoesNotAcceptFocus)
    assert not getattr(w, "_typing_mode", False)
    cfg.eventFilter(e, QKeyEvent(QEvent.KeyPress, Qt.Key_A, Qt.NoModifier, "a"))  # unrelated key: no crash
    from PySide6.QtGui import QMouseEvent
    from PySide6.QtCore import QPointF
    press = QMouseEvent(QEvent.MouseButtonPress, QPointF(5, 5), QPointF(5, 5), Qt.LeftButton, Qt.LeftButton,
                        Qt.NoModifier)
    cfg.eventFilter(e, press)
    assert w._typing_mode is True
    e.setFocus()
    for ch in "https://relay.example":
        app.sendEvent(e, QKeyEvent(QEvent.KeyPress, 0, Qt.NoModifier, ch))
        app.sendEvent(e, QKeyEvent(QEvent.KeyRelease, 0, Qt.NoModifier, ch))
    assert e.text() == "https://relay.example"
    # leaving the field restores the no-activate behaviour
    e.clearFocus()
    w.end_typing_if_idle()
    assert w._typing_mode is False
    # activation messages are swallowed again outside typing mode
    assert nd.activate_reply(nd.WM_MOUSEACTIVATE) == (True, nd.MA_NOACTIVATE)


def test_paste_button_fills_relay_field():
    app, nd, w = _dash()
    cfg = w.config
    assert cfg.qrfRelayPaste.text().startswith("PASTE")
    QGuiApplication.clipboard().setText("  https://apex-qrf-relay.example.workers.dev\n")
    cfg.qrfRelay.clear()
    cfg.qrfRelayPaste.click()
    assert cfg.qrfRelay.text() == "https://apex-qrf-relay.example.workers.dev"


def test_autoping_toggle_present_and_reflects_status():
    app, nd, w = _dash()
    cfg = w.config
    w.qrf = {"configured": True, "enabled": True, "mayday_autoping": True}
    cfg.refresh_qrf()
    assert cfg.qrfAutoping.text() == "AUTO-PING LOCATION ON MAYDAY: ON"
    w.qrf = {"configured": True, "enabled": True, "mayday_autoping": False}
    cfg.refresh_qrf()
    assert cfg.qrfAutoping.text() == "AUTO-PING LOCATION ON MAYDAY: OFF"
    calls = []
    w.extras_call = lambda path, body=None, done=None, method=None: calls.append((path, body))
    cfg.toggle_qrf_autoping()
    assert calls == [("/api/qrf/config", {"mayday_autoping": True})]


def test_kindle_has_autoping_toggle():
    html = (ROOT / "web" / "apex.html").read_text(encoding="utf-8")
    assert 'id="qrfAutoping"' in html and "mayday_autoping:QRF.mayday_autoping===false" in html
