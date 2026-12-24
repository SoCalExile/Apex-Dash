"""Built-in SETUP GUIDE content, shared by the Edge dash (nativedash.py) and the Kindle/tablet page
(web/apex.html via GET /api/setup-guide). Titles are translated through locales/*.json (setup.* keys);
steps are short English instructions. Zero dependencies."""
from __future__ import annotations

GUIDE = [
    {"id": "wingman", "key": "setup.wingman", "title": "WINGMAN AI", "steps": [
        "Install the free Wingman AI app from wingman-ai.com.",
        "In Dash CONFIG > ADD-ONS, tap INSTALL SKILL. It copies the Apex Dash skill into Wingman AI for you.",
        "Restart Wingman AI so it loads the Apex Dash skill.",
        "In CONFIG > ADD-ONS, keep the Wingman bridge ON and AUTO-MUTE BETTY ON so Betty never talks over Wingman.",
        "Then say things like \"What's my SCAR grid?\", \"Ping my location\" or \"Switch to NAV\".",
    ]},
    {"id": "verseguide", "key": "setup.verseguide", "title": "VERSEGUIDE, NAV & PLANETFAB MAPS", "steps": [
        "Open the NAV view. If Star Citizen chat is closed, tap CHAT (F12) first.",
        "Tap PING LOC to read your position. It works alongside VerseGuide Desktop without touching your clipboard.",
        "Paste a SCAR grid code (for example 12T-NF47 / G) straight into NAV to add or target a spot.",
        "PlanetFab maps: export with --projection equirectangular (without --raw-longitude). In CONFIG > ADD-ONS tap OPEN MAPS FOLDER and save the PNGs there.",
    ]},
    {"id": "starcomms", "key": "setup.starcomms", "title": "STAR COMMS", "steps": [
        "Install Star Comms from star-comms.org.",
        "In Dash CONFIG > ADD-ONS, tap LAUNCH STAR COMMS.",
        "Optional: turn on AUTO-LAUNCH WITH DASH in CONFIG > ADD-ONS to start it together with Dash.",
    ]},
    {"id": "qrf", "key": "setup.qrf", "title": "DISCORD QRF / MAYDAY", "steps": [
        "Org Relay (recommended): ask your Discord admin for the Org Relay URL (it starts with https://).",
        "In Dash CONFIG > ADD-ONS > DISCORD QRF / MAYDAY, paste it as the Org Relay URL and tap SAVE.",
        "Tap CONNECT DISCORD. On a tablet, open the link Dash shows in a browser on the Dash PC. Click Authorize on Discord.",
        "When it says CONNECTED AS your name, tap SEND TEST ALERT and check that a green test message shows up.",
        "Testing or solo: you can instead paste a Discord webhook URL under DIRECT WEBHOOK and tap SAVE.",
        "A red QRF button now sits beside AFK. Tap it once, then tap CONFIRM QRF? within 5 seconds to send your location and call for help.",
    ]},
    {"id": "pairing", "key": "setup.pairing", "title": "TABLET / KINDLE PAIRING & OBS", "steps": [
        "Connect the tablet or phone to the same Wi-Fi as this PC, then scan the LAN QR code in CONFIG > PAIRING & OVERLAY.",
        "Kindle Fire tip: Settings > Device Options > Developer Options > Stay Awake keeps the screen on while charging.",
        "OBS: copy the ?obs=1 URL from CONFIG and paste it into an OBS Browser Source for a transparent overlay.",
        "Add &view=flight (or power, systems, nav, fps, mining) to lock one view, or &panel=shields (power, vitals, nav, speed, fuel, alerts, compass, systems) to show one panel.",
    ]},
    {"id": "automation", "key": "setup.automation", "title": "AUTO-VIEW & DEMO MODE", "steps": [
        "AUTO-VIEW (CONFIG > AUTOMATION & DEMO) switches views by flight state: on foot -> FPS, combat -> FLIGHT, quantum -> NAV, landing gear down -> SYSTEMS. It pauses 15 s after you tap a view yourself.",
        "DEMO MODE plays simulated telemetry so you can try layouts and Betty without Star Citizen. Real game telemetry always takes over.",
    ]},
]


def guide() -> dict:
    return {"title_key": "setup.title", "title": "SETUP GUIDE", "cards": [dict(c, steps=list(c["steps"])) for c in GUIDE]}
