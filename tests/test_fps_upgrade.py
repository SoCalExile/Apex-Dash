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


def test_health_ring_color_changes_as_health_drops():
    """HEALTH ring (arc + percent text): green >60%, yellow 40-60%, orange 25-40%, red <=25%."""
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    import fps_panels as fp
    want = {0.95: "#2de88a", 0.90: "#2de88a", 0.61: "#2de88a",
            0.60: "#ffe14a", 0.50: "#ffe14a", 0.40: "#ffe14a",
            0.39: "#ff8c1a", 0.33: "#ff8c1a", 0.26: "#ff8c1a",
            0.25: "#ff3b4e", 0.20: "#ff3b4e", 0.05: "#ff3b4e"}
    for hp, col in want.items():
        assert fp.health_color(hp).lower() == col, (hp, fp.health_color(hp))
    assert fp.health_color(None) != fp.C_GREEN
    # the ring actually paints with those colors (arc + percent text)
    from PySide6.QtGui import QImage
    for hp, col in ((0.90, "#2de88a"), (0.50, "#ffe14a"), (0.33, "#ff8c1a")):
        r = fp.VitalsRing()
        r.resize(520, 196)
        r.set_data({"health_frac": hp, "heart": 80, "body_temp": 36.8})
        img = QImage(r.size(), QImage.Format_ARGB32)
        img.fill(0)
        r.render(img)
        target = int(col[1:], 16)
        hits = sum(1 for y in range(img.height()) for x in range(img.width() // 2)
                   if (img.pixel(x, y) & 0xFFFFFF) == target)
        assert hits > 40, (hp, col, hits)
    # low health keeps the red pulse
    r = fp.VitalsRing()
    r.set_data({"health_frac": 0.20})
    assert r.low()
    html = (ROOT / "web" / "apex.html").read_text(encoding="utf-8")
    assert "function fpsHealthColor(hp)" in html
    assert 'if(hp<=0.25) return "#ff3b4e"; if(hp<0.40) return "#ff8c1a"; if(hp<=0.60) return "#ffe14a"; return "#2de88a";' in html
    assert "arc.style.stroke = hcol;" in html
    assert '$("fpsHp").style.color = (low || hp===null) ? "" : hcol;' in html
    assert "#fpsVitalsRing.low svg .arc{stroke:#ff3b4e;animation:fpsPulse" in html   # red pulse unchanged
    assert app is not None


def test_oxygen_bar_is_purple_and_differs_from_thirst():
    import nativedash as nd
    rows = {k: c for k, _, c in nd.VitalsPanel.ROWS}
    assert rows["oxygen"].lower() == "#a66bff"
    assert rows["thirst"].lower() == "#28e0ff"
    assert rows["hunger"].lower() == "#ffaa22"
    assert rows["oxygen"].lower() != rows["thirst"].lower()
    html = (ROOT / "web" / "apex.html").read_text(encoding="utf-8")
    assert 'vitRow("OXYGEN", frac("actor.vitals.oxygen"), "#a66bff")' in html
    assert 'vitRow("THIRST", frac("actor.vitals.thirst"), "#28e0ff")' in html


def test_pilot_vitals_auec_color_differs_from_thirst():
    '''Lower PILOT VITALS aUEC is silver-white in Neon and Tactical, distinct from cyan THIRST.'''
    from PySide6.QtWidgets import QApplication
    from PySide6.QtGui import QImage
    import nativedash as nd
    import dash_theme as theme
    app = QApplication.instance() or QApplication([])
    rows = {k: c for k, _, c in nd.VitalsPanel.ROWS}
    thirst = rows["thirst"].lower()

    def pixels(img, x0, y0, x1, y1):
        return {img.pixelColor(x, y).name()
                for y in range(int(y0), int(y1)) for x in range(int(x0), int(x1))}

    previous = theme.NAME
    try:
        for name in ("neon", "tactical"):
            theme.set_theme(name)
            vp = nd.VitalsPanel()
            vp.resize(900, 400)
            vp.set_vitals({"oxygen": {"frac": 0.86}, "hunger": {"frac": 0.78}, "thirst": {"frac": 0.71}})
            vp.set_law(0, 1284500)

            def render():
                img = QImage(vp.size(), QImage.Format_ARGB32)
                img.fill(0)
                vp.render(img)
                return img

            img = render()
            left, right = 15.0, 885.0
            width = right - left
            bottom_h = max(92.0, (399.0 - 27.0) * 0.27)
            by = 399.0 - 6 - bottom_h
            cw = (width - 20) * 0.36
            cw2 = (width - 20) * 0.34
            x = left + cw + 10
            cell_top = by + 6
            label = pixels(img, x, cell_top, x + cw2, cell_top + 16)
            value = pixels(img, x, cell_top + 18, x + cw2, 399.0 - 6 - 4)
            assert "#e6ebf2" in value, name
            assert "#e6ebf2" != thirst, name
            assert thirst not in value and "#b8c0cc" not in value, name
            assert "#b8c0cc" in label and thirst not in label, name
            assert thirst in pixels(img, left, 27, right, by - 1), name
            vp.set_law(0, None)
            missing = pixels(render(), x, cell_top + 18, x + cw2, 399.0 - 6 - 4)
            assert nd.C_MUTED.name() in missing and "#e6ebf2" not in missing, name
    finally:
        theme.set_theme(previous)

    html = (ROOT / "web" / "apex.html").read_text(encoding="utf-8")
    web_thirst = html.split('vitRow("THIRST", frac("actor.vitals.thirst"), "', 1)[1].split('"', 1)[0].lower()
    band = html.split("function vitCard()", 1)[1].split("// FPS environment card", 1)[0]
    before, after = band.split(">aUEC</span>", 1)
    web_label = before.rsplit('style="color:', 1)[1].split('"', 1)[0].lower()
    value_expr = after.split(">", 2)[0]
    web_value = value_expr.split(':"', 1)[1].split('"', 1)[0].lower()
    assert web_value == "#e6ebf2" and web_label == "#b8c0cc"
    assert web_value != web_thirst.lower() and web_label != web_thirst.lower()
    assert app is not None


def test_kindle_pilot_vitals_auec_formatting_and_full_value_tooltip():
    import shutil
    import subprocess
    import pytest

    if shutil.which("node") is None:
        pytest.skip("node not installed")
    html = (ROOT / "web" / "apex.html").read_text(encoding="utf-8")
    code = html[html.index("function fpsAuec(v){"):html.index("// FPS environment card")]
    cases = [
        [0, "0"], [52300, "52,300"], [999999, "999,999"],
        [1000000, "1M"], [1284500, "1.28M"], [98765432, "98.77M"],
        [1000000000, "1B"], [999999999, "1B"], [1250000000000, "1.25T"],
        [-1284500, "-1.28M"], [None, "—"],
    ]
    script = """
var vm = require("vm");
var input = JSON.parse(require("fs").readFileSync(0, "utf8"));
var current = null, window = {addEventListener:function(){}};
var ctx = {
  window:window, document:{}, $:function(){return null;},
  num:function(k){return k === "actor.state.uec_balance" ? current : null;},
  frac:function(){return null;},
  vitRow:function(){return "";}
};
vm.createContext(ctx);
vm.runInContext(input.code, ctx);
var out = input.cases.map(function(c){ current=c[0]; return [ctx.fpsAuec(current), ctx.vitCard()]; });
out.push([ctx.fpsAuec(undefined), ctx.fpsAuec(NaN), ctx.fpsAuec(Infinity)]);
console.log(JSON.stringify(out));
"""
    env = dict(os.environ, LANG="en_US.UTF-8", LC_ALL="en_US.UTF-8", LANGUAGE="en_US")
    res = subprocess.run(["node", "-e", script], input=json.dumps({"code": code, "cases": cases}),
                         capture_output=True, text=True, encoding="utf-8", timeout=30, env=env)
    assert res.returncode == 0, res.stderr
    out = json.loads(res.stdout)
    for (value, expected), (formatted, card) in zip(cases, out):
        assert formatted == expected, (value, formatted)
        column = card.split(">aUEC</span>", 1)
        assert ">" + expected + "</span>" in column[1]
        if value is None:
            assert " title=" not in card
        else:
            tooltip = 'title="' + f"{value:,}" + ' aUEC"'
            assert card.count(tooltip) == 2, (value, card)
    assert out[-1] == ["—", "—", "—"]
