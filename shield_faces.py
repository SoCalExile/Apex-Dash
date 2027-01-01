"""Shield face controls: action names, keybind fallback, and face levels.

The live 5.0 ListTriggerableActions list does not include the shield face actions,
so the Dash falls back to the keyboard binds in the player's LIVE actionmaps.xml.
Those binds are registered with the existing keysender, which restores game focus.
Keyboard keys do not move the cursor.
"""
from __future__ import annotations

from pathlib import Path

SHIELD_ACTIONS = {
    "FRONT": "v_shield_raise_level_forward",
    "BACK": "v_shield_raise_level_back",
    "LEFT": "v_shield_raise_level_left",
    "RIGHT": "v_shield_raise_level_right",
    "TOP": "v_shield_raise_level_up",
    "BOTTOM": "v_shield_raise_level_down",
    "RESET": "v_shield_reset_level",
}
SHIELD_BINDS = {
    "FRONT": "shield_front",
    "BACK": "shield_back",
    "LEFT": "shield_left",
    "RIGHT": "shield_right",
    "TOP": "shield_top",
    "BOTTOM": "shield_bottom",
    "RESET": "shield_reset",
}
# Star Citizen defaults, used only when actionmaps.xml does not mention the action.
SC_DEFAULT_KEYS = {
    "FRONT": "np_8",
    "BACK": "np_2",
    "LEFT": "np_4",
    "RIGHT": "np_6",
    "TOP": "np_9",
    "BOTTOM": "np_3",
    "RESET": "np_5",
}
ACTION_TO_BIND = {SHIELD_ACTIONS[k]: SHIELD_BINDS[k] for k in SHIELD_ACTIONS}
SHIELD_BIND_NAMES = frozenset(SHIELD_BINDS.values())


def _combo_from_actionmaps(face: str, maps: dict) -> str | None:
    """Keyboard combo from actionmaps, '' if the player cleared it, None if not listed."""
    entry = maps.get(SHIELD_ACTIONS[face])
    if not entry:
        return None
    kb = entry.get("kb") or []
    if kb:
        return str(kb[0].get("combo") or "")
    if entry.get("kb_cleared"):
        return ""
    return None


def shield_key_binds(actionmaps_path: str | Path | None = None) -> dict[str, str]:
    """bind name -> keyboard combo. Missing actionmaps entries use the SC defaults."""
    maps = {}
    path = Path(actionmaps_path) if actionmaps_path else None
    if path is None:
        try:
            import actionmaps
            found = actionmaps.find_actionmaps_files("LIVE")
            if found:
                path = Path(found[0]["path"])
        except Exception:
            path = None
    if path is not None and path.is_file():
        try:
            import actionmaps
            maps = actionmaps.read_actionmaps(path)
        except Exception:
            maps = {}
    out = {}
    for face, bind in SHIELD_BINDS.items():
        combo = _combo_from_actionmaps(face, maps)
        if combo is None:
            combo = SC_DEFAULT_KEYS[face]
        if combo:
            out[bind] = combo
    return out


def install_shield_binds(keys, actionmaps_path: str | Path | None = None) -> dict[str, str]:
    """Add shield face binds to keysender unless keybinds.json already names them."""
    if keys is None:
        return {}
    added = {}
    from keysender import parse_combo
    for bind, combo in shield_key_binds(actionmaps_path).items():
        if bind in keys.binds:
            continue
        try:
            parsed = parse_combo(combo)
        except ValueError:
            continue
        keys.binds[bind] = {"keys": parsed, "label": combo, "hold": False, "taps": 1, "verified": True}
        added[bind] = combo
    return added


def face_levels(state: dict) -> dict[str, float]:
    """Per-face shield levels 0..1, only when telemetry reports separate faces.

    Index order used by the existing shield display: 0 front, 1 back, 2 left, 3 right.
    A 6-face ship is read as those four plus 4 top and 5 bottom.
    One face is a bubble shield, so no face levels are returned.
    """
    faces = []
    for i in range(6):
        v = state.get(f"vehicle.state.shields.faces.{i}")
        if v is None:
            break
        try:
            f = float(v)
        except (TypeError, ValueError):
            break
        faces.append(max(0.0, min(1.0, f / 100.0 if f > 1.5 else f)))
    names = {2: ("FRONT", "BACK"), 4: ("FRONT", "BACK", "LEFT", "RIGHT"),
             6: ("FRONT", "BACK", "LEFT", "RIGHT", "TOP", "BOTTOM")}.get(len(faces))
    if not names:
        return {}
    return dict(zip(names, faces))



def reported_face_count(state: dict) -> int | None:
    """How many shield faces telemetry reports, or None when none are reported."""
    n = 0
    for i in range(6):
        if state.get(f"vehicle.state.shields.faces.{i}") is None:
            break
        n += 1
    return n or None


def visible_faces(state: dict) -> tuple[str, ...]:
    """Face buttons to show for the current ship.

    2 faces: FRONT, BACK. 4 faces: also LEFT, RIGHT. 6 faces: also TOP, BOTTOM.
    1 face is a bubble shield: no face buttons. Unknown or no telemetry: FRONT, BACK.
    RESET is always shown and is not included here.
    """
    n = reported_face_count(state)
    if n == 1:
        return ()
    if n == 4:
        return ("FRONT", "BACK", "LEFT", "RIGHT")
    if n == 6:
        return ("FRONT", "BACK", "LEFT", "RIGHT", "TOP", "BOTTOM")
    return ("FRONT", "BACK")

def not_sent(text: str) -> str:
    t = str(text or "shield command failed")
    if "not sent" in t.lower():
        return t
    return "not sent: " + t
