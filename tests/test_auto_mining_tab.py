import re
from pathlib import Path

import auto_mining_tab as amt

ROOT = Path(__file__).resolve().parents[1]


def feed(ctl, t, enabled, kind, current, dt=0.0):
    return ctl.update(t + dt, enabled, kind, current)


def test_kind_mining_and_scan():
    assert amt.ship_mode_kind("ACTOR_OPERATOR_MODE_MINING", "SCM", "MISC Prospector", "SEATED") == "MINING"
    assert amt.ship_mode_kind(7, "VEHICLE_MASTER_MODE_SCM", "Drake Golem", "ACTOR_LOCOMOTION_STATE_SEATED") == "MINING"
    assert amt.ship_mode_kind("ACTOR_OPERATOR_MODE_SCANNING", "SCM", "Gatac Hyun", "SEATED") == "SCANNING"
    assert amt.ship_mode_kind(6, "NAV", "Aegis Avenger", "SEATED") == "SCANNING"
    # bogus seat-transition MINING on a non-mining ship, or in NAV, or on foot
    assert amt.ship_mode_kind("MINING", "SCM", "Gatac Hyun", "SEATED") == ""
    assert amt.ship_mode_kind("MINING", "VEHICLE_MASTER_MODE_NAVIGATION", "MISC Prospector", "SEATED") == ""
    assert amt.ship_mode_kind("SCANNING", "SCM", "MISC Prospector", "ON_FOOT") == ""
    assert amt.ship_mode_kind("FLIGHT", "SCM", "MISC Prospector", "SEATED") == ""


def test_enter_after_debounce_and_restore_previous():
    c = amt.AutoMiningTab(hold_s=1.5)
    assert c.update(0.0, True, "", "NAV") is None
    assert c.update(0.2, True, "MINING", "NAV") is None
    assert c.update(1.6, True, "MINING", "NAV") is None  # held 1.4s
    assert c.update(1.8, True, "MINING", "NAV") == "MINING"
    assert c.update(3.0, True, "SCANNING", "MINING") == "MINING"
    assert c.update(5.0, True, "", "MINING") == "MINING"  # exit not held yet
    assert c.update(6.6, True, "", "MINING") == "NAV"


def test_scan_also_opens_mining_tab():
    c = amt.AutoMiningTab(hold_s=1.5)
    c.update(0.0, True, "", "ALL")
    c.update(0.1, True, "SCANNING", "ALL")
    assert c.update(1.7, True, "SCANNING", "ALL") == "MINING"
    c.update(2.0, True, "FLIGHT", "MINING")
    assert c.update(3.6, True, "FLIGHT", "MINING") == "ALL"


def test_flicker_does_not_switch():
    c = amt.AutoMiningTab(hold_s=1.5)
    c.update(0.0, True, "", "CENTER")
    c.update(0.2, True, "MINING", "CENTER")
    c.update(0.8, True, "", "CENTER")
    assert c.update(2.0, True, "", "CENTER") is None
    c.update(2.2, True, "SCANNING", "CENTER")
    assert c.update(3.0, True, "SCANNING", "CENTER") is None
    assert c.update(3.8, True, "SCANNING", "CENTER") == "MINING"


def test_manual_tab_holds_until_next_mode_change():
    c = amt.AutoMiningTab(hold_s=1.5)
    c.update(0.0, True, "", "LEFT")
    c.update(0.1, True, "MINING", "LEFT")
    assert c.update(1.7, True, "MINING", "LEFT") == "MINING"
    c.manual()
    assert c.update(2.0, True, "MINING", "FPS") is None
    assert c.update(4.0, True, "MINING", "FPS") is None
    # mining -> scan is a mode change, so the tab comes back
    c.update(4.1, True, "SCANNING", "FPS")
    assert c.update(5.7, True, "SCANNING", "FPS") == "MINING"
    c.manual()
    assert c.update(6.0, True, "SCANNING", "NAV") is None
    # leaving does not restore after a manual choice
    c.update(6.2, True, "", "NAV")
    assert c.update(7.8, True, "", "NAV") is None


def test_toggle_off_does_not_switch_and_restores_if_showing():
    c = amt.AutoMiningTab(hold_s=1.5)
    c.update(0.0, False, "", "RIGHT")
    c.update(0.1, False, "MINING", "RIGHT")
    assert c.update(1.8, False, "MINING", "RIGHT") is None
    c2 = amt.AutoMiningTab(hold_s=1.5)
    c2.update(0.0, True, "", "RIGHT")
    c2.update(0.1, True, "SCANNING", "RIGHT")
    assert c2.update(1.8, True, "SCANNING", "RIGHT") == "MINING"
    assert c2.update(2.0, False, "SCANNING", "MINING") == "RIGHT"


def test_native_and_web_wire_display_only():
    native = (ROOT / "nativedash.py").read_text(encoding="utf-8")
    web = (ROOT / "web" / "apex.html").read_text(encoding="utf-8")
    assert "AUTO MINING TAB" in native and "AUTO MINING TAB" in web
    assert 'prefs.get("auto_mining_tab", True)' in native
    assert 'localStorage.getItem("apexAutoMiningTab")!=="0"' in web
    block = native.split("def _auto_mining_view", 1)[1].split("def toggle_mode", 1)[0]
    assert "send(" not in block
    assert "mining_power" not in block
    web_block = web.split("var AMT=", 1)[1].split("setInterval(amtTick", 1)[0]
    assert "send(" not in web_block and "fetch(" not in web_block
    assert "SCANNING" in web_block
