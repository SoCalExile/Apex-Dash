"""NB-76c: minimizable post-MAYDAY strip, tap-to-reopen, hold-for-ALL-CLEAR, debounced threat edits."""
import asyncio
import json
import os
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import qrf  # noqa: E402

ROLE = "123456789012345678"
SHIP = {"actor.state.player_name": "Ace", "actor.state.locomotion": "SEATED",
        "vehicle.state.name": "MISC_Prospector_123456789", "vehicle.state.shields.level": 0.5}
VG = {"nearby": [{"name": "Shubin SM0-22", "dist_m": 1200.0}]}


def _mgr(tmp_path):
    path = tmp_path / "qrf.json"
    path.write_text(json.dumps({"role_id": ROLE, "callsign": "Ace",
                                "webhook_url": "https://discord.com/api/webhooks/1234567890/" + "x" * 30}))
    m = qrf.QrfManager(path)
    m.calls = []

    def poster(url, payload):
        m.calls.append(("POST", url, payload))
        return 200, json.dumps({"id": "998877665544332211"})

    def sender(url, payload, method="POST", token=""):
        m.calls.append((method, url, payload))
        return 200, "{}"
    m.poster, m.sender = poster, sender
    return m


def test_minimize_state_shared_and_reset_by_all_clear(tmp_path):
    m = _mgr(tmp_path)
    assert not m.set_minimized(True)["ok"]                  # nothing open
    asyncio.run(m.send_alert(SHIP, VG))
    assert m.compact()["alert"]["minimized"] is False
    assert m.set_minimized(True)["ok"]
    assert m.public_status()["alert"]["minimized"] is True   # survives a page refresh (bridge keeps it)
    assert m.compact()["alert"]["minimized"] is True         # broadcast to Edge + Kindle
    m.set_minimized(False)
    assert m.alert_state()["minimized"] is False
    m.set_minimized(True)
    asyncio.run(m.send_all_clear())
    assert m.alert_state()["open"] is False
    asyncio.run(m.send_alert(SHIP, VG))
    assert m.alert_state()["minimized"] is False             # a new MAYDAY starts with the strip open


def test_threat_auto_restores_autofill(tmp_path):
    m = _mgr(tmp_path)
    asyncio.run(m.send_alert(SHIP, VG))
    assert asyncio.run(m.update_threat("bunker"))["ok"]
    assert "Red bunker" in m.calls[-1][2]["content"]
    assert asyncio.run(m.update_threat("auto"))["ok"]
    method, url, payload = m.calls[-1]
    assert method == "PATCH" and "Unknown hostiles" in payload["content"]
    assert payload["allowed_mentions"]["roles"] == []
    assert m.alert_state()["threat"] == ""


def test_bridge_has_minimize_route():
    src = (ROOT / "bridge.py").read_text(encoding="utf-8")
    assert 'add_post("/api/qrf/minimize", qrf_minimize)' in src


# ---------------------------------------------------------------- Edge (offscreen Qt)
@pytest.fixture(scope="module")
def qt_app():
    pytest.importorskip("PySide6.QtWidgets")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    yield app


def _dash(calls):
    import nativedash as nd
    w = nd.NativeDash(None, geom=(0, 0, 2560, 720), topmost=False, probe=True)
    w.resize(2560, 720)
    w.show()
    w.extras_call = lambda path, body=None, done=None, method=None: calls.append((path, body, done))
    return w


def _set(w, **alert):
    w.qrf = {"configured": True, "enabled": True, "alert": alert}
    w.sync_qrf_buttons()
    w.sync_qrf_followup()


def test_edge_strip_minimize_and_bar_states(qt_app):
    calls = []
    w = _dash(calls)
    _set(w, open=False)
    assert not w.qrfFollow.isVisible()
    assert w.qrfBtnFlight.text() == "HOLD FOR QRF / MAYDAY"
    _set(w, open=True, minimized=False, can_edit=True, threat="")
    assert w.qrfFollow.isVisible() and w.qrfMinBtn.isVisible()
    assert w.qrfMinBtn.height() >= 40 and w.qrfMinBtn.width() >= 120
    w.qrfMinBtn.click()
    assert calls[-1][0] == "/api/qrf/minimize" and calls[-1][1] == {"minimized": True}
    _set(w, open=True, minimized=True, can_edit=True, threat="")
    assert not w.qrfFollow.isVisible()
    assert w.qrfBtnFlight.text() == "MAYDAY SENT \u00b7 TAP TO OPEN"
    w.qrf_bar_tap()
    assert calls[-1][0] == "/api/qrf/minimize" and calls[-1][1] == {"minimized": False}
    n = len(calls)
    _set(w, open=True, minimized=False, can_edit=True, threat="")
    w.qrf_bar_tap()                                   # strip open: a tap does nothing
    _set(w, open=False)
    w.qrf_bar_tap()                                   # no MAYDAY: a tap does nothing
    assert len(calls) == n
    assert w.qrfBtnFlight.text() == "HOLD FOR QRF / MAYDAY"


def test_edge_hold_posts_all_clear_when_alert_open(qt_app):
    calls = []
    w = _dash(calls)
    _set(w, open=True, minimized=True, can_edit=True, threat="")
    w.qrf_hold_done()
    assert calls[-1][0] == "/api/qrf/all-clear"
    assert not w.qrfFollow.isVisible()
    calls.clear()
    _set(w, open=False)
    w._qrf_state = "idle"
    w.qrf_hold_done()
    assert calls[-1][0] == "/api/qrf/send"


def test_edge_short_release_is_tap_long_release_is_not(qt_app):
    from PySide6.QtCore import QEvent, QPointF, Qt
    from PySide6.QtGui import QMouseEvent
    calls = []
    w = _dash(calls)
    _set(w, open=True, minimized=True, can_edit=True, threat="")
    b = w.qrfBtnFlight
    taps = []
    b.tapped.connect(lambda: taps.append(1))

    def rel():
        ev = QMouseEvent(QEvent.Type.MouseButtonRelease, QPointF(5, 5), QPointF(5, 5),
                         Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier)
        b.mouseReleaseEvent(ev)
    b._begin_hold()
    rel()
    assert taps == [1] and b.text() == "MAYDAY SENT \u00b7 TAP TO OPEN"
    b._begin_hold()
    b._hold_t0 -= 1.0                                  # held 1 s: released early, but not a tap
    rel()
    assert taps == [1]


def test_edge_threat_chips_debounced(qt_app):
    calls = []
    w = _dash(calls)
    _set(w, open=True, minimized=False, can_edit=True, threat="")
    w.qrf_threat_tap("ships")
    w.qrf_threat_tap("bunker")
    w.qrf_threat_tap("mantis")
    assert not [c for c in calls if c[0] == "/api/qrf/threat"]
    assert w._qrf_threat_timer.isActive() and w._qrf_threat_timer.interval() == 2000
    assert w.qrfChips["mantis"].isChecked() and not w.qrfChips["bunker"].isChecked()
    w._qrf_threat_flush()
    sent = [c for c in calls if c[0] == "/api/qrf/threat"]
    assert len(sent) == 1 and sent[0][1] == {"threat": "mantis"}
    sent[0][2]({"ok": True, "qrf": {"alert": {"open": True, "can_edit": True, "threat": "mantis"}}})
    w.qrf_threat_tap("mantis")                         # tapping the selected chip goes back to AUTO
    w._qrf_threat_flush()
    assert [c for c in calls if c[0] == "/api/qrf/threat"][-1][1] == {"threat": "auto"}
