"""FPS buttons must be allowed to use TriggerGameAction while telemetry is live."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import dash_extras as dx

FPS = [
    "toggleEquipHelmet",
    "toggle_flashlight",
    "mobiglas",
    "pc_pit_inventory",
    "visor_wipe",
    "headtrack_recenter_device",
    "hmd_recenter",
    "v_flight_advanced_hud_toggle",
]


def test_fps_buttons_are_allowed():
    for name in FPS:
        assert dx.action_allowed(name), name
    assert dx.action_allowed("v_starmap")


def test_combat_fire_stays_blocked():
    assert not dx.action_allowed("v_weapon_staggered_fire_toggle")
    assert not dx.action_allowed("v_weapon_countermeasure_decoy_launch")


def test_bridge_uses_allow_list_before_trigger():
    src = (Path(__file__).resolve().parents[1] / "bridge.py").read_text(encoding="utf-8")
    assert "ex.action_allowed(act_name)" in src
