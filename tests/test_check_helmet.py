"""On-foot 'Check Helmet!' warning: trigger logic (no breathable atmo + O2 falling while on foot)."""
import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import apex  # noqa: E402


def _t(o2, breath=False, loco="ACTOR_LOCOMOTION_STATE_ON_FOOT"):
    s = {"actor.vitals.oxygen.current": o2, "actor.vitals.oxygen.max": 1.0,
         "actor.state.locomotion": loco}
    if breath is not None:
        s["actor.environment.breathable_atmosphere"] = breath
    return apex.T(s)


def _run(seq, **kw):
    ch = apex.CheckHelmet()
    return [ch.update(_t(o2, **kw), ts) for ts, o2 in seq]


def test_triggers_when_no_atmo_and_o2_falling_on_foot():
    seq = [(0, 0.97), (1, 0.965), (2, 0.96), (3, 0.95), (4, 0.94), (5, 0.93)]
    out = _run(seq)
    assert out[-1] is True
    assert out[0] is False            # not enough history yet


def test_no_trigger_in_breathable_atmo_or_unknown_atmo():
    seq = [(i, 0.97 - i * 0.01) for i in range(7)]
    assert not any(_run(seq, breath=True))
    assert not any(_run(seq, breath=None))


def test_no_trigger_when_not_on_foot():
    seq = [(i, 0.97 - i * 0.01) for i in range(7)]
    assert not any(_run(seq, loco="ACTOR_LOCOMOTION_STATE_SEATED"))
    assert not any(_run(seq, loco="ACTOR_LOCOMOTION_STATE_EVA"))


def test_stops_when_o2_stops_falling_or_atmo_breathable():
    ch = apex.CheckHelmet()
    for i in range(7):
        ch.update(_t(0.97 - i * 0.01), i)
    assert ch.active
    # O2 flat for longer than the window -> stops
    for i in range(7, 14):
        ch.update(_t(0.91), i)
    assert not ch.active
    # falling again -> active again
    for i in range(14, 21):
        ch.update(_t(0.91 - (i - 13) * 0.01), i)
    assert ch.active
    # atmosphere becomes breathable -> stops immediately
    ch.update(_t(0.80, breath=True), 21)
    assert not ch.active


def test_small_noise_does_not_trigger():
    seq = [(i, 0.97 - i * 0.001) for i in range(8)]     # 0.1 % per second
    assert not any(_run(seq))


def test_clip_and_alert_registered_and_shipped():
    assert apex.ALERTS["check_helmet"][0] == "Check Helmet!"
    assert apex.ALERTS["check_helmet"][1] == 5
    for voice in apex.VOICES:
        assert (ROOT / "sounds" / voice / "standard" / "check_helmet.wav").exists(), voice


class _Player:
    def __init__(self):
        self.played = []

    def play(self, aid):
        self.played.append(aid)


def test_betty_repeats_every_5s_and_respects_mute(tmp_path):
    b = apex.Betty(player=_Player(), cfg_path=tmp_path / "betty.json")
    assert b.say("check_helmet", 100.0)
    assert not b.say("check_helmet", 103.0)
    assert b.say("check_helmet", 105.1)
    assert b.player.played == ["check_helmet", "check_helmet"]
    b.set_muted(True)
    assert not b.say("check_helmet", 111.0)
    assert b.player.played == ["check_helmet", "check_helmet"]


def test_dash_clients_flash_helmet_button():
    nd = (ROOT / "nativedash.py").read_text(encoding="utf-8")
    assert "def update_helmet_flash" in nd and 'self.m.APEX or {}).get("check_helmet")' in nd
    html = (ROOT / "web" / "apex.html").read_text(encoding="utf-8")
    assert "helmetwarn" in html and "APEX.check_helmet" in html
