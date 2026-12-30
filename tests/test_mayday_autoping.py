"""MAYDAY auto location ping: one safe /showlocation after a MAYDAY, then edit the same alert
with Position + PIN ON MY DASH (never pings again). Toggle persisted in qrf.json.

All Discord / relay traffic and all key/clipboard actions are faked; nothing is posted or typed.
"""
import asyncio
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import bridge  # noqa: E402
import qrf  # noqa: E402

ROLE = "123456789012345678"
SHIP = {"actor.state.player_name": "Ace", "actor.state.locomotion": "SEATED",
        "vehicle.state.name": "MISC_Prospector_123456789", "vehicle.state.shields.level": 0.5}
NOFIX = {"nearby": [], "spot": {"body_name": "Lyria"}}
FIX = {"nearby": [{"name": "Shubin SM0-22", "dist_m": 1200.0}],
       "spot": {"body_name": "Lyria", "lat_deg": -12.3456, "lon_deg": 45.6789}}
MID = "998877665544332211"


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def _mgr(tmp_path, mode="webhook", **extra):
    cfg = {"role_id": ROLE, "callsign": "Ace", **extra}
    if mode == "webhook":
        cfg["webhook_url"] = "https://discord.com/api/webhooks/1234567890/" + "x" * 30
    else:
        cfg.update(relay_url="https://relay.example.invalid", relay_token="tok")
    path = tmp_path / "qrf.json"
    path.write_text(json.dumps(cfg), encoding="utf-8")
    clk = Clock()
    m = qrf.QrfManager(path, clock=clk)
    m.clk = clk
    m.posts, m.edits = [], []

    def poster(url, payload):
        m.posts.append(payload)
        return 200, json.dumps({"id": MID})

    def relay_poster(url, body, token):
        m.posts.append(body)
        return 200, json.dumps({"ok": True, "message_id": MID})

    def sender(url, payload, method="POST", token=""):
        m.edits.append({"url": url, "payload": payload, "method": method})
        return 200, ""

    m.poster, m.relay_poster, m.sender = poster, relay_poster, sender
    return m


class FakeVG:
    def __init__(self):
        self.fix = None
        self.snap = dict(NOFIX)

    def snapshot(self):
        return dict(self.snap)

    def new_fix(self):
        self.fix = {"t": 5.0, "lat": -12.3456, "lon": 45.6789}
        self.snap = json.loads(json.dumps(FIX))


class Hub:
    def __init__(self, q):
        self.qrf = q
        self.vg = FakeVG()
        self.keys = object()
        self.state = dict(SHIP)
        self.demo = None
        self.sent = []

    def broadcast(self, msg):
        self.sent.append(msg)


async def _yes(hub):
    return True


async def _no(hub):
    return False


def _run(mode, tmp_path, *, enabled=None, focused=True, fix_on_ping=True, fix_later=False,
         clear_before_fix=False):
    extra = {} if enabled is None else {"mayday_autoping": enabled}
    m = _mgr(tmp_path, mode, **extra)
    hub = Hub(m)
    calls = []

    async def ping(keys, vg):
        calls.append(1)
        if fix_on_ping:
            vg.new_fix()
            return {"ok": True, "fix": True, "sent": True}
        return {"ok": False, "fix": False, "sent": True, "miss": True}

    async def sleep(dt):
        m.clk.t += dt
        if fix_later and m.clk.t > 1003.0 and hub.vg.fix is None:
            hub.vg.new_fix()
        if clear_before_fix and hub.vg.fix is None:
            m.open_alert = None
        await asyncio.sleep(0)

    async def go():
        assert (await m.send_alert(SHIP, NOFIX))["ok"]
        target = m.autoping_target()
        assert target is not None and not target.get("autoping_started")
        target["autoping_started"] = True
        return await bridge.mayday_autoping(hub, m, target, ping=ping,
                                            focused=_yes if focused else _no, sleep=sleep)
    out = asyncio.run(go())
    return m, hub, calls, out


def _fields(embed):
    return {f["name"]: f["value"] for f in embed["fields"]}


def test_default_on_and_toggle_persists(tmp_path):
    m = _mgr(tmp_path)
    assert m.public_status()["mayday_autoping"] is True
    assert m.compact()["mayday_autoping"] is True
    assert m.update_config({"mayday_autoping": False})["ok"]
    saved = json.loads((tmp_path / "qrf.json").read_text())
    assert saved["mayday_autoping"] is False
    assert qrf.QrfManager(tmp_path / "qrf.json").public_status()["mayday_autoping"] is False
    m.update_config({"mayday_autoping": True})
    assert qrf.QrfManager(tmp_path / "qrf.json").compact()["mayday_autoping"] is True
    # saving other settings keeps the toggle
    m.update_config({"mayday_autoping": False})
    m.update_config({"callsign": "Bob"})
    assert qrf.QrfManager(tmp_path / "qrf.json").cfg["mayday_autoping"] is False


async def _async_noop():
    pass


def test_webhook_autoping_once_and_edit_adds_position_and_pin(tmp_path):
    m, hub, calls, out = _run("webhook", tmp_path)
    assert out == "edited"
    assert len(calls) == 1
    assert len(m.posts) == 1
    assert "no recent /showlocation fix" in _fields(m.posts[0]["embeds"][0])["Position"]
    assert len(m.edits) == 1
    e = m.edits[0]
    assert e["method"] == "PATCH" and e["url"].endswith("/messages/" + MID)
    f = _fields(e["payload"]["embeds"][0])
    assert "-12.3456, 45.6789" in f["Position"]
    pin = [v for k, v in f.items() if "PIN ON MY DASH" in k]
    assert pin and "](http://127.0.0.1:8765/pin?" in pin[0]
    assert e["payload"]["allowed_mentions"] == {"parse": [], "roles": [], "users": []}
    assert "pin" not in e["payload"]
    # a later threat chip keeps the new position
    assert asyncio.run(m.update_threat("ships"))["ok"]
    f2 = _fields(m.edits[-1]["payload"]["embeds"][0])
    assert "-12.3456, 45.6789" in f2["Position"] and f2["⚔️ THREAT"]
    assert len(calls) == 1                                   # threat edits never ping


def test_relay_autoping_edit_uses_threat_update_with_pin(tmp_path):
    m, hub, calls, out = _run("relay", tmp_path)
    assert out == "edited" and len(calls) == 1 and len(m.edits) == 1
    e = m.edits[0]
    b = e["payload"]
    assert e["url"].endswith("/alert") and b["kind"] == "threat_update" and b["message_id"] == MID
    f = _fields(b["embed"])
    assert "-12.3456, 45.6789" in f["Position"]
    pin = [v for k, v in f.items() if "PIN ON MY DASH" in k]
    aid = m.posts[0]["alert_id"]
    assert pin and ("https://relay.example.invalid/pin/" + aid) in pin[0]
    assert b["alert_id"] == aid and b["pin"] and b["pin"]["lat"] == pytest.approx(-12.3456)
    assert "<@&" not in b["content"]


def test_disabled_never_pings(tmp_path):
    m, hub, calls, out = _run("webhook", tmp_path, enabled=False)
    assert out == "off" and calls == [] and m.edits == []


def test_not_focused_skips_silently(tmp_path):
    m, hub, calls, out = _run("relay", tmp_path, focused=False)
    assert out == "not_focused" and calls == [] and m.edits == []


def test_late_fix_within_window_is_used(tmp_path):
    m, hub, calls, out = _run("webhook", tmp_path, fix_on_ping=False, fix_later=True)
    assert out == "edited" and len(calls) == 1 and len(m.edits) == 1


def test_no_fix_no_edit(tmp_path):
    m, hub, calls, out = _run("webhook", tmp_path, fix_on_ping=False)
    assert out == "no_fix" and len(calls) == 1 and m.edits == []
    assert m.clk.t - 1000.0 >= 20.0


def test_all_clear_before_fix_no_edit(tmp_path):
    m, hub, calls, out = _run("webhook", tmp_path, fix_on_ping=False, fix_later=True, clear_before_fix=True)
    assert out == "closed" and m.edits == []


def test_bridge_starts_autoping_only_from_mayday_send():
    src = (ROOT / "bridge.py").read_text(encoding="utf-8")
    send = src[src.index("async def qrf_send"):src.index("async def qrf_all_clear")]
    assert "_mayday_autoping_start()" in send
    assert 'a["autoping_started"] = True' in send
    assert src.count("_mayday_autoping_start()") == 2          # the definition + the MAYDAY send only
    assert src.count("create_task(mayday_autoping(") == 1
    assert "send_showlocation_ex" in src[src.index("async def mayday_autoping"):src.index("AUTOPING_MAX_MISSES = 2")]
