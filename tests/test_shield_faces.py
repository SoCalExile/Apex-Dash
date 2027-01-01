from pathlib import Path

import dash_extras
import shield_faces

ROOT = Path(__file__).resolve().parents[1]


def test_shield_actions_are_allowed_and_fire_stays_blocked():
    for name in shield_faces.SHIELD_ACTIONS.values():
        assert dash_extras.action_allowed(name), name
    assert not dash_extras.action_allowed("v_weapon_fire")
    assert "fire" in dash_extras.ACTION_DENY_HINTS


def test_live_style_actionmaps_override_defaults(tmp_path):
    xml = """<?xml version="1.0"?>
<ActionProfiles>
 <actionmap name="spaceship_defensive">
  <action name="v_shield_raise_level_forward"><rebind input="kb1_ralt+np_8"/></action>
  <action name="v_shield_raise_level_back"><rebind input="kb1_ralt+np_2"/></action>
  <action name="v_shield_raise_level_left"><rebind input="kb1_ralt+np_4"/></action>
  <action name="v_shield_raise_level_right"><rebind input="kb1_ralt+np_6"/></action>
  <action name="v_shield_raise_level_up"><rebind input="kb1_ralt+np_subtract"/></action>
  <action name="v_shield_raise_level_down"><rebind input="kb1_ralt+np_add"/></action>
  <action name="v_shield_reset_level"><rebind input="kb1_ralt+np_5"/></action>
 </actionmap>
</ActionProfiles>
"""
    p = tmp_path / "actionmaps.xml"
    p.write_text(xml, encoding="utf-8")
    binds = shield_faces.shield_key_binds(p)
    assert binds["shield_front"] == "ralt+np_8"
    assert binds["shield_back"] == "ralt+np_2"
    assert binds["shield_left"] == "ralt+np_4"
    assert binds["shield_right"] == "ralt+np_6"
    assert binds["shield_top"] == "ralt+np_subtract"
    assert binds["shield_bottom"] == "ralt+np_add"
    assert binds["shield_reset"] == "ralt+np_5"


def test_face_levels_only_when_separate_faces():
    one = {"vehicle.state.shields.faces.0": 1.0}
    assert shield_faces.face_levels(one) == {}
    four = {
        "vehicle.state.shields.faces.0": 0.8,
        "vehicle.state.shields.faces.1": 0.6,
        "vehicle.state.shields.faces.2": 0.4,
        "vehicle.state.shields.faces.3": 0.9,
    }
    got = shield_faces.face_levels(four)
    assert got["FRONT"] == 0.8 and got["BACK"] == 0.6
    assert got["LEFT"] == 0.4 and got["RIGHT"] == 0.9
    assert "TOP" not in got
    six = dict(four)
    six["vehicle.state.shields.faces.4"] = 0.5
    six["vehicle.state.shields.faces.5"] = 0.3
    got6 = shield_faces.face_levels(six)
    assert got6["TOP"] == 0.5 and got6["BOTTOM"] == 0.3


def test_not_sent_prefix():
    assert shield_faces.not_sent("no key bound").startswith("not sent:")
    assert shield_faces.not_sent("not sent: already") == "not sent: already"


def test_native_and_web_have_shield_pad():
    native = (ROOT / "nativedash.py").read_text(encoding="utf-8")
    web = (ROOT / "web" / "apex.html").read_text(encoding="utf-8")
    for label in ("FRONT", "BACK", "LEFT", "RIGHT", "TOP", "BOTTOM", "RESET", "SHIELDS"):
        assert label in native
        assert label in web
    assert "send_shield_face" in native
    assert "shield_front" in web and "v_shield_reset_level" in web
    assert 'data-slot="1"' in web and 'data-slot="2"' in web and 'data-slot="3"' in web
    assert "min-height:44px" in web
    bridge = (ROOT / "bridge.py").read_text(encoding="utf-8")
    assert "install_shield_binds" in bridge
    assert "not_sent" in bridge


def test_face_buttons_surround_the_dial():
    native = (ROOT / "nativedash.py").read_text(encoding="utf-8")
    web = (ROOT / "web" / "apex.html").read_text(encoding="utf-8")
    assert "shieldLay.addWidget(self._build_shield_pad()" not in native
    assert "def _place_shield_buttons" in native
    assert 'id="shieldPad"' in web
    assert "position:absolute" in web.split("#shieldPad{", 1)[1][:80]
    assert "shpGrid" not in web
    assert "send_shield_face" in native
    assert "shield_front" in web


def test_visible_faces_follow_reported_count():
    def st(n):
        return {f"vehicle.state.shields.faces.{i}": 0.5 for i in range(n)}
    assert shield_faces.visible_faces({}) == ("FRONT", "BACK")
    assert shield_faces.visible_faces(st(1)) == ()
    assert shield_faces.visible_faces(st(2)) == ("FRONT", "BACK")
    assert shield_faces.visible_faces(st(4)) == ("FRONT", "BACK", "LEFT", "RIGHT")
    assert shield_faces.visible_faces(st(6)) == ("FRONT", "BACK", "LEFT", "RIGHT", "TOP", "BOTTOM")


def test_clients_hide_unmatched_face_buttons():
    native = (ROOT / "nativedash.py").read_text(encoding="utf-8")
    web = (ROOT / "web" / "apex.html").read_text(encoding="utf-8")
    assert "visible_faces" in native
    assert "setVisible(face in shown)" in native
    assert "visibleShieldFaces" in web
    assert 'b.style.display = shown.indexOf(f)>=0 ? "" : "none"' in web
