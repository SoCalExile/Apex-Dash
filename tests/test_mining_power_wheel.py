"""Mining beam power wheel notches must land on the Star Citizen window."""
import asyncio
import json
from pathlib import Path

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import keysender


class FakeWin:
    def __init__(self, under="StarCitizen.exe", rect=(100, 100, 900, 700), cursor=(10, 20)):
        self.under = under
        self.rect = rect
        self.cursor = cursor
        self.moves = []
        self.wheels = []
        self.focused = "StarCitizen.exe"

    def foreground_exe(self):
        return self.focused

    def cursor_pos(self):
        return self.cursor

    def set_cursor(self, x, y):
        self.cursor = (x, y)
        self.moves.append((x, y))

    def game_window_rect(self, process):
        return self.rect

    def window_exe_at(self, x, y):
        return self.under

    def key(self, name, up):
        if name in keysender._WHEEL and not up:
            self.wheels.append((name, self.cursor))


def _sender(tmp_path, keys="mwheel_down"):
    path = tmp_path / "keybinds.json"
    path.write_text(json.dumps({
        "enabled": True,
        "require_game_focus": True,
        "binds": {"mining_power_down": {"keys": keys}},
    }), encoding="utf-8")
    ks = keysender.KeySender(path, force_enable=True)
    ks.platform_ok = True
    ks.dry_run = False
    return ks


def test_wheel_is_sent_while_cursor_is_over_the_game(tmp_path):
    ks = _sender(tmp_path)
    win = FakeWin(cursor=(12, 34))
    ks._win = win
    ok, text = asyncio.run(ks.press("mining_power_down"))
    assert ok, text
    assert win.wheels == [("mwheel_down", (500, 400))]
    assert win.cursor == (12, 34)


def test_wheel_refuses_when_game_window_is_missing(tmp_path):
    ks = _sender(tmp_path)
    win = FakeWin(rect=None)
    ks._win = win
    ok, text = asyncio.run(ks.press("mining_power_down"))
    assert not ok
    assert "not sent" in text
    assert win.wheels == []


def test_wheel_refuses_when_another_window_covers_the_game(tmp_path):
    ks = _sender(tmp_path)
    win = FakeWin(under="msedge.exe", cursor=(5, 6))
    ks._win = win
    ok, text = asyncio.run(ks.press("mining_power_down"))
    assert not ok
    assert "not sent" in text
    assert win.wheels == []
    assert win.cursor == (5, 6)


def test_keyboard_bind_does_not_move_the_cursor(tmp_path):
    ks = _sender(tmp_path, keys="l")
    win = FakeWin(cursor=(8, 9))
    ks._win = win
    ok, text = asyncio.run(ks.press("mining_power_down"))
    assert ok, text
    assert win.moves == []
    assert win.cursor == (8, 9)


def test_native_dash_toasts_failed_action_result():
    src = Path(__file__).resolve().parents[1].joinpath("nativedash.py").read_text(encoding="utf-8")
    assert 'action_result" and m.get("ok") is False' in src


def test_release_script_checks_setup_asset():
    src = Path(__file__).resolve().parents[1].joinpath("tools", "release.ps1").read_text(encoding="utf-8")
    assert "Attaching $Setup" in src
    assert "No dist\\Apex-Dash-Setup.exe found" in src
    assert "Apex-Dash-Setup.exe is attached" in src
    assert "gh release upload" in src or "release upload $Tag $Setup" in src
