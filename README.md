# Apex Dynamics Flight Dash

## Install (5 minutes)

### Easiest: the installer (Setup.exe)

1. **Download.** Open the [latest release](https://github.com/SoCalExile/Apex-Dash/releases/latest) and download **Apex-Dash-Setup.exe** (under **Assets**).
2. **Windows warning.** The installer is not code-signed, so Windows may show a blue **"Windows protected your PC"** box. Click **More info**, then **Run anyway**.
3. **Install.** Click **Next** a few times, then **Install**. No administrator password is needed, and Python is included, so there is nothing else to install.
   - If you used the Dash before from a zip folder, Setup asks **"Bring your settings from an older Apex Dash?"** and fills in the old folder when it finds it. Choose **Yes** to copy your settings.
4. **Finish.** Leave **Launch Apex Dash** ticked and click **Finish**. The first-run setup opens on the Dash.
5. **Open it later** from the **Apex Dash** shortcut on your desktop or in the Start menu.

Then continue with **Firewall** (step 4) and **Turn on Game Telemetry** (step 6) below.

**Updating:** open **CONFIG** and tap **CHECK FOR UPDATE**, then **UPDATE**. The Dash downloads the new Setup.exe, closes, updates itself and opens again. Your settings are kept. You can also just download the new Setup.exe and run it.

**Uninstall:** Windows **Settings > Apps > Installed apps > Apex Dash > Uninstall**. It asks whether to keep your settings.

The zip method below still works.

### Or: the zip


New here? Follow these steps. The same steps are in **START HERE.txt**, inside the zip.

**Before you start:** you need Windows 10 or 11 and Python 3.10 or newer. If Python is missing, `start.bat` tells you how to install it.

1. **Download.** Open the [latest release](https://github.com/SoCalExile/Apex-Dash/releases/latest) and download **Apex-Dash-Playtest.zip** (under **Assets**).
2. **Unzip.** Right-click the zip and choose **Extract All...**. Pick a folder you can find again, such as your Desktop or Documents. Don't put it inside `Program Files`, and don't run the dash from inside the zip.
3. **Start it.** Open the extracted **Apex-Dash** folder and double-click **start.bat**.
   - The first time, it sets itself up. That takes about a minute and needs internet.
   - To try the dash without the game, double-click **start-demo.bat** instead.
4. **Firewall.** If **Windows Defender Firewall** asks about Python, tick **Private networks** and click **Allow**. If you skip this, your tablet or phone can't connect.
5. **Leave it running.** The black window shows the address to open on your tablet, like `http://192.168.1.160:8765/`. Leave this window open while you play.
6. **Turn on Game Telemetry in Star Citizen.** Go to **Settings > FOIP & Head Tracking > Game Telemetry**, turn it on, apply, and restart Star Citizen. Do this in each game version you play (LIVE, PTU, EPTU). The dash reads the game's telemetry passphrase by itself, so you never need to type it anywhere. Don't share it with anyone.
   - If the black `start.bat` window (or `bridge.log`) shows **"waiting for the game telemetry passphrase (Star Citizen still starting)"**, that is normal for the first minute while Star Citizen loads. If it never clears, see **Telemetry problems** below.

### Telemetry problems

- **"waiting for the game telemetry passphrase (Star Citizen still starting)"** (in the black `start.bat` window or `bridge.log`; the dash's status badge just shows NO GAME): normal for the first minute while Star Citizen loads. The dash keeps retrying by itself. If it never clears:
  1. Make sure Star Citizen is past the launcher and at least at the main menu.
  2. In Star Citizen, open **Settings > FOIP & Head Tracking > Game Telemetry**, turn it on and apply.
  3. **Restart Star Citizen.** The game only saves the passphrase once Game Telemetry is on.
  4. PTU and EPTU each need Game Telemetry turned on separately.
- **"passphrase rejected"**: turn Game Telemetry off and on again, apply, and restart Star Citizen.
- The dash reads the passphrase automatically. You never need to type it, and never post it anywhere (not even in a bug report).
- **"Can't find Star Citizen's telemetry passphrase"**: the dash looks for Star Citizen by itself, including installs on other drives. If it still can't find it, open **CONFIG > SETUP > STAR CITIZEN FOLDER**, type the folder into **STAR CITIZEN FOLDER** and tap **SAVE**, then restart the dash.

### Port and starting twice

- If another app is using port 8765, the dash moves to the next free port (8766, 8767, ...) by itself. The black window shows the address to use. **CONFIG > SETUP > PHONE / TABLET** shows a note when this happens: scan the QR code again on tablets or phones that were paired before.
- Starting the dash twice (shortcut or `start.bat`) never starts a second copy. It just brings the dash that is already running to the front.

### Connect a screen

Your tablet or phone must be on the **same Wi-Fi** as the PC (not a guest network).

**iPhone / iPad**
1. Open **Safari**.
2. Type the address from the black window, ending in `:8765/`.
3. Or scan the QR code: on the PC, open the dash in a browser, open **CONFIG**, and find the QR code under **SETUP > PHONE / TABLET**. Point the iPhone or iPad **Camera** at it and tap the link that pops up.
4. Tap the **Share** button (the square with an arrow), then **Add to Home Screen**, so the dash opens from an icon.

**Android**
1. Open **Chrome**.
2. Type the address, or scan the QR code under **CONFIG > SETUP > PHONE / TABLET** with the camera.
3. Tap the **⋮** menu, then **Add to Home screen** or **Install app**.

**Kindle Fire**
1. Open **Silk**.
2. Type the address, or scan the QR code under **CONFIG > SETUP > PHONE / TABLET**.
3. Tip: "Add to Home screen" makes the dash open like an app.

**Corsair Xeneon Edge / second monitor**
1. Run **start.bat** once, then close its window.
2. Right-click **make-shortcut.ps1** and choose **Run with PowerShell**. This puts an **Apex Dash** shortcut on your desktop.
3. Double-click the **Apex Dash** shortcut. It starts the dash with no black window and opens the dash window for the Edge.
4. No Edge? Open `http://localhost:8765/` in a browser on the PC and drag it to your second monitor.

### Updating

Start the dash with the **Apex Dash** desktop shortcut (see above). A small **Apex Dash** window opens on your main screen and shows your version. When a newer version is out, it says **Update available**. Click **UPDATE DASH**. It downloads the update, keeps your settings and restarts the dash. If something looks wrong afterwards, click **ROLL BACK LAST UPDATE**. (**QUIT DASH**, or closing that small window, the dash window, or the start.bat window, stops the whole dash, including its background parts.)

### Discord QRF (optional)

The Apex Org Relay is already set up. To use MAYDAY alerts, open **CONFIG > ADD-ONS > DISCORD QRF / MAYDAY** and tap **CONNECT DISCORD**. There is nothing to paste.

For everything else, including a tour of every panel and troubleshooting, read the [Member Guide (GUIDE.md)](GUIDE.md).

---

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
| `keybinds.json` | Keypress fallback: which key each button presses. Created by **CONFIG > SETUP > SYNC SC CONTROLS** or `actionmaps.py ... --write`. The fallback stays off unless you set `"enabled": true` or run `start.bat --keybinds`. |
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
