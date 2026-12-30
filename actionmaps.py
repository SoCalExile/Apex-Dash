#!/usr/bin/env python3
"""Sync the dashboard's keypress fallback with YOUR Star Citizen binds.

Reads:
  * Star Citizen actionmaps.xml or an exported layout_*.xml  (kb1_ keyboard, js1_/js2_ sticks, mo1_ mouse)
  * optionally a JoyToKey profile (.cfg), which turns stick buttons into keyboard keys

and works out, for every dashboard button, which keyboard key Star Citizen will accept,
which stick buttons already do the same thing, and any conflicts.

  python actionmaps.py actionmaps.xml [JoyToKey.cfg] --report          # print the table
  python actionmaps.py actionmaps.xml [JoyToKey.cfg] --write           # update keybinds.json

actionmaps.xml only stores what you CHANGED; anything not listed keeps the game default
(sc_defaults_4.10.2.json, from public 4.10.2 lists). A rebind of "kb1_ " means you cleared
the keyboard bind.
"""
from __future__ import annotations

import argparse
import os
import configparser
import json
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEFAULT_ACTIONMAPS = r"C:\Program Files\Roberts Space Industries\StarCitizen\LIVE\user\client\0\Profiles\default\actionmaps.xml"

# dashboard bind name -> (button label, Star Citizen action ids in order of preference)
# Action ids verified against subliminal.gg's 4.10.2 binding database.
DASH: dict[str, tuple[str, list[str]]] = {
    "landing_gear":       ("Gear", ["v_toggle_landing_system"]),
    "decoupled_toggle":   ("Coupled", ["v_ifcs_vector_decoupling_toggle"]),
    "headlights":         ("Lights", ["v_lights"]),
    "doors_toggle":       ("Doors", ["v_toggle_all_doors"]),
    "quantum_mode":       ("Quantum (mode)", ["v_set_quantum_mode", "v_toggle_quantum_mode"]),
    "master_mode_scm":    ("SCM", ["v_master_mode_set_scm"]),
    "master_mode_nav":    ("NAV", ["v_master_mode_set_nav"]),
    "master_mode_cycle":  ("SCM/NAV cycle", ["v_master_mode_cycle", "v_master_mode_cycle_long"]),
    "mining_mode":        ("Mining", ["v_set_mining_mode", "v_toggle_mining_mode"]),
    "salvage_mode":       ("Salvage", ["v_set_salvage_mode", "v_toggle_salvage_mode"]),
    "scanning_mode":      ("Scan", ["v_set_scan_mode", "v_toggle_scan_mode"]),
    "quantum_dampener":   ("QD dampener", []),  # no such action in the 4.10.2 list
    "flight_ready":       ("Flight ready", ["v_flightready"]),
    "cruise_mode":        ("Cruise", ["v_ifcs_throttle_swap_mode"]),
    "weapon_group_prev":  ("Weapon group prev", ["v_weapon_preset_prev"]),
    "weapon_group_next":  ("Weapon group next", ["v_weapon_preset_next"]),
    "missile_count_inc":  ("Armed missiles +", ["v_weapon_increase_max_missiles"]),
    "missile_count_dec":  ("Armed missiles -", ["v_weapon_decrease_max_missiles"]),
    "subtarget_next":     ("Sub-target next", ["v_target_cycle_subitem_fwd"]),
    "subtarget_prev":     ("Sub-target previous", ["v_target_cycle_subitem_back"]),
    "toggle_chat":        ("Chat", ["toggle_chat"]),
    "power_all":          ("Ship power", ["v_power_toggle"]),
    "power_weapons":      ("Weapons on/off", ["v_power_toggle_weapons"]),
    "power_shields":      ("Shields on/off", ["v_power_toggle_shields"]),
    "power_engines":      ("Engines on/off", ["v_power_toggle_thrusters"]),
    "power_coolers":      ("Coolers on/off", []),
    "power_weapons_up":   ("Weapons +", ["v_engineering_assignment_weapons_increase"]),
    "power_weapons_down": ("Weapons -", ["v_engineering_assignment_weapons_decrease"]),
    "power_engines_up":   ("Engines +", ["v_engineering_assignment_engine_increase"]),
    "power_engines_down": ("Engines -", ["v_engineering_assignment_engine_decrease"]),
    "power_shields_up":   ("Shields +", ["v_engineering_assignment_shields_increase"]),
    "power_shields_down": ("Shields -", ["v_engineering_assignment_shields_decrease"]),
    "power_coolers_up":   ("Coolers +", ["v_cooler_throttle_up"]),
    "power_coolers_down": ("Coolers -", ["v_cooler_throttle_down"]),
    "power_reset":        ("Power reset", ["v_engineering_assignment_reset"]),
}
# Keys that intentionally share one key in the defaults (the game picks by ship/context)
INTENTIONAL_SHARED = [{"v_toggle_mining_mode", "v_toggle_salvage_mode", "v_toggle_refuel_mode"}]
HOLD_MODES = {"hold", "delayed_hold", "hold_no_retrigger", "delayed_hold_no_retrigger", "hold_toggle", "smart_toggle"}
# Words in quantum-dampener-like action ids, in case a future build adds one
QD_HINT = re.compile(r"qed|dampen|interdict|qdm|quantum_enforce", re.I)

# Windows virtual-key -> key name used by keysender / Star Citizen
VK = {0x08: "backspace", 0x09: "tab", 0x0D: "enter", 0x10: "lshift", 0x11: "lctrl", 0x12: "lalt", 0x14: "capslock",
      0x1B: "esc", 0x20: "space", 0x21: "pgup", 0x22: "pgdn", 0x23: "end", 0x24: "home", 0x25: "left", 0x26: "up",
      0x27: "right", 0x28: "down", 0x2D: "insert", 0x2E: "delete", 0x6A: "np_multiply", 0x6B: "np_add",
      0x6D: "np_subtract", 0x6E: "np_period", 0x6F: "np_divide", 0xA0: "lshift", 0xA1: "rshift", 0xA2: "lctrl",
      0xA3: "rctrl", 0xA4: "lalt", 0xA5: "ralt", 0xBA: "semicolon", 0xBB: "equals", 0xBC: "comma", 0xBD: "minus",
      0xBE: "period", 0xBF: "slash", 0xC0: "grave", 0xDB: "lbracket", 0xDC: "backslash", 0xDD: "rbracket",
      0xDE: "apostrophe"}
VK.update({0x30 + i: str(i) for i in range(10)})
VK.update({0x41 + i: chr(ord("a") + i) for i in range(26)})
VK.update({0x60 + i: f"np_{i}" for i in range(10)})
VK.update({0x70 + i: f"f{i + 1}" for i in range(12)})
MODS = ["lctrl", "rctrl", "lshift", "rshift", "lalt", "ralt"]
SC_ALIASES = {"escape": "esc", "np_add": "np_add", "rmenu": "ralt", "lmenu": "lalt"}


def norm_combo(parts: list[str]) -> str:
    parts = [SC_ALIASES.get(p.lower(), p.lower()) for p in parts if p]
    mods = sorted({p for p in parts if p in MODS}, key=MODS.index)
    rest = [p for p in parts if p not in MODS]
    if not rest and mods:  # modifier on its own
        rest, mods = [mods[-1]], mods[:-1]
    return "+".join(mods + rest)


# ---------------------------------------------------------------- readers
def read_actionmaps(path: Path) -> dict:
    """-> {action_id: {"map": actionmap, "kb": [..]|None, "kb_cleared": bool, "js": [..], "mo": [..]}}"""
    root = ET.parse(path).getroot()
    out: dict = {}
    for am in root.iter("actionmap"):
        for act in am.findall("action"):
            name = act.get("name")
            e = out.setdefault(name, {"map": am.get("name"), "kb": None, "kb_cleared": False, "js": [], "mo": []})
            for rb in act.findall("rebind"):
                inp = (rb.get("input") or "")
                mode = (rb.get("activationMode") or "").lower()
                taps = int(rb.get("multiTap") or 1)
                m = re.match(r"^(kb|js|mo|gp)(\d+)_(.*)$", inp)
                if not m:
                    continue
                dev, inst, key = m.group(1), m.group(2), m.group(3).strip()
                if dev == "kb":
                    if not key:
                        e["kb_cleared"] = True
                        e["kb"] = None
                        continue
                    e["kb"] = e["kb"] or []
                    e["kb"].append({"combo": norm_combo(key.split("+")), "mode": mode, "taps": taps})
                elif dev == "js" and key:
                    e["js"].append(f"js{inst}_{key}" + (f" ({mode})" if mode else ""))
                elif dev == "mo" and key:
                    e["mo"].append(f"mo{inst}_{key}" + (f" ({mode})" if mode else ""))
    return out


def read_joytokey(path: Path) -> list[dict]:
    """JoyToKey profile -> [{"stick": "Joystick 1", "input": "Button05", "combo": "lalt+m"}]"""
    cp = configparser.ConfigParser(strict=False, interpolation=None)
    cp.optionxform = str
    text = path.read_text(encoding="utf-8-sig", errors="replace")
    cp.read_string(text)
    out = []
    for sec in cp.sections():
        if not sec.lower().startswith("joystick"):
            continue
        for k, v in cp.items(sec):
            if not re.match(r"(?i)^(button|axis|pov)", k):
                continue
            fields = [f.strip() for f in v.split(",")]
            if not fields or fields[0] != "1" or len(fields) < 2:
                continue  # 1 = keyboard; 2 = mouse; others = special
            codes = [int(c, 16) for c in fields[1].split(":") if re.fullmatch(r"[0-9A-Fa-f]{1,2}", c) and int(c, 16)]
            names = [VK.get(c, f"vk_{c:02x}") for c in codes]
            if names:
                out.append({"stick": sec, "input": k, "combo": norm_combo(names)})
    return out


def sniff(path: Path) -> str:
    head = path.read_bytes()[:4096].decode("utf-8", "replace").lstrip("\ufeff \r\n\t")
    if head.startswith("<") or "<ActionMaps" in head or "<actionmap" in head:
        return "actionmaps"
    if re.search(r"^\[(General|Joystick)", head, re.M):
        return "joytokey"
    return "unknown"


def load_defaults() -> dict:
    p = HERE / "sc_defaults_4.10.2.json"
    return json.loads(p.read_text(encoding="utf-8"))["actions"] if p.exists() else {}


# ---------------------------------------------------------------- resolve
def effective_keyboard(user: dict, defaults: dict) -> dict:
    """action_id -> {"combo","hold","taps","from"} for the keyboard, user rebinds over defaults."""
    eff = {}
    for aid, d in defaults.items():
        eff[aid] = {"combo": d["kb"], "hold": d.get("mode") == "hold", "taps": 2 if d.get("mode") == "double" else 1,
                    "from": "game default 4.10.2"}
    for aid, e in user.items():
        if e["kb_cleared"]:
            eff.pop(aid, None)
        if e["kb"]:
            first = e["kb"][0]
            dflt_hold = defaults.get(aid, {}).get("mode") == "hold"
            m = first["mode"]
            hold = (m in HOLD_MODES or m.startswith("delayed")) if m and m not in ("press", "tap", "all") else dflt_hold
            if aid.endswith("_long") and m not in ("press", "tap"):
                hold = True  # "(Long Press)" actions need the key held
            taps = first["taps"] if first["taps"] > 1 else (2 if first["mode"] == "double_tap" else 1)
            eff[aid] = {"combo": first["combo"], "hold": hold, "taps": taps, "from": "your actionmaps"}
    return eff


def resolve(user: dict, j2k: list[dict], defaults: dict) -> dict:
    eff = effective_keyboard(user, defaults)
    by_key: dict[str, list[str]] = {}
    for aid, b in eff.items():
        by_key.setdefault(b["combo"], []).append(aid)
    j2k_by_key: dict[str, list[str]] = {}
    for j in j2k:
        j2k_by_key.setdefault(j["combo"], []).append(f'{j["stick"]} {j["input"]}')

    buttons = {}
    for name, (label, aids) in DASH.items():
        ids = list(aids)
        if name == "quantum_dampener":  # pick up a dampener action if the file has one
            ids += [a for a in list(user) + list(defaults) if QD_HINT.search(a)]
        kb = None
        for aid in ids:
            if aid in eff:
                kb = {"action": aid, **eff[aid]}
                break
        sticks, via_j2k = [], []
        for aid in ids:
            sticks += [f"{s}  [{aid}]" for s in user.get(aid, {}).get("js", [])]
            if aid in eff:
                via_j2k += [f"{s} -> {eff[aid]['combo']}  [{aid}]" for s in j2k_by_key.get(eff[aid]["combo"], [])]
        buttons[name] = {"label": label, "actions": ids, "kb": kb, "sticks": sticks, "joytokey": via_j2k}

    conflicts = []
    veh = lambda a: a.startswith("v_")  # noqa: E731  only ship/vehicle actions share the seat context
    for combo, aids_all in sorted(by_key.items()):
        aids = [a for a in aids_all if veh(a)]
        user_touched = [a for a in aids if eff[a]["from"] == "your actionmaps"]
        if len(aids) > 1 and user_touched and not any(set(aids) <= s for s in INTENTIONAL_SHARED):
            maps = {a: user.get(a, {}).get("map", "game default") for a in aids}
            conflicts.append(f"key {combo} is bound to several actions: " +
                             ", ".join(f"{a} ({maps[a]})" for a in aids) +
                             " (all ship actions, so they can clash in the pilot seat)")
    for combo, srcs in sorted(j2k_by_key.items()):
        if combo not in by_key:
            conflicts.append(f"JoyToKey sends {combo} from {', '.join(srcs)} but no Star Citizen keyboard action uses "
                             f"that key (dead button, or bound via a default this tool doesn't know)")
        elif len(srcs) > 1:
            conflicts.append(f"JoyToKey sends {combo} from several stick inputs: {', '.join(srcs)}")
    dash_keys: dict[str, list[str]] = {}
    for n, b in buttons.items():
        if b["kb"]:
            dash_keys.setdefault(b["kb"]["combo"], []).append(n)
    for combo, names in dash_keys.items():
        acts = {buttons[n]["kb"]["action"] for n in names}
        if len(acts) > 1 and not any(acts <= s for s in INTENTIONAL_SHARED):
            conflicts.append(f"tablet buttons {', '.join(names)} would all press {combo}, which the game reads as "
                             f"{', '.join(sorted(acts))}")
        other = [a for a in by_key.get(combo, []) if a not in acts and veh(a)
                 and not any(acts | {a} <= s for s in INTENTIONAL_SHARED)]
        if other:
            conflicts.append(f"tablet key {combo} ({', '.join(names)}) is also bound to {', '.join(other)} "
                             f"(ship action) - a tablet press can trigger that too")
    return {"buttons": buttons, "conflicts": conflicts}


def apply_to_keybinds(res: dict, cfg: dict) -> dict:
    binds = cfg.setdefault("binds", {})
    for name, b in res["buttons"].items():
        cur = binds.get(name, {}) if isinstance(binds.get(name), dict) else {}
        if b["kb"]:
            cur.update({"keys": b["kb"]["combo"], "hold": b["kb"]["hold"], "taps": b["kb"]["taps"],
                        "verified": b["kb"]["from"] == "your actionmaps",
                        "source": f'{b["kb"]["from"]} ({b["kb"]["action"]})'})
        else:
            cur.update({"keys": None, "hold": False, "verified": False,
                        "source": "no keyboard bind for " + (", ".join(b["actions"]) or "this (no game action)")})
        cur["sticks"] = b["sticks"] + b["joytokey"]
        binds[name] = cur
    return cfg


def load_files(paths: list[Path]) -> tuple[dict, list[dict], list[str]]:
    user: dict = {}
    j2k: list[dict] = []
    notes = []
    for p in paths:
        kind = sniff(p)
        if kind == "actionmaps":
            for aid, e in read_actionmaps(p).items():
                cur = user.setdefault(aid, {"map": e["map"], "kb": None, "kb_cleared": False, "js": [], "mo": []})
                if e["kb_cleared"]:
                    cur["kb_cleared"], cur["kb"] = True, None
                if e["kb"]:
                    cur["kb"], cur["kb_cleared"] = e["kb"], False
                cur["js"] = sorted(set(cur["js"] + e["js"]))
                cur["mo"] = sorted(set(cur["mo"] + e["mo"]))
            notes.append(f"{p.name}: Star Citizen actionmaps ({sum(1 for _ in read_actionmaps(p))} actions)")
        elif kind == "joytokey":
            got = read_joytokey(p)
            j2k += got
            notes.append(f"{p.name}: JoyToKey profile ({len(got)} keyboard assignments)")
        else:
            notes.append(f"{p.name}: not recognised (expected actionmaps XML or JoyToKey .cfg)")
    return user, j2k, notes


def report(res: dict, notes: list[str]) -> str:
    L = ["Files: " + "; ".join(notes), "",
         "| Tablet button | Keyboard key (tablet will press) | From | On your sticks |", "|---|---|---|---|"]
    for name, b in res["buttons"].items():
        kb = b["kb"]
        key = (kb["combo"].upper() + (" (hold)" if kb["hold"] else "") + (" x2" if kb["taps"] > 1 else "")) if kb else "**none**"
        frm = f'{kb["from"]} `{kb["action"]}`' if kb else ", ".join(f"`{a}`" for a in b["actions"]) or "no game action"
        st = "<br>".join(b["sticks"] + b["joytokey"]) or "-"
        L.append(f"| {b['label']} (`{name}`) | {key} | {frm} | {st} |")
    L += ["", "Needs a keyboard key (bind one in Star Citizen, then re-run):"]
    L += [f"- {b['label']} ({', '.join(b['actions']) or 'no game action exists'})" + (f" - on sticks: {', '.join(b['sticks'])}" if b["sticks"] else "")
          for b in res["buttons"].values() if not b["kb"]] or ["- (none)"]
    L += ["", "Conflicts / notes:"] + ([f"- {c}" for c in res["conflicts"]] or ["- none found"])
    return "\n".join(L)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("files", nargs="*", help="actionmaps.xml / layout_*_exported.xml / JoyToKey .cfg")
    ap.add_argument("--write", action="store_true", help="update keybinds.json")
    ap.add_argument("--keybinds", default=str(HERE / "keybinds.json"))
    ap.add_argument("--report", action="store_true", help="print the button table (default if --write not given)")
    ap.add_argument("--json", action="store_true", help="print the resolved result as JSON")
    a = ap.parse_args(argv)
    files = [Path(f) for f in a.files] or [Path(DEFAULT_ACTIONMAPS)]
    missing = [str(f) for f in files if not f.exists()]
    if missing:
        print("not found: " + ", ".join(missing))
        return 2
    user, j2k, notes = load_files(files)
    res = resolve(user, j2k, load_defaults())
    if a.json:
        print(json.dumps(res, indent=1))
    if a.report or not a.write:
        print(report(res, notes))
    if a.write:
        kp = Path(a.keybinds)
        cfg = json.loads(kp.read_text(encoding="utf-8")) if kp.exists() else {"enabled": False, "binds": {}}
        kp.write_text(json.dumps(apply_to_keybinds(res, cfg), indent=2) + "\n", encoding="utf-8")
        print(f"\nupdated {kp}")
    return 0


if __name__ == "__main__":
    sys.exit(main())


# ---------------------------------------------------------------- one-tap control sync (CONFIG > CONTROLS)
SC_ROOTS = [r"C:\Program Files\Roberts Space Industries\StarCitizen",
            r"D:\Program Files\Roberts Space Industries\StarCitizen",
            r"C:\Roberts Space Industries\StarCitizen"]
CHANNELS = ("PTU", "LIVE", "EPTU", "TECH-PREVIEW")
ACTIONMAPS_REL = Path("user") / "client" / "0" / "Profiles" / "default" / "actionmaps.xml"


def find_actionmaps_files(channel: str = "auto", extra: list | None = None, roots: list | None = None) -> list[dict]:
    """Existing actionmaps.xml files, newest first.
    channel 'auto' = every channel; otherwise only that channel (PTU / LIVE / EPTU / TECH-PREVIEW).
    extra = explicit paths (e.g. bridge --actionmaps, or a message 'paths' list); they count for any channel."""
    ch = str(channel or "auto").upper()
    found: dict[str, dict] = {}

    def add(p: Path, chan: str):
        try:
            if p.is_file():
                key = str(p.resolve()).lower()
                found.setdefault(key, {"path": p, "channel": chan, "mtime": p.stat().st_mtime})
        except OSError:
            pass

    for e in extra or []:
        p = Path(e)
        if p.is_dir():
            p = p / ACTIONMAPS_REL
        chan = next((c for c in CHANNELS if c.lower() in [x.lower() for x in p.parts]), "custom")
        if ch == "AUTO" or chan in (ch, "custom"):
            add(p, chan)
    for root in (roots if roots is not None else SC_ROOTS):
        for c in CHANNELS:
            if ch == "AUTO" or c == ch:
                add(Path(root) / c / ACTIONMAPS_REL, c)
    if roots is None:
        try:   # custom install locations: running game, saved folder, RSI Launcher libraries, drive scan
            import scpaths
            for d, _how in scpaths.discover_channel_dirs(scpaths.read_saved_dir()):
                c = d.name.upper()
                if ch == "AUTO" or c == ch:
                    add(d / ACTIONMAPS_REL, c)
        except Exception:
            pass
    return sorted(found.values(), key=lambda d: d["mtime"], reverse=True)


def sync_to_keybinds(paths=None, keybinds_path=None, channel: str = "auto", extra=None, roots=None,
                     joytokey=None) -> dict:
    """Read the player's Star Citizen binds and merge them into keybinds.json on disk.

    Existing custom keys are preserved when actionmaps.xml gives no keyboard key for that dash button.
    Returns {ok, source, channel, total_binds, custom_count, updated_count, unbound_count, conflicts, message}."""
    kb_path = Path(keybinds_path) if keybinds_path else HERE / "keybinds.json"
    out = {"ok": False, "source": None, "channel": None, "total_binds": 0, "custom_count": 0,
           "updated_count": 0, "unbound_count": 0, "conflicts": [], "message": ""}
    if paths:
        cands = [{"path": Path(p), "channel": next((c for c in CHANNELS if c in Path(p).parts), "custom"),
                  "mtime": 0} for p in paths if Path(p).is_file()]
    else:
        cands = find_actionmaps_files(channel, extra=extra, roots=roots)
    if not cands:
        where = "any channel" if str(channel or "auto").lower() == "auto" else str(channel).upper()
        out["message"] = (f"No Star Citizen actionmaps.xml found ({where}). Launch the game once so it writes "
                          "your controls, or pass --actionmaps <path> to the bridge.")
        return out
    src = cands[0]
    files = [src["path"]] + ([Path(joytokey)] if joytokey and Path(joytokey).is_file() else [])
    try:
        user, j2k, notes = load_files(files)
        if any("not recognised" in n for n in notes):
            out["message"] = "actionmaps.xml could not be read (is the game saving it right now?) — try again"
            return out
        res = resolve(user, j2k, load_defaults())
        cfg = json.loads(kb_path.read_text(encoding="utf-8-sig")) if kb_path.exists() else {"binds": {}}
    except Exception as e:  # never crash the bridge on a bad file
        out["message"] = f"Control sync failed: {e}"
        return out
    binds = cfg.setdefault("binds", {})
    updated = custom = unbound = 0
    for name, b in res["buttons"].items():
        cur = binds.get(name) if isinstance(binds.get(name), dict) else {}
        cur = dict(cur)
        before = cur.get("keys")
        from_user = bool(b["kb"]) and b["kb"]["from"] == "your actionmaps"
        cleared = any(user.get(a, {}).get("kb_cleared") for a in b["actions"])
        if from_user:
            cur.update({"keys": b["kb"]["combo"], "hold": b["kb"]["hold"], "taps": b["kb"]["taps"],
                        "verified": True, "source": f'{b["kb"]["from"]} ({b["kb"]["action"]})'})
            custom += 1
        elif before and not cleared:
            # untouched by actionmaps.xml: keep the existing key (custom edits, or the shipped default)
            pass
        elif b["kb"]:                               # no existing key: fall back to the game default
            cur.update({"keys": b["kb"]["combo"], "hold": b["kb"]["hold"], "taps": b["kb"]["taps"],
                        "verified": False, "source": f'{b["kb"]["from"]} ({b["kb"]["action"]})'})
        elif before:
            # untouched by actionmaps.xml (no keyboard key found): keep the existing custom/default key
            cur["source"] = cur.get("source") or "kept existing key (no keyboard bind in actionmaps.xml)"
        else:
            cur.update({"keys": None, "hold": False, "verified": False,
                        "source": "no keyboard bind for " + (", ".join(b["actions"]) or "this (no game action)")})
        cur["sticks"] = b["sticks"] + b["joytokey"]
        if cur.get("keys") != before:
            updated += 1
        if not cur.get("keys"):
            unbound += 1
        binds[name] = cur
    try:
        tmp = kb_path.with_suffix(kb_path.suffix + ".tmp")
        tmp.write_text(json.dumps(cfg, indent=1) + "\n", encoding="utf-8")
        os.replace(tmp, kb_path)
    except OSError as e:
        out["message"] = f"Could not write {kb_path.name}: {e}"
        return out
    total = sum(1 for n, v in binds.items() if not n.startswith("_") and isinstance(v, dict))
    chan = src["channel"]
    out.update({"ok": True, "source": str(src["path"]), "channel": chan, "total_binds": total,
                "custom_count": custom, "updated_count": updated, "unbound_count": unbound,
                "conflicts": list(res["conflicts"]),
                "message": f"Synced {total} binds from {chan} actionmaps.xml ({custom} custom, {unbound} unbound)"})
    return out
