"""First-run setup wizard state (no UI).

The wizard is shown automatically only on a first run. The answer is stored in
setup_wizard.json ({"setup_wizard_done": true/false}).

First-run rule, used only while setup_wizard.json does not exist yet:
  * Existing user (treated as done, never nagged) when ANY personal settings file
    already exists with real values: betty.json, qrf.json, launcher.json,
    keybinds.json, native_dash.json, dash_extras.json, wingman.json, org_relay.json.
    "Real values" means a JSON object with at least one key.
    launcher.json is ignored when it only holds the launcher's own auto-detected
    folder cache (ptu_dir plus ptu_dir_manual=false), because a brand-new install
    writes that on first start.
  * Also an existing user when the Star Citizen folder is already detected AND
    Game Telemetry is already turned on (the Dash was clearly set up before).
  * Otherwise this is a new user and the wizard is shown.
The decision is written to setup_wizard.json the first time it is made, so later
changes to settings files do not bring the wizard back. Finishing or closing the
wizard sets setup_wizard_done=true. RUN SETUP AGAIN opens it without clearing the flag.
"""
from __future__ import annotations

import json
from pathlib import Path

FLAG_FILE = "setup_wizard.json"
PERSONAL_FILES = (
    "betty.json", "qrf.json", "launcher.json", "keybinds.json", "native_dash.json",
    "dash_extras.json", "wingman.json", "org_relay.json",
)

STEPS = ("welcome", "folder", "telemetry", "phone", "discord", "testers", "betty", "done")


def wizard_steps(tester_invite: str = "") -> list:
    """Ordered steps. The testers Discord step is left out while the invite is empty or a placeholder."""
    steps = list(STEPS)
    if not str(tester_invite or "").strip():
        steps.remove("testers")
    return steps


def _read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:
        return None


def _launcher_is_auto_cache(data: dict) -> bool:
    """launcher.json written by the launcher itself only caches the auto-detected folder."""
    keys = {str(k) for k in data if not str(k).startswith("_")}
    if not keys:
        return True
    if keys <= {"ptu_dir", "ptu_dir_manual"} and data.get("ptu_dir_manual") is False:
        return True
    return False


def personal_config_present(root: Path) -> bool:
    root = Path(root)
    for name in PERSONAL_FILES:
        data = _read_json(root / name)
        if not isinstance(data, dict):
            continue
        if name == "launcher.json" and _launcher_is_auto_cache(data):
            continue
        if any(not str(k).startswith("_") for k in data):
            return True
    return False


def existing_user(root: Path, folder_found: bool = False, telemetry_on: bool = False) -> bool:
    if personal_config_present(root):
        return True
    return bool(folder_found and telemetry_on)


def read_flag(root: Path):
    data = _read_json(Path(root) / FLAG_FILE)
    if isinstance(data, dict) and "setup_wizard_done" in data:
        return bool(data.get("setup_wizard_done"))
    return None


def write_flag(root: Path, done: bool) -> None:
    path = Path(root) / FLAG_FILE
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"setup_wizard_done": bool(done)}, indent=1), encoding="utf-8")
    tmp.replace(path)


def should_show(root: Path, folder_found: bool = False, telemetry_on: bool = False) -> dict:
    """Return {show, done, reason}. Persists the first decision."""
    flag = read_flag(root)
    if flag is True:
        return {"show": False, "done": True, "reason": "finished"}
    if flag is False:
        return {"show": True, "done": False, "reason": "not finished"}
    if existing_user(root, folder_found, telemetry_on):
        write_flag(root, True)
        return {"show": False, "done": True, "reason": "existing user"}
    write_flag(root, False)
    return {"show": True, "done": False, "reason": "first run"}


def mark_done(root: Path) -> dict:
    write_flag(root, True)
    return {"show": False, "done": True, "reason": "finished"}


def step_completion(status: dict | None, lan_client: bool = False, betty_voice: str | None = None) -> dict:
    """Which wizard steps are already satisfied, from /api/setup-status."""
    steps = (status or {}).get("steps") or {}
    folder = steps.get("folder") or {}
    tele = steps.get("telemetry") or {}
    discord = steps.get("discord") or {}
    return {
        "folder": bool(folder.get("ok")),
        "telemetry": bool(tele.get("ok")),
        "phone": bool(lan_client),
        "discord": bool(discord.get("ok")),
        "betty": True,  # Apex is the default voice even before betty.json exists
    }
