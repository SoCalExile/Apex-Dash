# Apex Dash Member Guide (v0.5 Beta)

A friendly, plain-language guide to setting up and using Apex Dash. Short sections, no tech background needed.

**Contents:** [First-time setup](#first-time-setup) · [Tour of the dash](#tour-of-the-dash) · [Updating](#updating-and-keeping-your-settings) · [Troubleshooting](#troubleshooting)

---

## First-time setup

### 1. Download and extract
1. Open the [Releases page](https://github.com/SoCalExile/Apex-Dash/releases) and download **Apex-Dash-Playtest.zip** from the newest release.
2. Right-click the zip and choose **Extract All...**. Pick a folder you can find again, such as your Desktop.
3. Open the extracted **Apex-Dash** folder.

### 2. Run it the first time
1. Double-click **start.bat**. The first time, it sets itself up, which takes about a minute and needs internet.
   - If it says Python is missing, follow the instructions in that window, then run **start.bat** again.
2. If **Windows Defender Firewall** asks about Python, tick **Private networks** and click **Allow**. If you skip this, your tablet can't connect.
3. The black window prints the address to open on your tablet, like `http://<your-PC-address>:8765/`. Leave this window open while you play.

### 3. Make the desktop shortcut (recommended)
1. After **start.bat** has run once, right-click **make-shortcut.ps1** and choose **Run with PowerShell**. If that option isn't there, open PowerShell in the folder and run:
   `powershell -ExecutionPolicy Bypass -File make-shortcut.ps1`
2. You now have an **Apex Dash** shortcut on your desktop. Double-click it to start the dash with no black window. It starts the dash in the background and opens the Edge screen.

### 4. Connect your Kindle, iPad or phone
1. Make sure the tablet or phone is on the **same Wi-Fi / home network** as the PC (not a guest network).
2. Open the browser and type the address from the black window, ending in `:8765/`.
   - **Kindle Fire:** use **Silk**.
   - **iPhone / iPad:** use **Safari**.
   - **Android:** use **Chrome**.
3. Easier way: on the PC, open the dash in a browser, open **CONFIG**, and look under **SETUP > PHONE / TABLET**. Scan the QR code with the tablet or phone camera to open the dash. On an iPhone or iPad, use the **Camera** app, then tap the link that pops up.
4. Make it open like an app from an icon:
   - **iPhone / iPad:** tap the **Share** button (the square with an arrow), then **Add to Home Screen**.
   - **Android:** tap the **⋮** menu in Chrome, then **Add to Home screen** or **Install app**.
   - **Kindle Fire:** use "Add to Home screen" in Silk.

### 5. The Edge screen
- If you have the Xeneon Edge (or another screen set up for it), the **Apex Dash** shortcut opens the dash there automatically.
- The Edge dash has a **CONFIG** tab on the left edge and a **MODES** tab on the right edge.

### 6. Turn on telemetry in the game
- In Star Citizen, go to **Settings > FOIP & Head Tracking > Game Telemetry**, turn it on, apply, and restart Star Citizen. Do this in each game version you play (LIVE, PTU, EPTU).
- The dash reads the game's telemetry passphrase by itself. You never need to type it, and never post it anywhere.

---

## Tour of the dash

### Power presets 1 / 2 / 3
- Next to **SET** you'll see **1**, **2** and **3**. Tap a number to switch your ship's power to that saved preset.
- To save your own: tap **SET** to open **POWER PRESETS**, tap **1**, **2** or **3**, set the weapons, engines and shields levels, then tap **SAVE**. **TEST LIVE** tries the preset on your ship first.
- On a fresh install the defaults are 1 = combat, 2 = navigation (engines), 3 = shields.
- The **POWER** panel also has MAX / INC / DEC / MIN for weapons, engines and shields, plus **MAX POWER** and **RESET PIPS**.

### COMBAT MODE
- One button that switches to the combat flight setup (decoupled, G-Safe off, and a few more). Tap it again to go back to your previous settings.

### Position: PING LOC, POS FIX and AUTO
- **Kindle / tablet NAV:** tap **PING LOC (/showlocation)** to put your position on the map.
- **Edge NAV:** tap **POS FIX** to do the same.
- **AUTO: OFF** is the automatic version. Tap it to cycle **OFF → 30s → 60s**. It is **off by default**. When on, it asks for your position every 30 or 60 seconds, and only while Star Citizen is the active window.
- If the game chat doesn't open, AUTO turns itself off and the NAV status line shows **CHAT DIDN'T OPEN · AUTO POS PAUSED**.
- **CHAT** opens or closes the in-game chat.

### EMOTES
- Tap **EMOTES** and pick one. It is pasted into the game chat for you. There are 38 emotes in three groups: Social, Combat Signals, and Stance & Fun.
- Star Citizen must be the active window.

### CZ MAPS
- Tap **CZ MAPS** in the top bar to see maps of the five Pyro contested zones: Checkmate, Orbituary, Ruin Station, Supervisor and Executive Hangar.
- Pick a zone, and where more than one map exists, flip between the map versions. Pinch or use the zoom buttons to zoom.

### NAV map: flat or 3D globe
- On the tablet NAV, tap **PLANET**. The button shows **PLANET · FLAT** or **PLANET · 3D**.
- In 3D: drag to spin the globe, pinch to zoom, and double-tap (or tap **CENTER**) to re-center.
- The other map buttons are **5KM**, **25KM**, **100KM**, **N-UP** and **CLR TRK**.

### Edge themes
- On the Edge, open the side **CONFIG** tab, or **CONFIG > DISPLAY > THEME**.
- Choose **NEON**, **TACTICAL**, **CLASSIC**, or **AUTO (SHIP MAKER)**. AUTO picks a look based on your ship's maker where one is available.
- Your choice is remembered.

### Edge radar range
- The mini radar has a small range button showing **5 KM**, **25 KM** or **100 KM**. Tap it to cycle through the three. 25 KM is the default.

### Edge gauges
- **TOP SPD** shows your current speed as a percentage of your ship's top boosted speed.
- **H2** and **QT** change color when fuel is getting low.

### Mining
- Switch to mining mode in the game and the dash follows. You'll see the ore scan results, the scan signature, and advice for cracking the rock.
- On the Edge, **MINING TOOLS** opens the extra mining tools. On the tablet, the mining screen has **MINING LASER** and **MINING POWER**.

### QRF / MAYDAY
- If your org has set up Discord QRF, a red striped **HOLD FOR QRF / MAYDAY** button appears on the dash.
- **Press and hold it for about 1.5 seconds** to send a help call with your location to the org. Holding it stops accidental presses.
- The MAYDAY follows the org QRF protocol: it pings @QRF and says where you are, the threat, and whether you are in a ship, on foot or downed. The Dash fills this in for you.
- After a MAYDAY is sent, a small **MAYDAY SENT** panel shows threat buttons (SHIPS, MANTIS SNARE, BUNKER, ON FOOT HOSTILES, RECOVERY) and a big **ALL CLEAR** button. Tap a threat button to update the alert; tap it again to go back to AUTO. Tap **ALL CLEAR** when it is safe, so responders can stand down. ALL CLEAR does not ping anyone.
- If the panel is in your way during a fight, tap **MINIMIZE**. It disappears completely, and the MAYDAY button reads **MAYDAY SENT · TAP TO OPEN**. Tap that button to bring the panel back. Or **press and hold it for about 1.5 seconds** to post ALL CLEAR directly. A plain tap never sends anything.
- Setup is in **CONFIG > ADD-ONS > DISCORD QRF / MAYDAY**. Your org will tell you what to enter there.
- The MAYDAY embed has a **📌 PIN ON MY DASH** link with the caller's position. Without an Org Relay it opens `http://127.0.0.1:8765/pin?...` and drops a flashing red QRF pin on the NAV of the Dash on that same PC (Edge and Kindle/tablet NAV, flat map and 3D globe). It only works in a browser on the PC running Dash, it only drops a pin, and the pin disappears after 30 minutes. Once the Org Relay is deployed, the link points to the relay instead: you sign in with Discord in the browser, the pin is queued for you, and your Dash picks it up within a few seconds, from a phone too. The ping and the message text above the embed stay the same.

---

## Updating and keeping your settings

1. Close the dash (close the black window, or quit the Edge dash).
2. Download the new **Apex-Dash-Playtest.zip** from the [Releases page](https://github.com/SoCalExile/Apex-Dash/releases).
3. Extract it, then copy the new **Apex-Dash** folder's contents **into** your existing dash folder.
4. When Windows asks, choose **Replace the files in the destination**.
5. Start the dash as usual. **Your settings are kept**, because your personal settings files are not included in the zip and are not overwritten.

Don't delete your old folder first, or you'll lose your settings.

**Easier way:** when the Dash starts, a small **Apex Dash** window opens on your main screen. It shows your version, and **Update available: vX** when there is a newer one. Click **UPDATE DASH**. It downloads the update, keeps your settings and restarts the Dash for you. If something looks wrong afterwards, click **ROLL BACK LAST UPDATE** to put the previous version back. **QUIT DASH** (or closing that small window, the dash window, or the start.bat window) stops the whole Dash, including its background parts.


---

## Troubleshooting

**Chat paste not opening (PING LOC, POS FIX, AUTO or emotes do nothing)**
- Click into the Star Citizen window first. These only work while the game is the active window.
- Make sure the keypress fallback is set up: on the Edge, **CONFIG > SETUP > SYNC SC CONTROLS** reads your game keybinds.
- If AUTO paused with **CHAT DIDN'T OPEN · AUTO POS PAUSED**, tap **AUTO: OFF** to turn it back on when you're ready, or just use PING LOC / POS FIX.

**Power presets falling short**
- If a preset doesn't reach the levels you saved, tell us which preset and which ship. The v0.5 timing fix still needs checking in game.
- You can finish the adjustment by hand with the INC / DEC buttons.

**Can't connect from the tablet**
- Check the dash is running on the PC.
- Check the tablet is on the same network as the PC, not a guest Wi-Fi.
- Check you typed the address exactly, including `:8765/`.
- Try the QR code under **CONFIG > SETUP > PHONE / TABLET**.

**Telemetry: "waiting for the game telemetry passphrase (Star Citizen still starting)"**
- Where to see it: in the black **start.bat** window, or in `bridge.log` if you started the dash with the **Apex Dash** shortcut. On the dash itself, the status badge only shows a short label like **NO GAME**.
- This is normal for the first minute while Star Citizen loads. The dash keeps retrying by itself.
- If it never clears:
  1. Make sure Star Citizen is past the launcher and at least at the main menu.
  2. In Star Citizen, open **Settings > FOIP & Head Tracking > Game Telemetry**, turn it on and apply.
  3. **Restart Star Citizen.** The game only saves the passphrase once Game Telemetry is on.
  4. PTU and EPTU each need Game Telemetry turned on separately.

**Telemetry: "Can't find Star Citizen's telemetry passphrase"**
- The dash looks for Star Citizen by itself, including installs on other drives and the folder set in the RSI Launcher.
- If it still can't find it: on the PC, open **CONFIG > SETUP > STAR CITIZEN FOLDER**, type your Star Citizen folder, tap **SAVE**, and restart the dash.

**Started the dash twice / port 8765 busy**
- Starting the dash twice never starts a second copy. It just brings the dash that is already running to the front.
- If another app is using port 8765, the dash uses the next free port by itself. **CONFIG > SETUP > PHONE / TABLET** then shows a note: scan the QR code again on tablets or phones that were paired before.

**Telemetry: "passphrase rejected"**
- Turn Game Telemetry off and on again (**Settings > FOIP & Head Tracking > Game Telemetry**), apply, and restart Star Citizen.

**Windows firewall prompt**
- If Windows asks whether to allow Python, tick **Private networks** and click **Allow**.
- If you clicked Cancel before: open **Windows Security > Firewall & network protection > Allow an app through firewall**, find **Python**, and tick **Private**.

**Still stuck?** Open an issue on the [GitHub Issues page](https://github.com/SoCalExile/Apex-Dash/issues). Never post your telemetry passphrase or any password.
