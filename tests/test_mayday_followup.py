"""MAYDAY send reply must open the follow-up panel even without a websocket update."""
import os
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def test_web_send_applies_qrf_from_reply():
    src = (ROOT / "web" / "apex.html").read_text(encoding="utf-8")
    start = src.index("function qrfSend()")
    chunk = src[start:start + 900]
    assert "if(j.qrf) setQrf(j.qrf);" in chunk


def test_native_send_applies_qrf_from_reply():
    src = (ROOT / "nativedash.py").read_text(encoding="utf-8")
    start = src.index("def qrf_hold_done(")
    chunk = src[start:start + 1800]
    assert 'isinstance(res.get("qrf"), dict)' in chunk
    assert "self.apply_qrf(res[\"qrf\"])" in chunk


def test_relay_pin_store_failure_does_not_fail_posted_alert():
    src = (ROOT / "qrf-worker" / "worker.js").read_text(encoding="utf-8")
    start = src.index("if (!allClear && PIN_ID_RE.test(aid))")
    chunk = src[start:start + 700]
    assert "try { await pinStore" in chunk
    assert "return json({ ok: true, test, message_id: id });" in chunk


async def _unused():
    return None


def test_native_followup_opens_from_send_reply(qt_app):
    import nativedash as nd
    calls = []
    w = nd.NativeDash(None, geom=(0, 0, 2560, 720), topmost=False, probe=True)
    w.resize(2560, 720)
    w.show()
    w.extras_call = lambda path, body=None, done=None, method=None: calls.append((path, body, done))
    w.qrf = {"configured": True, "enabled": True, "alert": {"open": False}}
    w.sync_qrf_followup()
    assert not w.qrfFollow.isVisible()
    w.qrf_hold_done()
    assert calls and calls[-1][0] == "/api/qrf/send"
    done = calls[-1][2]
    done({"ok": True, "qrf": {"configured": True, "enabled": True,
                             "alert": {"open": True, "minimized": False, "can_edit": True, "threat": ""}}})
    assert w.qrfFollow.isVisible()
    assert w.qrfAllClearBtn.isVisible()
    w.close()


@pytest.fixture(scope="module")
def qt_app():
    pytest.importorskip("PySide6.QtWidgets")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    yield app
