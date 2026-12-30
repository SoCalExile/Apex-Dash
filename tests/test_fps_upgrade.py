"""FPS screen upgrade: on-foot MAYDAY status prefill, vitals availability, jurisdiction state."""
import asyncio
import json
import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import qrf  # noqa: E402

ROLE = "123456789012345678"
SHIP = {"actor.state.player_name": "Ace", "actor.state.locomotion": "SEATED",
        "vehicle.state.name": "MISC_Prospector_123456789", "vehicle.state.shields.level": 0.5,
        "actor.vitals.health.current": 80, "actor.vitals.health.max": 100}
FOOT = {"actor.state.player_name": "Ace", "actor.state.locomotion": "ON_FOOT",
        "actor.vitals.health.current": 80, "actor.vitals.health.max": 100}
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


def _status_field(payload):
    for f in payload["embeds"][0]["fields"]:
        if "STATUS" in f["name"]:
            return f["value"]
    return ""


def test_default_send_unchanged_reports_ship(tmp_path):
    m = _mgr(tmp_path)
    assert asyncio.run(m.send_alert(SHIP, VG))["ok"]
    assert "Prospector" in _status_field(m.calls[-1][2])


def test_foot_hint_prefills_on_foot_and_survives_threat_edit(tmp_path):
    m = _mgr(tmp_path)
    assert asyncio.run(m.send_alert(SHIP, VG, status_hint="foot"))["ok"]
    payload = m.calls[-1][2]
    assert _status_field(payload).startswith("On foot")
    assert "on foot!" in payload["content"]
    assert "Prospector" not in _status_field(payload)
    assert asyncio.run(m.update_threat("bunker"))["ok"]
    edit = m.calls[-1][2]
    assert _status_field(edit).startswith("On foot")


def test_foot_hint_keeps_downed(tmp_path):
    import time
    m = _mgr(tmp_path)
    combat = {"events": [{"kind": "death", "ts_unix": time.time() - 5, "killer": "Bob"}]}
    asyncio.run(m.send_alert(FOOT, VG, combat=combat, status_hint="foot"))
    assert "Downed" in _status_field(m.calls[-1][2])


def test_protocol_hint_only_foot():
    p = qrf.build_protocol(SHIP, VG, None, status_hint="")
    assert "Prospector" in p["status"]["field"]
    p = qrf.build_protocol(SHIP, VG, None, status_hint="foot")
    assert p["status"]["field"].startswith("On foot")


def test_jurisdiction_state_and_vitals_availability():
    import fps_panels as fp
    st = fp.jurisdiction_state({"armistice": True, "jurisdiction": "UEE"})
    assert st["armistice"] is True and st["lawless"] is False
    assert fp.jurisdiction_state({"jurisdiction": "Lawless"})["lawless"] is True
    assert fp.jurisdiction_state({})["lawless"] is None

    class M:
        def vitals(self):
            return {"oxygen": {"frac": 0.4, "current": 0.4, "max": 1.0},
                    "health": {"frac": 0.8, "current": 80, "max": 100},
                    "body_temperature": {"current": 36.8}}
    d = fp.vitals_from_model(M())
    assert d["o2_frac"] == 0.4
    assert d["health_frac"] == 0.8       # actor.vitals.health -> ring
    assert "suit_temp" not in d and "air_frac" not in d          # not in 5.0 telemetry -> not shown at all
    assert d["heart"] is None
    assert d["body_temp"] == 36.8


def test_badge_flashes_on_armistice_change_and_lawless():
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    import fps_panels as fp
    b = fp.JurisdictionBadge()
    b.set_state(fp.jurisdiction_state({"armistice": True, "jurisdiction": "UEE"}), 0)
    assert not b.flashing()
    b.set_state(fp.jurisdiction_state({"armistice": False, "jurisdiction": "UEE"}), 0)
    assert b.flashing() and b.flash_text == "LEAVING ARMISTICE"
    b._flash_until = 0
    b.set_state(fp.jurisdiction_state({"armistice": False, "jurisdiction": "Lawless"}), 2)
    assert b.flashing() and b.flash_text == "ENTERING LAWLESS SPACE"
    b._flash_until = 0
    b.set_state(fp.jurisdiction_state({"armistice": True, "jurisdiction": "UEE"}), 0)
    assert b.flashing() and b.flash_text == "ENTERING ARMISTICE"
    # ring shows HEALTH: low pulse follows health, not O2
    r = fp.VitalsRing()
    r.set_data({"health_frac": 0.2, "o2_frac": 0.9})
    assert r.low()
    r.set_data({"health_frac": 0.9, "o2_frac": 0.2})
    assert not r.low()
    r.set_data({"health_frac": 0.25})
    assert r.low()
    r.set_data({"o2_frac": 0.1})          # no health data -> no low pulse
    assert not r.low()
    assert app is not None


def test_ecg_speed_scales_with_heart_rate_and_flat_when_missing():
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    import fps_panels as fp
    e = fp.EcgTrace()
    e.resize(300, 60)
    e.show()
    e.set_hr(None)
    assert not e.active()
    e.set_hr(60)
    assert e.active()
    e._last -= 1.0
    before = e._phase
    e._tick()
    slow = (e._phase - before) % 1000
    e.set_hr(120)
    e._last -= 1.0
    before = e._phase
    e._tick()
    fast = (e._phase - before) % 1000
    assert fast > slow * 1.8
    e.hide()
    assert not e.active()
    r = fp.VitalsRing()
    r.set_data({"o2_frac": 0.9, "heart": 80, "body_temp": 36.8})
    assert r.ecg.hr == 80
    assert app is not None


def test_kill_feed_is_fixed_size_and_trimmed():
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    import time
    import nativedash as nd
    panel = nd.CombatLogPanel(rows=4)
    panel.resize(1100, 152)
    evs = [{"kind": "kill", "killer": "VeryLongPilotName_TheDestroyer_XXL_%d" % i,
            "victim": "AnotherExtremelyLongHandle-With-Dashes-%d" % i, "ts_unix": time.time() - i}
           for i in range(30)]
    fp = __import__("fps_panels")
    fp.render_kill_feed(panel, {"events": evs, "log_found": True, "player": "Me"})
    html = panel.body.text()
    assert html.count("<div") == fp.KILL_ROWS
    assert "…" in html
    fp.render_kill_feed(panel, {"events": evs, "log_found": True, "hot_grid": {"active": True, "count": 4}})
    assert panel.body.text().count("<div") == fp.KILL_ROWS
    assert app is not None
