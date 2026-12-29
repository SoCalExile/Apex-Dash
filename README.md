# Apex Dynamics Flight Dash

> **New here? Read the [Member Guide (GUIDE.md)](GUIDE.md)** for first-time setup, a tour of every panel, updating, and troubleshooting.

A Star Citizen flight dashboard for a tablet, a second screen, or a Corsair Xeneon Edge touchscreen (2560x720).

A small bridge program on your gaming PC (`bridge.py`) reads Star Citizen's local Game Telemetry feed (gRPC on `127.0.0.1:2942`) and serves a touch dashboard over your home network. A tablet, phone or second screen opens it in a web browser. A native window is also available for the Xeneon Edge.

```
Star Citizen --gRPC 127.0.0.1:2942--> bridge.py --HTTP/WebSocket :8765--> tablet / Edge browser
                                                        \--> nativedash.py (native Edge window)
```

> The program folder is still called `sc-dash` in some places, so existing installs keep working.

## Features

- **Flight and ship status:** speed, hydrogen and quantum fuel, shields and hull, per-system power, warning lights and MASTER CAUTION.
- **Contexts:** ON FOOT (vitals and personal card), SHIP (flight layout) and MINE (ore advisor, scan signature and flight). The MINE screen follows the game's mining-mode key.
- **Controls and modes:** gear, doors, coupled/decoupled, quantum dampener, quantum, lights, operator modes (SCM, NAV, mining, salvage, scan, quantum) and power controls. Buttons send the game's own telemetry actions on builds that offer them (5.0 and later).
- **Keypress fallback (off by default):** on builds without remote actions, the bridge can press the matching keyboard keys, but only while Star Citizen is the focused window.
- **Control sync:** reads your Star Citizen `actionmaps.xml` (and optionally a JoyToKey profile) so the keypress fallback uses your own binds.
- **Native Xeneon Edge MFD (`nativedash.py`):** a never-activating 2560x720 touch window drawn with PySide6, so Star Citizen keeps keyboard focus. It has power columns, a holographic ship MFD, an annunciator and button bank, and power presets.
- **Betty cockpit voice alerts:** warning callouts played on the PC, with a choice of Piper voices, volume, mute and cooldowns.
- **Speed wall warning:** learns each ship's top boosted speed and warns near the limit.
- **Incoming missile detector:** reads the "INBOUND MISSILE" HUD alert to show the seeker type (IR / EM / CS).
- **Emotes:** sends allowlisted Star Citizen chat emote commands from the dashboard (game must be focused).
- **Ore scan reader and crack advisor (optional, read-only):** reads the mining RESULTS panel from the screen with local OCR and shows composition, SCU, estimated value and a crack verdict for your laser setup.
- **Scan signature identifier:** reads ping signatures from the HUD automatically (or you type them in) and decodes rock type and count from `signatures.json`.
- **Layouts** for tablet landscape, tablet portrait and 32:9 strips, scaled to fit without scrolling.
- **Demo mode:** preview the dashboard with fake data and no game running.

## Requirements

- Windows 10/11 with Star Citizen. Game Telemetry is available on the 5.0 builds. Older builds may stream telemetry but do not accept remote actions.
- Python 3.10 or newer ([python.org](https://www.python.org/downloads/), or `winget install -e --id Python.Python.3.12`).
- Python packages in `requirements.txt` (aiohttp, grpcio, protobuf). `start.bat` installs them automatically.
- Optional: `requirements-ore.txt` (screen capture and OCR for the ore and signature readers). Windows' built-in OCR is used by default. Tesseract is an optional fallback.
- Optional: `requirements-native.txt` (PySide6) for the native Xeneon Edge window.

## Quick start

1. Download or clone this repository into a folder of your choice.
2. Double-click **`start-demo.bat`** to preview the dashboard with fake data.
   - On the first run, `start.bat` creates a private `.venv` folder and installs the packages, which takes about a minute.
   - If Python is missing, the window explains how to install it.
3. If **Windows Defender Firewall** asks about Python, tick **Private networks** and click **Allow**. Otherwise other devices can't connect.
4. The window prints the address to open on your tablet, for example `http://<PC-LAN-IP>:8765/`. Open it in the tablet's browser. Use the full-screen button, or "Add to Home screen", so it opens like an app.
5. For the real game, close the demo window and double-click **`start.bat`**. Leave it running while you play.

### Desktop shortcut and Edge window (optional)

1. Run `start.bat` once so `.venv` exists.
2. Optionally install the native window support:
   `.venv\Scripts\python.exe -m pip install -r requirements-native.txt`
3. Run `powershell -ExecutionPolicy Bypass -File make-shortcut.ps1` to create an **Apex Dash** desktop shortcut. It starts `launcher.pyw` without a terminal window, which starts the bridge and opens the dash on the Xeneon Edge.

### Ore scan and signature readers (optional)

```
.venv\Scripts\python.exe -m pip install -r requirements-ore.txt
start.bat --ore-ocr
```

These readers only capture pixels from your own screen. They never press keys or modify the game.

## Turning on telemetry in the game

On 5.0, Game Telemetry must be enabled in the game settings (**Settings > FOIP & Head Tracking > Game Telemetry**). The 5.0 feed uses a passphrase shown there, and the bridge reads it automatically from the game's `attributes.xml`. You can also pass it with `--passphrase` or the `SC_TELEMETRY_PASSPHRASE` environment variable. `launcher.pyw` also makes sure `server.game.telemetry.enabled = 1` is present in the game's `user.cfg`.

If the dashboard shows *"game telemetry not found on 127.0.0.1:2942"*, the bridge keeps retrying every 3 seconds and connects as soon as the feed is available.

## Configuration

Settings files are created on your PC as you use the dash. They are **not** included in the repository, so your personal settings never get committed. Each one falls back to built-in defaults when it is missing:

| File | Purpose |
|---|---|
| `keybinds.json` | Keypress fallback: which key each button presses. Created by **CONFIG > SYNC SC CONTROLS** or `actionmaps.py ... --write`. The fallback stays off unless you set `"enabled": true` or run `start.bat --keybinds`. |
| `ore_config.json` | Ore scan and signature reader settings, and your mining loadout for the crack advisor. |
| `betty.json` | Betty voice, volume, mute and disabled alerts. |
| `speedwall.json` | Learned top speeds per ship and the warning threshold. |
| `power_presets.json` | Per-ship power presets for the native Edge window. |
| `launcher.json` | Launcher options: port, game folder, Edge window position and size, `dash_window` (`auto` / `native` / `edge`) and `ore_ocr`. |
| `mapping.json` | Optional widget-to-field overrides. Copy `mapping.example.json` to create it. |

Editable data files that **are** included:

- `mining_gear.json`: mining laser, module and gadget stats for the crack advisor.
- `ore_prices.json`: refined ore prices used to estimate value.
- `signatures.json`: scan signature table.
- `sc_defaults_4.10.2.json`: approximate Star Citizen keyboard defaults, used for control sync.
- `schema/sc_telemetry_5.0.proto`: the 5.0 telemetry schema.

> **Keypress fallback warning:** keys go to whatever window is focused. By default (`"require_game_focus": true`) they are only sent while Star Citizen is the active window. Anyone on your home network who opens the dashboard can use these buttons, so run the dash only on networks you trust.

### Command-line options

```
start.bat --demo                   fake data
start.bat --port 8766              different web port
start.bat --proto my.proto         use a specific schema file
start.bat --extract-proto          save the schema from the running game into schema/
start.bat --keybinds               turn on the keypress fallback
start.bat --keybinds-dry-run       log keypresses instead of sending them
start.bat --keybinds --actionmaps  keypresses on, synced from your actionmaps.xml
start.bat --joytokey FILE.cfg      also read a JoyToKey profile during sync
start.bat --ore-ocr                ore scan and signature readers (needs requirements-ore.txt)
start.bat --https                  also serve HTTPS (self-signed) for a real screen Wake Lock
start.bat -v                       verbose log
```

To see the full list, run `.venv\Scripts\python.exe bridge.py --help`.

## Troubleshooting

- **The tablet can't open the page:** make sure the PC and tablet are on the same network (not a guest network), that the network is set to *Private* in Windows, and that Python is allowed through the firewall.
- **"Bridge offline" on the tablet:** the bridge window was closed. Start it again.
- **Buttons show N/A or KEY:** the game build offers no matching remote action. Turn on the keypress fallback and sync your controls if you want the buttons to work.
- **Fresh install:** delete the `.venv` folder and run `start.bat` again.

## Feedback & Bug Reports

Found a bug or have an idea? Open an issue in the **Issues** tab of this repository on GitHub:

- **Bug report**: describe what happened, the steps to reproduce it, which dash mode or screen it was on, your display setup, and your Star Citizen patch version. You can attach a snippet from `nativedash.log`, `bridge.log`, or the `start.bat` window.
- **Feature request**: tell us which mode or screen it's for, what you'd like to see, and how you'd use it.
- You can also open a blank issue for general feedback.

> **Never post your Star Citizen telemetry passphrase** (or any password) in an issue. Remove it from any log snippet before you paste it.

## Credits and license

`vendor/make_proto.py` is a reader from [sc_make_proto](https://github.com/Purzifal/sc_make_proto) (GPL-3.0, see `vendor/LICENSE-make_proto.txt`). It only reads the running game's files to find the telemetry schema.

Star Citizen is a trademark of Cloud Imperium Rights LLC and Cloud Imperium Rights Ltd. This is an unofficial fan project.

## Developer workflow

Work in progress goes on the `dev` branch; `main` only changes when a release is published.
See [CONTRIBUTING.md](CONTRIBUTING.md) for the steps and the one-command release script.
