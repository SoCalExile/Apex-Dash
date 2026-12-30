"""CONFIG > SETUP checklist status (plain logic, no UI).

Four steps: Star Citizen folder, Game Telemetry, phone/tablet pairing, Discord QRF.
Each step is {"ok": bool, "chip": text, "detail": text}. Discord is optional: when it is not
connected it shows amber ("optional") and does not count as a problem, so CONFIG does not keep
opening on SETUP for members who never use Discord.
"""
from __future__ import annotations

import os

# Invite for the Apex Dash testers Discord (bugs: #dash-bugs forum, and help).
# Empty or REPLACE_ME hides the join step and links.
TESTER_DISCORD_INVITE = "https://discord.gg/5wUKbwYUcw"


def tester_invite() -> str:
    """Real invite URL, or empty when it is still the placeholder. Env APEX_TESTER_DISCORD_INVITE overrides (tests/screenshots)."""
    url = str(os.environ.get("APEX_TESTER_DISCORD_INVITE", TESTER_DISCORD_INVITE) or "").strip()
    if not url or "REPLACE_ME" in url.upper():
        return ""
    if not url.lower().startswith(("https://", "http://")):
        return ""
    return url


def _step(ok, chip, detail="", optional=False):
    return {"ok": bool(ok), "chip": chip, "detail": detail, "optional": bool(optional)}


def build(folder: dict | None, telemetry_cfg: list | None, telemetry_live: bool,
          lan_url: str | None, qrf: dict | None, synced: bool | None = None) -> dict:
    folder = folder or {}
    mode = folder.get("mode") or "none"
    path = folder.get("path") or ""
    if mode in ("auto", "manual") and path:
        src = "picked by you" if mode == "manual" else "found automatically"
        f = _step(True, "Game found ✓", f"{path} ({src})")
    else:
        f = _step(False, "Game not found ✗", "Tap BROWSE and pick your Star Citizen folder.")

    chans = telemetry_cfg or []
    on = [c for c in chans if c.get("enabled")]
    if telemetry_live:
        t = _step(True, "Receiving data ✓", "Star Citizen is sending data to the Dash.")
    elif on:
        names = ", ".join(str(c.get("channel")) for c in on)
        t = _step(True, "Turned on ✓", f"Game Telemetry is on for {names}. Start Star Citizen to see data.")
    elif chans:
        t = _step(False, "Telemetry off ✗", "Tap TURN ON TELEMETRY, then restart Star Citizen.")
    else:
        t = _step(False, "Not checked ✗", "Set the Star Citizen folder first.")

    if lan_url:
        p = _step(True, "Ready ✓", str(lan_url))
    else:
        p = _step(False, "No address ✗", "Connect this PC to your Wi-Fi or network.")

    q = qrf or {}
    if q.get("relay_connected") or q.get("mode") == "relay":
        user = q.get("discord_user") or ""
        d = _step(True, "Discord connected ✓", f"Signed in as {user}" if user else "")
    elif q.get("mode") == "webhook" or q.get("webhook_masked"):
        d = _step(True, "Webhook set ✓", "Using a direct Discord webhook.")
    else:
        d = _step(False, "Not connected (optional)", "Tap CONNECT DISCORD to let the QRF button call your org.", optional=True)

    steps = {"folder": f, "telemetry": t, "pairing": p, "discord": d}
    required = [s for s in steps.values() if not s["optional"]]
    ready = sum(1 for s in steps.values() if s["ok"])
    any_red = any(not s["ok"] for s in required)
    out = {"ok": True, "steps": steps, "ready": ready, "total": len(steps), "any_red": any_red,
           "summary": f"{ready} of {len(steps)} ready" + (" ✓" if ready == len(steps) else "")}
    if synced is not None:
        out["keybinds"] = _step(bool(synced), "Synced ✓" if synced else "Not synced yet",
                                "Tap SYNC SC CONTROLS so Dash buttons press your keys.", optional=True)
    return out
