"""SC-DASH ore-scan reader (optional, read-only).

Star Citizen's telemetry has no mining-scan data, so this reads the mining HUD's RESULTS panel
(or, when that is empty, the target INFO panel: NAME / COMPOSITION) from the screen (screen capture +
local OCR), finding the panels by their labels so head tracking can move them, parses it, and sends it
to the tablet as an "Ore Scan" card with SCU per ore, an estimated value and a crack advisor.

It only *reads pixels* of your own screen (and, via inputwatch.py, whether your ping bind is pressed).
It never sends input to the game.

    python oreocr.py --image dev/samples/mining-scan-2560x1440.jpg     # test on a screenshot
    python oreocr.py --image shot.png --save-debug dbg                  # also save the cropped/cleaned images
    python oreocr.py --refresh-prices                                   # update ore_prices.json from UEX
    python oreocr.py --sig-image dev/samples/ping-sig-7140.jpg         # read scan-ping signatures from a screenshot
    start.bat --ore-ocr                                                 # live, from the bridge

OCR engines (first that works): Windows.Media.Ocr (built into Windows 10/11, via the `winrt-*`
or `winsdk` pip packages) or Tesseract (pytesseract + tesseract.exe).
"""
from __future__ import annotations

import argparse
import asyncio
import difflib
import json
import logging
import math
import os
import re
import shutil
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
log = logging.getLogger("oreocr")

DEFAULT_CONFIG = {
    "_comment": "Ore-scan reader settings. region = the mining RESULTS panel, measured on a 2560x1440 screen; "
                "it is scaled to your resolution (16:9 HUD). Use --save-debug to check the crop.",
    "monitor": "game",                 # which screen to capture: "game" = the one the Star Citizen window is on
                                       # (primary if the game isn't running), "primary", or an mss monitor number.
                                       # mss numbers monitors in its own order, so 1 is not always the primary.
    "anchor": "auto",                  # auto = find the RESULTS / target INFO panels on screen (they move with head
                                       # tracking); fixed = only read region_ref / region_px (the old way)
    "anchor_search_s": 2.5,            # look for the panels at most this often while none is found ...
    "anchor_refresh_s": 6.0,           # ... and re-check where they are this often while one is shown
    "search_area": [0.40, 0.12, 1.0, 0.97],   # part of the screen searched (fractions x0, y0, x1, y1)
    "info_panel": False,               # also read the target INFO panel (NAME, COMPOSITION, MASS...) when RESULTS is empty
    "region_ref": {"x": 1686, "y": 594, "w": 212, "h": 292, "ref_w": 2560, "ref_h": 1440},   # RESULTS: first guess
    "region_px": None,                 # or exact pixels {"x":..,"y":..,"w":..,"h":..} (skips scaling)
    "engine": "auto",                  # auto | windows | tesseract
    "tesseract_cmd": r"C:\Program Files\Tesseract-OCR\tesseract.exe",
    "ocr_hz": 2.0,                     # max OCR rate while the panel shows text
    "idle_check_hz": 1.0,              # cheap "is there text?" check rate when no scan is shown
    "ore_trigger": "ping",             # ping = read the RESULTS panel only after v_invoke_ping (Tab / HOTAS ping);
                                       # always = old continuous poll (can flip to HUD NOT READABLE)
    "ore_burst_s": 2.5,                # after a ping, capture the panel for this many seconds
    "ore_burst_hz": 4.0,               # ... this often, then keep the best parse until the next ping or seat exit
    "ore_burst_min_frames": 2,         # keep the burst open until this many OCR attempts finish (or the cap)
    "ore_burst_max_s": 6.0,            # hard cap so a slow first Windows OCR frame is not dropped as "no parse"
    "ore_log": "ore.log",              # one block per ping burst ("" = no file)
    "color_ocr": "auto",               # auto = Windows OCR also reads a colour / soft-grey upscale (it sees
                                       # nothing on a hard blue-channel threshold of the cyan HUD); true/false to force
    "results_pad_top": 60,             # extra pixels (at ref_h 1440) above region_ref so the RESULTS header is in frame
    "results_pad_x": 16,               # a little horizontal margin (helps Windows OCR; 9:08 expanded crop read better)
    "flicker_min_bands": 6,            # ping-burst frames with fewer text rows (or very little ink) are mid-flicker
    "flicker_min_frac": 0.05,
    "thresholds": [170, 145, 195],     # blue-channel thresholds tried in order (purple/white text on dark)
    "upscale": 4,
    "signature": {
        "_comment": "Automatic scan-signature reader (needs --ore-ocr). It finds the signature boxes (pin icon + "
                    "number) anywhere on the screen, so it follows the HUD with head tracking on. Pixel sizes are "
                    "for a 1440-high screen and scale with yours.",
        "enabled": True,
        "search_region": None,             # optional: only look for the pin + number inside this part of the screen,
                                           # {"x":..,"y":..,"w":..,"h":..,"ref_w":2560,"ref_h":1440} (like region_ref).
                                           # None = the whole screen (follows the HUD with head tracking). See sigcalib.py
        "trigger": {
            "_comment": "keybind = read only right after you ping (your actionmaps.xml ping bind, keyboard/mouse/joystick, "
                        "watched read-only). poll = read all the time at signature.hz.",
            "mode": "keybind",             # keybind | poll
            "actions": ["v_invoke_ping"],  # Star Citizen actions that count as a ping
            "binds": [],                   # override, e.g. ["kb1_tab", "js2_button21"] (actionmaps format)
            "actionmaps": "",              # actionmaps.xml path; "" = look in the Star Citizen install
            "joystick_ids": {},            # override SC stick -> Windows joystick ID, e.g. {"js2": 1}
            "read_on_press": True,         # start reading as soon as the bind goes down (not only on release)
            "press_max_s": 8.0,            # ... for at most this long while it is held
            "fast_hz": 8.0,                # right after the release: read this often (back to back, ~as fast as OCR goes) ...
            "fast_s": 2.0,                 # ... for this long,
            "burst_s": 6.0,                # then keep reading until this long after the release ...
            "burst_hz": 3.5,               # ... this often
            "after_release_s": [],         # optional extra reads at these delays after the release
            "fallback_poll_s": 2.0,        # if no bind can be watched: read every N s (0 = only the tablet's SCAN button)
            "require_game_focus": True,    # ignore the bind while Star Citizen isn't the active window
            "input_hz": 50,                # how often the bind is checked
        },
        "hz": 3.0,                         # polls per second in trigger.mode "poll"
        "hold_s": 20,                      # keep showing the last reading this long after it was last read
        "live_grace_s": 1.5,               # misses shorter than this don't even switch it to "held"
        "two_frame_s": 1.5,                # 2 different frames each with >= 2 matching votes within this = a reading
        "timing_log": "sig.log",           # one timing line per ping, appended here ("" = console only)
        "search_margin_px": [700, 400],    # after a hit, look this far around the last box first
        "mask_threshold": 170,             # HUD ink brightness (lower = more, fainter candidates)
        "pin_px": [13, 32],                # pin icon height range (HUD scale changes with head distance)
        "max_candidates": 6,               # pin-like boxes OCR'd per frame
        "min_votes": 3,                    # of the 6 OCR variants, how many must agree on a table value
    },
    "loadout": {
        "_comment": "Your mining setup for the crack advisor. Names must exist in mining_gear.json.",
        "lasers": [{"head": "Helix I", "modules": ["Rieger-C3", "Deluge"]}],
        "gadgets_available": ["Sabir", "OptiMax", "BoreMax", "Okunis", "Stalwart", "WaveShift"]
    },
}

DIFFICULTIES = ["EASY", "MEDIUM", "HARD", "VERY HARD", "EXTREME", "IMPOSSIBLE"]
KNOWN_ORES = ["AGRICIUM", "ALUMINUM", "ALUMINIUM", "APHORITE", "ASLARITE", "BERYL", "BEXALITE", "BORASE",
              "COPPER", "CORUNDUM", "DIAMOND", "DOLIVINE", "FEYNMALINE", "GOLD", "HADANITE", "HEPHAESTANITE",
              "ICE", "INERT MATERIALS", "IRON", "JACLIUM", "JANALITE", "LARANITE", "LINDINIUM", "OUGHTOMITE",
              "OURATITE", "QUANTAINIUM", "QUANTANIUM", "QUARTZ", "RICCITE", "SALDYNIUM", "SAVRILIUM", "SILICON",
              "STILERON", "TARANITE", "TIN", "TITANIUM", "TORITE", "TUNGSTEN"]


def game_window_rect(exe: str = "StarCitizen.exe"):
    """Screen rectangle (l, t, r, b) of the Star Citizen window, or None. Read-only: lists windows, sends nothing."""
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes
    u32 = ctypes.WinDLL("user32", use_last_error=True)
    hwnd_t = wintypes.HWND
    u32.IsWindowVisible.argtypes = (hwnd_t,)
    u32.IsWindowVisible.restype = wintypes.BOOL
    u32.GetWindowThreadProcessId.argtypes = (hwnd_t, ctypes.POINTER(wintypes.DWORD))
    u32.GetWindowThreadProcessId.restype = wintypes.DWORD
    u32.GetWindowRect.argtypes = (hwnd_t, ctypes.POINTER(wintypes.RECT))
    u32.GetWindowRect.restype = wintypes.BOOL
    enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, hwnd_t, wintypes.LPARAM)
    u32.EnumWindows.argtypes = (enum_proc, wintypes.LPARAM)
    u32.EnumWindows.restype = wintypes.BOOL
    found = []

    @enum_proc
    def cb(h, _):
        if not u32.IsWindowVisible(h):
            return True
        pid = wintypes.DWORD()
        u32.GetWindowThreadProcessId(h, ctypes.byref(pid))
        try:
            import psutil  # optional
            name = psutil.Process(pid.value).name()
        except Exception:
            name = _exe_name(pid.value)
        if name.lower() == exe.lower():
            r = wintypes.RECT()
            u32.GetWindowRect(h, ctypes.byref(r))
            if r.right - r.left > 200 and r.bottom - r.top > 200:
                found.append((r.left, r.top, r.right, r.bottom))
        return True
    try:
        u32.EnumWindows(cb, 0)
    except Exception:
        return None
    return max(found, key=lambda r: (r[2] - r[0]) * (r[3] - r[1])) if found else None


def _exe_name(pid: int) -> str:
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.QueryFullProcessImageNameW.argtypes = (wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                               ctypes.POINTER(wintypes.DWORD))
    k32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    k32.CloseHandle.argtypes = (wintypes.HANDLE,)
    k32.CloseHandle.restype = wintypes.BOOL
    h = k32.OpenProcess(0x1000, False, pid)          # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(1024)
        n = wintypes.DWORD(1024)
        if k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n)):
            return Path(buf.value).name
        return ""
    finally:
        k32.CloseHandle(h)


def pick_monitor(monitors: list, want, game_rect=None, strict: bool = False) -> tuple[dict, str]:
    """Which mss monitor to capture. mss numbers monitors in its own order (often left to right), so
    "monitor": 1 is NOT always the primary one: with a screen to the left of the main display it is that
    left screen. want:
      "game"    (default) the monitor the Star Citizen window is on; the primary one if the game isn't running
      "primary" the primary monitor
      N         mss monitor number N (the old behaviour)
    -> (monitor dict, why)"""
    mons = monitors[1:] or monitors
    prim = next((m for m in mons if m.get("is_primary")), mons[0])
    w = str(want).strip().lower() if want is not None else "game"
    if w.isdigit():
        i = min(int(w), len(monitors) - 1)
        m = monitors[i]
        # legacy default "monitor": 1 was documented as "1 = primary"; if that number is another screen,
        # follow the game instead (unless ore_config says "monitor_strict": true)
        if i and not m.get("is_primary") and not strict and w == "1":
            g, why = pick_monitor(monitors, "game", game_rect)
            if g is not m:
                return g, why + "; ore_config monitor=1 is not the primary screen"
        return m, f"monitor {i} (ore_config monitor={want})"
    if w != "primary" and game_rect:
        cx, cy = (game_rect[0] + game_rect[2]) / 2, (game_rect[1] + game_rect[3]) / 2
        for i, m in enumerate(monitors):
            if i and m["left"] <= cx < m["left"] + m["width"] and m["top"] <= cy < m["top"] + m["height"]:
                return m, f"monitor {i} (the Star Citizen window is on it)"
    i = monitors.index(prim)
    return prim, f"monitor {i} (primary)"


# --------------------------------------------------------------------------- config / data
def load_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return default
    except ValueError as e:
        raise SystemExit(f"{path.name} is not valid JSON: {e}")


def load_config(path: Path | None = None) -> dict:
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))
    p = path or HERE / "ore_config.json"
    user = load_json(p, {})
    sig = user.get("signature")
    if isinstance(sig, dict) and "region_ref" in sig and "hold_s" not in sig:
        # ore_config.json from before the automatic reader: its fixed region and "enabled": false don't apply
        user = {**user, "signature": {k: v for k, v in sig.items() if k not in ("enabled", "region_ref", "threshold", "hz", "_comment")}}
    if "anchor" not in user and ("region_ref" in user or "region_px" in user):
        # ore_config.json from before the panel finder: its fixed region is now only the first guess
        cfg["_migrated"] = "fixed RESULTS region -> anchor auto (set \"anchor\": \"fixed\" to keep the old way)"
    for k, v in user.items():
        if isinstance(v, dict) and isinstance(cfg.get(k), dict):
            for k2, v2 in v.items():      # one more level (signature.trigger) so a partial section keeps the defaults
                if isinstance(v2, dict) and isinstance(cfg[k].get(k2), dict):
                    cfg[k][k2].update(v2)
                else:
                    cfg[k][k2] = v2
        else:
            cfg[k] = v
    return cfg


def region_for(cfg: dict, screen_w: int, screen_h: int) -> tuple[int, int, int, int]:
    """(x, y, w, h) in screen pixels. The HUD scales with screen height and is centred,
    so x is scaled around the screen centre (works for 16:9, 16:10 and ultrawide)."""
    if cfg.get("region_px"):
        r = cfg["region_px"]
        return int(r["x"]), int(r["y"]), int(r["w"]), int(r["h"])
    r = cfg["region_ref"]
    s = screen_h / r["ref_h"]
    cx_ref = r["ref_w"] / 2
    x = screen_w / 2 + (r["x"] - cx_ref) * s
    y = r["y"] * s
    w, ht = r["w"] * s, r["h"] * s
    pad = float(cfg.get("results_pad_top", 0) or 0) * s
    if pad:
        y, ht = y - pad, ht + pad
    padx = float(cfg.get("results_pad_x", 0) or 0) * s
    if padx:
        x, w = x - padx, w + 2 * padx
    return int(round(x)), int(round(max(0, y))), int(round(w)), int(round(ht))


# --------------------------------------------------------------------------- image prep
def _np():
    import numpy as np
    return np


def text_mask(rgb_img, thr):
    """HUD text (white, purple, blue) is bright in the BLUE channel; the dark background and the red
    difficulty bar are not. So threshold blue -> clean dark text on white.
    thr can also be a hue spec ("hue", i, j, t, local) for bright backgrounds - see hud_mask()."""
    if isinstance(thr, (tuple, list)):
        return hud_mask(rgb_img, thr)
    np = _np()
    a = np.asarray(rgb_img.convert("RGB"))
    return a[:, :, 2] > thr


# ---- bright backgrounds (desert sand, snow, sunlit rock)
# The HUD is light ADDED to the picture. On a dark background that makes it the brightest thing (the blue
# threshold above); on bright sand everything is near white and brightness says nothing. What still
# differs is the colour BALANCE: the HUD adds light in every channel, so where the background is short of
# one channel (sand: blue) the HUD text is relatively richer in it. No HUD colour is assumed: the channel
# pairs are picked per image from the background's own colour, so a purple, white, cyan, green or amber
# HUD all work the same way (except a HUD the same colour as the background, which nothing can separate).
def bright_background(rgb_img) -> bool:
    """Sunlit sand, or a mid/bright cyan sky/ice field that would saturate the blue-channel ink threshold.
    (A 9:44 PM ET live crop of the RESULTS panel on cyan sky had luminance ~129 so the old >200 test
    missed it; blue > 170 covered ~84% of the crop and flicker dropped every frame.)"""
    np = _np()
    a = np.asarray(rgb_img.convert("RGB")).astype(np.float32)
    if not a.size:
        return False
    if float((a.mean(2) > 200).mean()) > 0.30:
        return True
    return float((a[:, :, 2] > 170).mean()) > 0.40


def _bg_colour(a):
    np = _np()
    return np.median(a.reshape(-1, 3), 0)


def hue_pairs(rgb_img, n: int = 2) -> list:
    """Channel pairs (i, j) where the background is most short of channel i relative to j, best first."""
    np = _np()
    bg = _bg_colour(np.asarray(rgb_img.convert("RGB")).astype(np.float32)) + 8
    pairs = [(i, j) for i in range(3) for j in range(3) if i != j]
    return sorted(pairs, key=lambda p: bg[p[0]] / bg[p[1]])[:n]


def _local_bg(rgb_img, block: int = 48):
    """Background colour around each pixel: the median colour of each block x block tile, smoothly
    interpolated (text strokes are a small part of a tile, so the median is the background)."""
    from PIL import Image
    np = _np()
    a = np.asarray(rgb_img.convert("RGB")).astype(np.float32)
    H, W = a.shape[:2]
    by, bx = max(1, -(-H // block)), max(1, -(-W // block))
    pad = np.pad(a, ((0, by * block - H), (0, bx * block - W), (0, 0)), mode="edge")
    med = np.median(pad.reshape(by, block, bx, block, 3).transpose(0, 2, 1, 3, 4).reshape(by, bx, -1, 3), 2)
    small = Image.fromarray(np.clip(med, 0, 255).astype(np.uint8))
    big = small.resize((bx * block, by * block), Image.BILINEAR)
    return np.asarray(big).astype(np.float32)[:H, :W]


def hud_soft(rgb_img, spec):
    """spec ("hue", i, j, t, local) -> float map: how much richer in channel i (vs j) each pixel is than
    the background (global median colour, or a local median when local), 0 where it can't be HUD
    (darker than the background, or channel i not near the pixel's top channel)."""
    np = _np()
    _, i, j, t, local = spec
    rgb = rgb_img.convert("RGB")
    a = np.asarray(rgb).astype(np.float32) + 8
    bg = (_local_bg(rgb) + 8) if local else _bg_colour(a)
    if local:
        r = a[..., i] / a[..., j] - bg[..., i] / bg[..., j]
        lb = bg.mean(2)
    else:
        r = a[..., i] / a[..., j] - bg[i] / bg[j]
        lb = float(bg.mean())
    ok = (a.mean(2) >= 0.75 * lb) & (a[..., i] >= 0.6 * a.max(2)) & (a[..., i] >= 150)
    return np.where(ok, r, 0.0)


def hud_mask(rgb_img, spec):
    return hud_soft(rgb_img, spec) > spec[3]


def bright_specs(rgb_img, kind: str = "read") -> list:
    """Mask specs to try on a bright image (they are voted like thresholds): the background's two weakest
    channel pairs, a few strengths, global and local background."""
    pairs = hue_pairs(rgb_img, 2)
    (i, j), (i2, j2) = pairs
    if kind == "search":
        return [("hue", i, j, 0.07, True), ("hue", i, j, 0.09, True)]
    if kind == "check":
        return [("hue", i, j, 0.08, True)]
    return [("hue", i, j, 0.05, False), ("hue", i, j, 0.07, False), ("hue", i, j, 0.07, True),
            ("hue", i2, j2, 0.07, False)]


def ink_mask(rgb_img):
    """Text pixels for layout checks (rows, tilt): blue threshold, or the hue mask on bright images.
    If the blue threshold saturates (cyan sky) or finds no row bands, use the hue-vs-background mask."""
    if bright_background(rgb_img):
        return text_mask(rgb_img, bright_specs(rgb_img, "check")[0])
    m = text_mask(rgb_img, 170)
    if not getattr(m, "size", 0):
        return m
    np = _np()
    frac = float(m.mean())
    rows = m.mean(axis=1) > 0.015
    bands = int(np.count_nonzero(rows[1:] & ~rows[:-1])) if rows.size > 1 else 0
    if frac >= 0.40 or bands < 6:
        return text_mask(rgb_img, bright_specs(rgb_img, "check")[0])
    return m


def spec_name(thr) -> str:
    return "-".join(map(str, thr)) if isinstance(thr, (tuple, list)) else str(thr)


def stretch_levels(img, cfg: dict | None = None):
    """A frame whose brightest HUD text is dim (the NVIDIA recordings of 2026-11-27: HUD white at ~140 of 255,
    where a live screen grab has 255) gets its levels stretched back to full range, so the brightness tests
    below work on it. A normal frame (99.9th percentile >= levels_min, 200) is returned unchanged.
    Off by default (ore_config "stretch_levels": true turns it on): a dark live scene with little HUD text
    could otherwise be stretched too."""
    import numpy as np
    c = cfg or {}
    if not c.get("stretch_levels", False):     # off for live grabs; on for recordings (tests, _try)
        return img
    a = np.asarray(img)[::8, ::8]
    hi = float(np.percentile(a.max(axis=2), 99.9))
    if hi >= float(c.get("levels_min", 200)) or hi < 60:
        return img
    lo = float(np.percentile(a.min(axis=2), 1))
    g = 250.0 / max(20.0, hi - lo)
    lut = [max(0, min(255, int((v - lo) * g))) for v in range(256)]
    return img.point(lut * 3)


def ink_stats(rgb_img, thr: int = 170) -> tuple[float, int]:
    """-> (ink fraction, number of text-row bands). Used by has_text and flicker detection."""
    np = _np()
    m = ink_mask(rgb_img) if thr == 170 else text_mask(rgb_img, thr)
    frac = float(m.mean()) if m.size else 0.0
    rows = m.mean(axis=1) > 0.015 if m.size else np.array([])
    bands = int(np.count_nonzero(rows[1:] & ~rows[:-1])) if getattr(rows, "size", 0) > 1 else 0
    return frac, bands


def has_text(rgb_img, thr: int = 170) -> bool:
    """Cheap check: enough HUD-ink pixels arranged in several text rows.
    The cyan RESULTS panel on a bright space/nebula background is dense (ink fraction often ~0.3)
    and may only show 3–4 row bands at the default threshold, so the gates are loose enough to
    try OCR rather than skip a clearly visible panel."""
    frac, bands = ink_stats(rgb_img, thr)
    return 0.003 < frac < 0.55 and bands >= 3


def flicker_frame(img, cfg: dict | None = None, peers: list | None = None) -> bool:
    """True if this RESULTS crop looks mid-flicker: too little ink, too few rows, or much fainter
    than the other frames in the same ping burst (asteroids can double-spawn and the panel blinks)."""
    c = cfg or {}
    frac, bands = ink_stats(img)
    if bands < int(c.get("flicker_min_bands", 6)) or frac < float(c.get("flicker_min_frac", 0.05)):
        return True
    if peers:
        mid = sorted(peers)[len(peers) // 2]
        if mid >= 0.08 and frac < 0.55 * mid:
            return True
    return False


def _header_hits(words) -> bool:
    seen = set()
    for w in words or []:
        t = str(w[0])
        if difflib.get_close_matches(re.sub(r"[^A-Z]", "", t.upper()) or t.upper(), ["RESULTS"], n=1, cutoff=0.7):
            return True
        lab = _label(t)
        if lab in PANEL_WORDS["results"]:
            seen.add(lab)
        if "RESULTS" in seen or len(seen) >= 2:
            return True
    return "RESULTS" in seen or len(seen) >= 2


async def has_results_header(engine, rgb_img, scale: int = 4, cfg: dict | None = None) -> bool:
    """The mining RESULTS panel starts with the word RESULTS; other HUD text (altitude, VSI...)
    can sit in the same spot while flying, so check for that header before a full read.
    If the crop cuts off the word RESULTS (the default region often starts just below it) or the
    header smears on a bright background, also accept two of the panel's row labels (MASS / RES /
    INST / COMP) anywhere in the crop.
    Windows OCR is tried on a colour / soft-grey upscale first: a hard threshold of this cyan HUD
    is typically empty."""
    if color_ocr_on(engine, cfg):
        words, _ = await color_words(engine, rgb_img, 3, cfg)
        if _header_hits(words):
            return True
        # labels may sit only in the top strip of a padded crop
        top = rgb_img.crop((0, 0, rgb_img.width, max(12, int(rgb_img.height * 0.35))))
        words, _ = await color_words(engine, top, 3, cfg)
        if _header_hits(words):
            return True
    top = rgb_img.crop((0, 0, rgb_img.width, max(12, int(rgb_img.height * 0.22))))
    if not bright_background(rgb_img):
        for thr in (170, 140, 195):
            words = await engine.words(prep(top, thr, scale))
            if _header_hits(words):
                return True
    seen = set()
    specs = bright_specs(rgb_img, "search") if bright_background(rgb_img) else (170, 145, 195, 140)
    for thr in specs:
        words = await engine.words(prep(rgb_img, thr, scale))
        for w in words:
            lab = _label(w[0])
            if lab in PANEL_WORDS["results"]:
                seen.add(lab)
        if "RESULTS" in seen or len(seen) >= 2:
            return True
    return False


def color_ocr_on(engine, cfg: dict | None = None) -> bool:
    """Windows OCR reads the cyan RESULTS panel from a colour (or soft-grey) upscale, and almost
    nothing from the hard blue-channel threshold `prep()` uses for Tesseract."""
    c = (cfg or {}).get("color_ocr", "auto")
    if str(c).lower() == "auto":
        return getattr(engine, "name", "") == "windows"
    return bool(c)


def color_prep(rgb_img, scale: int):
    """Plain RGB upscale, no threshold. Live Windows OCR on this crop reads RESULTS / MASS / percents
    where every binary prep of the same frame was empty."""
    from PIL import Image
    rgb = rgb_img.convert("RGB")
    return rgb.resize((rgb.width * scale, rgb.height * scale), Image.BICUBIC)


def soft_prep(rgb_img, scale: int, gamma: float = 1.4):
    """Contrast-stretched, inverted blue channel as RGB, no binary cut."""
    from PIL import Image
    np = _np()
    a = np.asarray(rgb_img.convert("RGB")).astype(np.float32)
    v = a[:, :, 2]
    lo, hi = (float(np.percentile(v, 1)), float(np.percentile(v, 99.5))) if v.size else (0.0, 1.0)
    v = np.clip((v - lo) / max(1.0, hi - lo), 0, 1) ** gamma
    g = Image.fromarray((255 - v * 255).astype(np.uint8))
    g = g.resize((rgb_img.width * scale, rgb_img.height * scale), Image.LANCZOS)
    return g.convert("RGB")


def scale_words(words, scale: float):
    if not scale or scale == 1:
        return list(words or [])
    out = []
    for w in words or []:
        t, x, y, ww, hh, *rest = w
        out.append((t, x / scale, y / scale, ww / scale, hh / scale, *rest))
    return out


def words_as_text(words, n: int = 240) -> str:
    parts = [str(w[0]).strip() for w in (words or []) if str(w[0]).strip()]
    s = " ".join(parts)
    return s if len(s) <= n else s[:n] + "…"


def words_to_lines(words, y_tol: float | None = None) -> list[str]:
    """Cluster OCR words into left-to-right text lines by vertical centre."""
    items = []
    heights = []
    for w in words or []:
        t = str(w[0]).strip()
        if not t:
            continue
        try:
            x, y, ww, hh = float(w[1]), float(w[2]), float(w[3]), float(w[4])
        except (TypeError, ValueError, IndexError):
            continue
        items.append((y + hh / 2, x, t))
        heights.append(hh)
    if not items:
        return []
    items.sort()
    tol = y_tol if y_tol is not None else max(8.0, (sorted(heights)[len(heights) // 2] if heights else 12) * 0.65)
    lines, cur, cy = [], [], None
    for yc, x, t in items:
        if cy is None or abs(yc - cy) <= tol:
            cur.append((x, t))
            cy = yc if cy is None else 0.5 * (cy + yc)
        else:
            lines.append(" ".join(t for _, t in sorted(cur)))
            cur, cy = [(x, t)], yc
    if cur:
        lines.append(" ".join(t for _, t in sorted(cur)))
    return lines


def _as_line_passes(passes) -> list[list[str]]:
    if not passes:
        return []
    if isinstance(passes, str):
        return [[p for p in re.split(r"\s*\|\s*|\n+", passes) if p.strip()]]
    if isinstance(passes[0], str):
        return [list(passes)]
    # list of word lists or already list of line lists
    out = []
    for p in passes:
        if not p:
            continue
        if isinstance(p, str):
            out.append([p])
        elif isinstance(p[0], str):
            out.append(list(p))
        else:
            out.append(words_to_lines(p))
    return out


def ore_rows(scan: dict) -> list[tuple]:
    """Normalize scan['ores'] to (pct, name, quality) tuples (dict or sequence)."""
    out = []
    for o in (scan or {}).get("ores") or []:
        if isinstance(o, dict):
            out.append((o.get("pct"), o.get("name"), o.get("quality")))
        elif isinstance(o, (list, tuple)):
            trip = tuple(o) + (None,) * 3
            out.append(trip[:3])
        else:
            out.append((o, None, None))
    return out


_MASS_LAB = re.compile(r"(?<![A-Z])MASS\W{0,4}(\d[\d\s,]{2,8})", re.I)
_RES_LAB = re.compile(r"(?<![A-Z])RES(?:IST(?:ANCE)?)?\W{0,4}(?:[+-]?\d{1,3}\s*[%xX*]\s+)?(\d{1,3}(?:[.,]\d+)?)\s*[%xX*]?", re.I)
_INST_LAB = re.compile(r"(?<![A-Z])INST(?:AB(?:ILITY)?)?\W{0,4}(?:[+-]?\d{1,3}\s*[%xX*]\s+)?(\d+[.,]\d{1,3}|\d{2,5})", re.I)
_SCU_LAB = re.compile(r"(\d+[.,]\d{1,3})\s*SC[UV]\b|\bCOMP(?:OSITION)?\.?\W{0,6}(\d+[.,]\d{1,3})", re.I)
_BARE_MASS = re.compile(r"\b(\d{5,6})\b")  # 4-digit only from a MASS label (40.25% must not become 4025 kg)
_MASS_MIN, _MASS_MAX = 50, 500000
_ORE_ROW = re.compile(
    r"(\d{1,3}[.,]\d{1,2})\s*[%xX*]?(?:\s+(.+?))?\s+(\d{1,4})\s*$",
    re.I,
)


def _num(s: str):
    s = (s or "").replace(" ", "").replace(",", ".")
    # thousands with a comma already turned to dot: 26.742 -> 26742 if 3 decimals and no leading 0
    if re.fullmatch(r"\d+\.\d{3}", s) and not s.startswith("0"):
        s = s.replace(".", "")
    try:
        return float(s) if "." in s else int(s)
    except ValueError:
        return None


def _percent_values(text: str) -> list:
    out = []
    for m in re.finditer(r"(\d{1,3}[.,]\d{1,2})\s*[%xX*]", text or ""):
        v = _num(m.group(1))
        if v is not None:
            out.append(float(v))
    return out


def mass_ok(v, text: str = "") -> bool:
    """Reject composition artifacts (40.25% -> 4025) and truncated suffixes (742 from 26742)."""
    if v is None:
        return False
    try:
        n = int(round(float(v)))
    except (TypeError, ValueError):
        return False
    if not (_MASS_MIN <= n <= _MASS_MAX):
        return False
    blob = text or ""
    compact = re.sub(r"\s+", "", blob)
    for p in _percent_values(blob):
        if abs(n - p * 100) < 0.51:
            return False
    # a longer digit run in the same text that ends with this value is the real mass
    for m in re.finditer(r"\d{5,6}", compact):
        long = int(m.group(0))
        if long != n and str(long).endswith(str(n)):
            return False
    return True


def prefer_mass(cur, alt, text: str = "", unsure: dict | None = None):
    """Keep the more plausible of two mass readings given the OCR text."""
    ok_c, ok_a = mass_ok(cur, text), mass_ok(alt, text)
    if ok_c and not ok_a:
        return cur
    if ok_a and not ok_c:
        return alt
    if not ok_c and not ok_a:
        return None

    def score(v, mine):
        n = int(round(float(v)))
        s = len(str(n))
        if re.search(rf"\b{n}\b", text or ""):
            s += 10
        u = ((unsure or {}).get("mass") or "") if mine else ""
        if u:
            s -= 6
        return s
    return cur if score(cur, True) >= score(alt, False) else alt


def parse_results_lines(passes) -> dict:
    """OCR lines (or word lists) of a RESULTS panel -> scan, when word-box layout failed.
    Votes over several passes; fuzzy ore names; RES 0% is a valid reading."""
    from collections import Counter
    line_sets = _as_line_passes(passes)
    mass_c, res_c, inst_c, scu_c, rock_c, diff_c = Counter(), Counter(), Counter(), Counter(), Counter(), Counter()
    ore_passes: list[list[dict]] = []
    all_lines: list[str] = []
    for lines in line_sets:
        all_lines.extend(lines)
        blob = "  ".join(lines)
        rocks_this, ores_this = [], []
        for line in lines:
            U = line.upper()
            if re.search(r"RESULTS", re.sub(r"[^A-Z]", "", U)):
                continue
            m = _MASS_LAB.search(line)
            if m:
                v = _num(m.group(1))
                if v is not None and mass_ok(int(v), line + " " + blob):
                    mass_c[int(v)] += 2
            m = _RES_LAB.search(line)
            if m:
                v = _num(m.group(1))
                if v is not None and 0 <= float(v) <= 100:
                    res_c[float(v) if not float(v).is_integer() else int(v)] += 2
            m = _INST_LAB.search(line)
            if m:
                v = _num(m.group(1))
                if v is not None:
                    inst_c[float(v)] += 2
            m = _SCU_LAB.search(line)
            if m:
                v = _num(m.group(1) or m.group(2))
                if v is not None:
                    scu_c[float(v)] += 2
            d = difflib.get_close_matches(_letters(line), DIFFICULTIES, n=1, cutoff=0.75)
            if d:
                diff_c[d[0]] += 1
            om = _ORE_ROW.search(line.strip())
            if om:
                pct = _num(om.group(1))
                raw_name = (om.group(2) or "").strip()
                name, sc = _match_ore(raw_name) if raw_name else (None, 0.0)
                q = _num(om.group(3))
                if pct is not None and 0 < float(pct) <= 100:
                    full = (name if name == "INERT MATERIALS" else (f"{name} (ORE)" if name else None))
                    ores_this.append({"pct": float(pct), "name": full, "quality": (0.0 if name == "INERT MATERIALS" else q), "sc": sc})
                    continue
            name, sc = _ore_in(line)[:2] if True else (None, 0)
            # _ore_in returns (name, score) or maybe more
        # rock: the name row (not a composition percent row, not the RESULTS/MASS labels).
        # Windows often dumps the whole panel into one line; still score tokens like SAVROM.
        def consider_rock(text, min_sc=0.6):
            n, sc = _match_ore(text)
            if n and sc >= min_sc:
                rock_c[n] += sc
                return True
            n2, sc2 = _ore_in(text)
            if n2 and sc2 >= min_sc:
                rock_c[re.sub(r"\s*\((ORE|RAW)\)$", "", n2)] += sc2
                return True
            return False
        found_rock = False
        for ln in lines:
            # a real composition row has one '%'; a full-panel dump has several and must be tokenized
            if (_ORE_ROW.search(ln.strip()) and ln.count("%") <= 1
                    and "RESULTS" not in ln.upper() and not re.search(r"\bMASS\b", ln, re.I)):
                continue
            if any(d in _letters(ln) for d in DIFFICULTIES) and not re.search(r"%", ln):
                continue
            # split when the line is a full-panel dump or still has a RESULTS header word
            parts = (re.split(r"[|/,\s]+", ln) if (len(ln) > 24 or "RESULTS" in ln.upper()) else [ln])
            for cand in parts:
                if re.fullmatch(r"(RESULTS|MASS|RES|INST|COMP|INFO|STS|NTS|ASS|ASSS)", cand, re.I):
                    continue
                if consider_rock(cand):
                    found_rock = True
                    break
            if found_rock:
                break
        # bare 5-6 digit mass if labelled mass was missed (never 40.25% -> 4025)
        if not mass_c:
            for m in _BARE_MASS.finditer(blob):
                v = int(m.group(1))
                if not mass_ok(v, blob):
                    continue
                ctx = blob[max(0, m.start() - 12):m.end() + 8].upper()
                if re.search(r"INST|\bSTS\b|\bNTS\b", ctx):
                    continue
                mass_c[v] += 3 if re.search(r"MAS", ctx) else 1
        # also pick up bare "12.41%" tokens that were not part of a name+quality row
        for ln in lines:
            for m in re.finditer(r"(\d{1,3}[.,]\d{1,2})\s*[%xX*]", ln):
                v = _num(m.group(1))
                if v is None or not (0 < float(v) <= 100):
                    continue
                if any(o.get("pct") is not None and abs(o["pct"] - float(v)) < 0.05 for o in ores_this):
                    continue
                ores_this.append({"pct": float(v), "name": None, "quality": None, "sc": 0})
        if ores_this:
            ore_passes.append(ores_this)

    def winner(c: Counter, *ok):
        if not c:
            return None
        v, n = c.most_common(1)[0]
        return v

    rock = winner(rock_c)
    if rock and rock != "INERT MATERIALS":
        # prefer (ORE) as on the HUD; RAW if that's all we saw
        rock_full = f"{rock} (ORE)"
    else:
        rock_full = rock
    ores = []
    if ore_passes:
        # take the pass with the most rows, then vote pct/name/quality per row index
        from collections import defaultdict
        cols = defaultdict(lambda: {"pct": Counter(), "name": Counter(), "quality": Counter()})
        for rows in ore_passes:
            for i, r in enumerate(rows):
                if r.get("pct") is not None:
                    cols[i]["pct"][r["pct"]] += 1
                if r.get("name"):
                    cols[i]["name"][r["name"]] += 1
                if r.get("quality") is not None:
                    cols[i]["quality"][r["quality"]] += 1
        for i in sorted(cols):
            c = cols[i]
            ores.append({
                "pct": winner(c["pct"]),
                "name": winner(c["name"]),
                "quality": winner(c["quality"]),
            })
    mass_v = winner(mass_c)
    if mass_v is not None and not mass_ok(mass_v, "  ".join(all_lines)):
        mass_v = None
    scan = {"rock": rock_full, "mass": mass_v, "res": winner(res_c), "inst": winner(inst_c),
            "difficulty": winner(diff_c), "comp_scu": winner(scu_c), "ores": ores,
            "unsure": {}, "problems": [], "ocr": " | ".join(all_lines[:24])}
    if scan["mass"] is None and not ores:
        scan["problems"] = ["layout"]
    return scan


def merge_scan(base: dict, alt: dict) -> dict:
    """Fill fields the word-box layout missed from a line parse."""
    if not isinstance(alt, dict):
        return base
    out = dict(base)
    filled = list(out.get("from_lines") or [])
    ocr = out.get("ocr") or alt.get("ocr") or ""
    for k in ("rock", "res", "inst", "difficulty", "comp_scu"):
        if out.get(k) is None and alt.get(k) is not None:
            out[k] = alt[k]
            filled.append(k)
    if alt.get("mass") is not None or out.get("mass") is not None:
        chosen = prefer_mass(out.get("mass"), alt.get("mass"), ocr, out.get("unsure"))
        if chosen != out.get("mass"):
            out["mass"] = chosen
            filled.append("mass")
        elif out.get("mass") is not None and not mass_ok(out.get("mass"), ocr):
            out["mass"] = chosen  # None if both implausible
            filled.append("mass")
    if not out.get("ores") and alt.get("ores"):
        out["ores"] = alt["ores"]
        filled.append("ores")
    if alt.get("ocr") and not out.get("ocr"):
        out["ocr"] = alt["ocr"]
    if filled:
        out["from_lines"] = filled
        u = dict(out.get("unsure") or {})
        u.setdefault("layout", "some fields filled from OCR lines")
        out["unsure"] = u
    return out


def sharp_prep(rgb_img, scale: int = 3):
    from PIL import Image, ImageFilter
    rgb = rgb_img.convert("RGB").resize((rgb_img.width * scale, rgb_img.height * scale), Image.BICUBIC)
    return rgb.filter(ImageFilter.UnsharpMask(radius=2, percent=150, threshold=2))


def iter_row_strips(img, min_h: int = 6):
    """Yield (y0, y1, crop) for each ink row band, padded a little."""
    np = _np()
    frac, _ = ink_stats(img)
    m = ink_mask(img)
    if not m.size:
        return
    rows = (m.mean(axis=1) > 0.015).astype(np.uint8)
    bands, in_b, a = [], False, 0
    for i, v in enumerate(rows):
        if v and not in_b:
            a, in_b = i, True
        elif not v and in_b:
            bands.append((a, i)); in_b = False
    if in_b:
        bands.append((a, len(rows)))
    H = img.height
    for a, b in bands:
        pad = max(2, (b - a) // 2)
        y0, y1 = max(0, a - pad), min(H, b + pad)
        if y1 - y0 >= min_h:
            yield y0, y1, img.crop((0, y0, img.width, y1))



async def color_words(engine, rgb_img, scale: int = 3, cfg: dict | None = None):
    """-> (words in *crop* coordinates, raw text). Empty lists if colour OCR is off."""
    if not color_ocr_on(engine, cfg):
        return [], ""
    all_w, texts = [], []
    for make in (color_prep, soft_prep, sharp_prep):
        pim = make(rgb_img, scale)
        ws = await engine.words(pim)
        all_w.extend(scale_words(ws, scale))
        t = words_as_text(ws)
        if t:
            texts.append(t)
    return all_w, " | ".join(texts)


def prep(rgb_img, thr, scale: int, blur: float = 0.35, invert: bool = False):
    """-> black text on white (or inverted), `scale` x. thr: blue threshold, or a hue spec (bright images)."""
    from PIL import Image, ImageFilter
    np = _np()
    if isinstance(thr, (tuple, list)):
        # upscale the continuous hue map, then cut at t (a cut-then-upscaled mask makes blobby glyphs)
        b = Image.fromarray((np.clip(hud_soft(rgb_img, thr) / (2 * thr[3]), 0, 1) * 255).astype(np.uint8))
        thr = 127
    else:
        b = rgb_img.convert("RGB").split()[2]
    b = b.resize((rgb_img.width * scale, rgb_img.height * scale), Image.BICUBIC)
    if blur:
        b = b.filter(ImageFilter.GaussianBlur(scale * blur))
    a = np.asarray(b)
    dark, light = (255, 0) if invert else (0, 255)      # invert: white text on black
    return Image.fromarray(np.where(a > thr, dark, light).astype(np.uint8))


# --------------------------------------------------------------------------- OCR engines
class OcrUnavailable(RuntimeError):
    """An OCR engine can't run on this PC (missing package, program or language)."""


class TesseractEngine:
    name = "tesseract"

    def __init__(self, cmd: str | None = None):
        try:
            import pytesseract
        except ImportError:
            raise OcrUnavailable("the pytesseract package isn't installed "
                                 "(.venv\\Scripts\\python.exe -m pip install pytesseract)") from None
        self.t = pytesseract
        exe = shutil.which("tesseract") or (cmd if cmd and Path(cmd).exists() else None)
        if not exe:
            raise OcrUnavailable("Tesseract isn't installed on this PC (tesseract.exe not found"
                                 + (f" on PATH or at {cmd}" if cmd else " on PATH") + "). Install it from "
                                 "https://github.com/UB-Mannheim/tesseract/wiki or set tesseract_cmd in ore_config.json - or use the built-in Windows OCR: --engine windows")
        pytesseract.pytesseract.tesseract_cmd = exe

    async def words(self, img, sparse: bool = False):
        return await asyncio.to_thread(self._words, img, sparse)

    async def lines(self, img):
        return await asyncio.to_thread(lambda: [l for l in self.t.image_to_string(img, config="--psm 6").splitlines() if l.strip()])

    def _words(self, img, sparse=False):
        d = self.t.image_to_data(img, config="--psm 11" if sparse else "--psm 6", output_type=self.t.Output.DICT)
        return [(t.strip(), d["left"][i], d["top"][i], d["width"][i], d["height"][i])
                for i, t in enumerate(d["text"]) if t.strip()]

    async def numbers(self, crops, chars: str = "0123456789.%"):
        def run():
            img, spans = stack(crops)
            d = self.t.image_to_data(img, config=f"--psm 6 -c tessedit_char_whitelist={chars}",
                                     output_type=self.t.Output.DICT)
            ws = [(t.strip(), d["left"][i], d["top"][i], d["width"][i], d["height"][i])
                  for i, t in enumerate(d["text"]) if t.strip()]
            out = assign(ws, spans)
            # washed-out compass badges: psm 6 on the stack often misreads (3,286 for 3,385).
            # psm 13 on the crop alone is more accurate. For ordinary (non-badge) crops, only retry
            # when psm 6 didn't parse.
            for i, t in enumerate(out):
                badge = bool(getattr(crops[i], "info", {}).get("badge"))
                if sig_parse(t) and not badge:
                    continue
                for psm in (13, 7):
                    tt = self.t.image_to_string(crops[i], config=f"--psm {psm} -c tessedit_char_whitelist={chars}")
                    if sig_parse(tt):
                        out[i] = tt
                        break
            return out
        return await asyncio.to_thread(run)


class WindowsEngine:
    """Windows.Media.Ocr (built into Windows 10/11). pip: winrt-runtime winrt-Windows.Media.Ocr
    winrt-Windows.Graphics.Imaging winrt-Windows.Storage.Streams winrt-Windows.Foundation
    winrt-Windows.Foundation.Collections winrt-Windows.Globalization  (or the older single `winsdk`)."""
    name = "windows"

    def __init__(self):
        try:
            from winrt.windows.media.ocr import OcrEngine  # noqa: F401
        except ImportError:
            try:
                import winsdk  # noqa: F401
            except ImportError:
                raise OcrUnavailable("the Windows OCR packages aren't installed "
                                     "(.venv\\Scripts\\python.exe -m pip install -r requirements-ore.txt)"
                                     if sys.platform == "win32" else "Windows OCR only runs on Windows") from None
        try:
            from winrt.windows.media.ocr import OcrEngine
            from winrt.windows.graphics.imaging import SoftwareBitmap, BitmapPixelFormat
            from winrt.windows.storage.streams import DataWriter
            from winrt.windows.globalization import Language
        except ImportError:
            from winsdk.windows.media.ocr import OcrEngine  # type: ignore
            from winsdk.windows.graphics.imaging import SoftwareBitmap, BitmapPixelFormat  # type: ignore
            from winsdk.windows.storage.streams import DataWriter  # type: ignore
            from winsdk.windows.globalization import Language  # type: ignore
        self.SB, self.PF, self.DW = SoftwareBitmap, BitmapPixelFormat, DataWriter
        eng = None
        try:
            eng = OcrEngine.try_create_from_language(Language("en-US"))
        except Exception:
            pass
        self.engine = eng or OcrEngine.try_create_from_user_profile_languages()
        if self.engine is None:
            raise OcrUnavailable("Windows OCR has no language installed (Settings > Time & language > Language: add English)")
        try:
            self.max_dim = int(OcrEngine.max_image_dimension)
        except Exception:
            self.max_dim = 2600

    def _bitmap(self, img):
        rgba = img.convert("RGBA")
        r, g, b, a = rgba.split()
        from PIL import Image
        bgra = Image.merge("RGBA", (b, g, r, a)).tobytes()
        dw = self.DW()
        try:
            dw.write_bytes(bgra)
        except TypeError:
            dw.write_bytes(list(bgra))
        return self.SB.create_copy_from_buffer(dw.detach_buffer(), self.PF.BGRA8, rgba.width, rgba.height)

    async def lines(self, img):
        res = await self.engine.recognize_async(self._bitmap(img))
        return [line.text for line in res.lines if line.text.strip()]

    async def words(self, img, sparse: bool = False):      # Windows OCR finds scattered text on its own
        res = await self.engine.recognize_async(self._bitmap(img))
        # Windows levels tilted text first and gives the word boxes in that levelled image: turn them back
        # by TextAngle around the image centre (head tracking tilts the HUD panels)
        ang = 0.0
        try:
            ang = float(res.text_angle or 0.0)
        except Exception:
            pass
        out = []
        for line in res.lines:
            for w in line.words:
                br = w.bounding_rect
                x, y = unrotate_box(float(br.x), float(br.y), float(br.width), float(br.height), ang, img.width, img.height)
                out.append((w.text.strip(), x, y, int(br.width), int(br.height)))
        return out

    async def numbers(self, crops, chars: str = ""):     # Windows OCR has no character whitelist
        # Windows OCR refuses images taller/wider than OcrEngine.MaxImageDimension: read in chunks
        out, group, h = [], [], 40
        for c in crops + [None]:
            if c is not None and (not group or h + c.height + 40 <= self.max_dim):
                group.append(c); h += c.height + 40
                continue
            if group:
                img, spans = stack(group)
                out += assign(await self.words(img), spans)
            group, h = ([c], 40 + c.height + 40) if c is not None else ([], 40)
        return out


def unrotate_box(x: float, y: float, w: float, h: float, angle: float, W: int, H: int) -> tuple:
    """Windows OCR word box in its levelled frame (it levels text tilted by `angle` degrees itself) ->
    top-left in the real image: turn the box centre back by +angle around the image centre."""
    if not angle:
        return int(round(x)), int(round(y))
    t = math.radians(angle)
    mx, my = x + w / 2 - W / 2, y + h / 2 - H / 2
    return (int(round(W / 2 + mx * math.cos(t) - my * math.sin(t) - w / 2)),
            int(round(H / 2 + mx * math.sin(t) + my * math.cos(t) - h / 2)))


def make_engine(cfg: dict):
    pref = cfg.get("engine", "auto")
    errs = []
    order = ["windows", "tesseract"] if pref == "auto" else [pref]
    if any(n not in ("windows", "tesseract") for n in order):
        raise OcrUnavailable(f"unknown OCR engine '{pref}' (use auto, windows or tesseract)")
    for name in order:
        try:
            return WindowsEngine() if name == "windows" else TesseractEngine(cfg.get("tesseract_cmd"))
        except Exception as e:
            errs.append(f"{name}: {e}")
    raise OcrUnavailable("no OCR engine available - " + "; ".join(errs))


# --------------------------------------------------------------------------- parsing
# The panel always lays out the same way (crop pixels, as fractions of the crop width):
#   RESULTS / rock name / MASS v / RES v / INST v / (difficulty) / COMP v SCU / ---- /
#   ore rows:  pct% (x<0.24)   NAME (KIND) (0.24-0.79)   quality (>0.79)
# Windows OCR is noisy and each threshold pass catches different words, so every pass is merged
# by row (y clustering) and each field is decided by voting. Fields that can't be confirmed are
# flagged in scan["unsure"] instead of being guessed.
LABELS = ["MASS", "RES", "INST", "COMP"]
LABEL_KEY = {"MASS": "mass", "RES": "res", "INST": "inst", "COMP": "comp_scu"}
ZONES = {   # x-centre ranges (fraction of crop width) where each value sits
    "label": (0.0, 0.24), "value": (0.40, 0.79), "pct": (0.0, 0.24), "name": (0.24, 0.79), "quality": (0.79, 1.0),
}
# OCR confusions inside numbers (Windows: 't' '!' 'l' 'I' for 1, 'O' for 0, 'B' for 8 ...)
NUM_FIX = str.maketrans({"O": "0", "o": "0", "D": "0", "Q": "0", "I": "1", "l": "1", "|": "1", "T": "1", "t": "1",
                         "i": "1", "!": "1", "L": "1", "S": "5", "s": "5", "B": "8", "Z": "2", "z": "2", "G": "6",
                         "g": "9", ",": ".", "A": "4"})
PCT_CHARS = "%xXt"     # what the % sign comes out as


def _num(s: str) -> float | None:
    s = re.sub(r"[%xX]+$", "", s.strip()).translate(NUM_FIX)
    s = re.sub(r"[^0-9.]", "", s)
    if s.count(".") > 1:
        head, _, tail = s.rpartition(".")
        s = head.replace(".", "") + "." + tail
    try:
        return float(s) if s not in ("", ".") else None
    except ValueError:
        return None


def _union(ws):
    x0 = min(w[1] for w in ws); y0 = min(w[2] for w in ws)
    x1 = max(w[1] + w[3] for w in ws); y1 = max(w[2] + w[4] for w in ws)
    return (x0, y0, x1 - x0, y1 - y0)


# number formats on the RESULTS panel
FMT = {
    "mass": (r"\d{1,9}", None),            # 30996
    "res": (r"\d{1,3}", None),             # 49%
    "inst": (r"\d{1,5}\.\d{2}", 2),        # 173.47  (always 2 decimals)
    "comp_scu": (r"\d{1,5}\.\d{2}", 2),    # 16.02
    "pct": (r"\d{1,3}\.\d{2}", 2),         # 58.55%
    "quality": (r"\d{1,4}", None),         # 597
}


def _norm_variants(kind: str, raw: str) -> list[tuple[str, bool]]:
    """All valid readings of one OCR string -> [(value, clean)]. clean=False when letters had to be
    turned into digits or a lost decimal point re-inserted (those count less in the vote).
    A trailing x/X/t may be the % sign or (t) a '1' followed by a lost %: both are tried and the
    number format decides (pct always has 2 decimals: '8.4tx' -> 8.41, '2.50X' -> 2.50)."""
    s = re.sub(r"\s+", "", raw)
    s = re.sub(r"^[^0-9A-Za-z!|]+|[^0-9A-Za-z%!|]+$", "", s)
    if not s:
        return []
    bases = {s}
    m = re.match(r"^(.*?)([%xXt]+)$", s)
    if m and m.group(1):
        bases.add(m.group(1))                                   # strip the % (or what OCR made of it)
        if m.group(2)[0] == "t":
            bases.add(m.group(1) + "1" + (m.group(2)[1:] and ""))  # 't' was a '1'
    out = {}
    pat, dec = FMT[kind]
    for b in bases:
        b = b.rstrip("%xX")
        fixed = b.translate(NUM_FIX)
        clean = fixed == b
        fixed = re.sub(r"[^0-9.]", "", fixed)
        if dec and "." not in fixed and len(fixed) > dec:
            fixed, clean = fixed[:-dec] + "." + fixed[-dec:], False
        if not re.fullmatch(pat, fixed):
            continue
        v = float(fixed)
        if kind in ("res", "pct") and v > 100 or kind == "quality" and v > 1000:
            continue
        val = fixed if dec else str(int(v))
        out[val] = out.get(val, False) or clean
    return list(out.items())


def _norm(kind: str, raw: str) -> str | None:
    """Single best normalisation (kept for callers that need one value)."""
    v = _norm_variants(kind, raw)
    return sorted(v, key=lambda t: (t[1], len(t[0])), reverse=True)[0][0] if v else None


def _dropped(short: str, long: str) -> bool:
    """True if `short` is `long` with glyphs lost the way OCR loses them: leading characters
    (e.g. 173.47 -> 73.47, 597 -> 97) or one thin '1' anywhere (16.02 -> 6.02)."""
    if len(short) >= len(long):
        return False
    if long.endswith(short):
        return True
    return any(long[i] == "1" and long[:i] + long[i + 1:] == short for i in range(len(long)))


def _vote(kind: str, cands: list[str]):
    """Vote over raw readings -> (value, status, ranked values, scores).
    Each distinct reading scores its own votes plus the votes of shorter readings that are the
    same number with glyphs dropped (so '97' x3 supports '597' x1, but '300996' gets no help
    from '30996'). status: ok (2+ reads and nothing unexplained disagrees), single (1 read),
    conflict (a reading that can't be explained has more than half the
    winner's votes, or all of them together outnumber it), missing."""
    own: dict[str, float] = {}
    for c in cands:
        vs = _norm_variants(kind, c)
        for v, clean in vs:
            own[v] = own.get(v, 0) + (1.0 if clean else 0.6) / len(vs)
    if not own:
        return None, "missing", [], {}
    score = {v: own[v] + sum(own[u] for u in own if _dropped(u, v)) for v in own}
    ranked = sorted(own, key=lambda v: (score[v], len(v)), reverse=True)
    top = ranked[0]
    # a stray mark in front of the digits ('%6.02', '%.02') usually is a thin '1' the OCR couldn't read
    maybe = None
    for c in cands:
        m = re.match(r"^\s*([^0-9A-Za-z\s.!|]+)([0-9.].*)$", c)
        if m:
            alt = [v for v, _ in _norm_variants(kind, "1" + m.group(2)) if v != top and top and _dropped(top, v)]
            if alt:
                maybe = alt[0]
                break
    if maybe and not any(_dropped(top, v) and own.get(v, 0) for v in own):
        return float(top), "lead", [top, maybe], score
    rivals = [own[u] for u in own if u != top and not _dropped(u, top)]
    if rivals and (own[top] < 2 * max(rivals) or sum(rivals) > own[top]):
        status = "conflict"
    elif own[top] >= 1.5:
        status = "ok"
    else:
        status = "single"
    return float(top), status, ranked, score


def _pct_combo(options: list[list[str]], weights: list[dict]):
    """Choose one candidate per ore row so the percentages add up to 100 (the HUD rounds each,
    so allow +-0.03). -> (best combo or None, set of row indexes where another combo that also
    adds up is nearly as likely, i.e. the sum can't decide them)."""
    import itertools
    opts = [o[:5] for o in options]
    if any(not o for o in opts):
        return None, set()
    valid = []
    for combo in itertools.product(*opts):
        if abs(sum(float(c) for c in combo) - 100) <= 0.03:
            score = (sum(weights[i].get(c, 0) for i, c in enumerate(combo)), sum(len(c) for c in combo))
            valid.append((score, combo))
    if not valid:
        return None, set()
    valid.sort(reverse=True)
    best = valid[0]
    doubt = set()
    for sc, combo in valid[1:]:
        diff = [i for i, (a, b) in enumerate(zip(best[1], combo)) if a != b]
        mine = sum(weights[i].get(best[1][i], 0) for i in diff)
        theirs = sum(weights[i].get(combo[i], 0) for i in diff)
        if theirs * 4 > mine:            # the rows where they differ aren't clearly decided
            doubt |= set(diff)
    return [float(c) for c in best[1]], doubt


ORE_KINDS = ["ORE", "RAW"]


def _letters(s: str) -> str:
    return re.sub(r"[^A-Z ]", "", s.upper().replace("!", "I").replace("|", "I").replace("0", "O")).strip()


def _is_kind(tok: str) -> str | None:
    t = tok.strip()
    if not ("(" in t or ")" in t):
        return None
    k = _letters(t).replace(" ", "")
    if not k:
        return ""            # a lone bracket
    m = difflib.get_close_matches(k, ORE_KINDS, n=1, cutoff=0.6)
    return m[0] if m else None


def _match_ore(text: str) -> tuple[str | None, float]:
    """Fuzzy match against the known ore names; tries the words with and without spaces
    ('GOI D' -> GOLD, 'tNrRT MATERIAIS' -> INERT MATERIALS)."""
    best, score = None, 0.0
    for s in {_letters(text), _letters(text).replace(" ", "")}:
        if len(s.replace(" ", "")) < 2:
            continue
        for name in KNOWN_ORES:
            for target in (name, name.replace(" ", "")):
                r = difflib.SequenceMatcher(None, s, target).ratio()
                if r > score:
                    best, score = name, r
            if name == "INERT MATERIALS":       # 'MATERIALS' alone is enough
                r = difflib.SequenceMatcher(None, s, "MATERIALS").ratio()
                if r > score:
                    best, score = name, r
    return (best, score) if score >= 0.6 else (None, score)


def _cluster_rows(words):
    """words: (text, x, y, w, h, pass_id) from every pass -> rows by vertical centre."""
    hs = sorted(w[4] for w in words)
    hmed = hs[len(hs) // 2] if hs else 30
    rows = []
    for w in sorted(words, key=lambda w: w[2] + w[4] / 2):
        cy = w[2] + w[4] / 2
        if rows and cy - rows[-1]["cy"] < hmed * 0.55:
            r = rows[-1]
            r["w"].append(w)
            r["cy"] = sum(v[2] + v[4] / 2 for v in r["w"]) / len(r["w"])
        else:
            rows.append({"cy": cy, "w": [w]})
    return rows, hmed


def _toks(row, p, zone, W):
    a, b = ZONES[zone]
    return sorted([w for w in row["w"] if w[5] == p and a * W <= w[1] + w[3] / 2 < b * W], key=lambda w: w[1])


def layout(passes: list[list], W: int | None = None) -> dict:
    """Merge the word lists of several OCR passes (same coordinates) and find every field.
    Returns the scan skeleton with raw candidates per field and a box per field for re-reading."""
    words = [(str(w[0]), int(w[1]), int(w[2]), int(w[3]), int(w[4]), p)
             for p, ws in enumerate(passes) for w in ws if str(w[0]).strip()]
    if not words:
        return {"rows": [], "fields": {}, "ores": [], "W": W or 0}
    W = W or int(max(w[1] + w[3] for w in words) / 0.9)
    rows, hmed = _cluster_rows(words)
    P = range(len(passes))

    def zone_box(row, zone):
        a, b = ZONES[zone]
        return (int(a * W) + 4, int(row["cy"] - hmed * 0.75), int((b - a) * W) - 8, int(hmed * 1.5))

    # header
    start = 0
    for i, r in enumerate(rows):
        if any(difflib.SequenceMatcher(None, _letters(w[0]).replace(" ", ""), "RESULTS").ratio() >= 0.7 for w in r["w"]):
            start = i + 1
            break
    # classify rows
    for r in rows[start:]:
        lab_votes, diff_votes = {}, {}
        for p in P:
            lt = _letters("".join(w[0] for w in _toks(r, p, "label", W))).replace(" ", "")
            if lt:
                m = max(LABELS, key=lambda L: difflib.SequenceMatcher(None, lt, L).ratio())
                sc = difflib.SequenceMatcher(None, lt, m).ratio()
                if sc >= 0.6:
                    lab_votes[m] = lab_votes.get(m, 0) + sc
            if any(re.fullmatch(r"SC[UV]", w[0].upper()) for w in r["w"] if w[5] == p):
                lab_votes["COMP"] = lab_votes.get("COMP", 0) + 0.8
            full = _letters(" ".join(w[0] for w in sorted([w for w in r["w"] if w[5] == p], key=lambda w: w[1])))
            d = difflib.get_close_matches(full, DIFFICULTIES, n=1, cutoff=0.6)
            if d:
                diff_votes[d[0]] = diff_votes.get(d[0], 0) + 1
        r["label"] = max(lab_votes, key=lab_votes.get) if lab_votes else None
        r["diff"] = max(diff_votes, key=diff_votes.get) if diff_votes and not r["label"] else None
    body = rows[start:]
    idx = {r["label"]: i for i, r in enumerate(body) if r["label"]}
    # rows between the rock row and COMP keep their order (MASS, RES, INST) even if a label was missed
    first_lab = min(idx.values()) if idx else None
    comp_i = idx.get("COMP")
    out = {"W": W, "hmed": hmed, "fields": {}, "ores": [], "rock": None, "difficulty": None, "rows": body}
    # rock: the row above the first label
    rock_rows = body[:first_lab] if first_lab is not None else body[:1]
    if rock_rows:
        r = rock_rows[-1]
        out["rock"] = _name_votes(r, P, None)
    for r in body:
        if r.get("diff"):
            out["difficulty"] = (r["diff"], sum(1 for p in P if difflib.get_close_matches(
                _letters(" ".join(w[0] for w in r["w"] if w[5] == p)), [r["diff"]], n=1, cutoff=0.6)))
    for L in LABELS:
        key = LABEL_KEY[L]
        if L in idx:
            r = body[idx[L]]
            cands, toks = [], []
            for p in P:
                ts = [w for w in _toks(r, p, "value", W) if not re.fullmatch(r"SC[UV]|\W+", w[0].upper())]
                if ts:
                    cands.append("".join(w[0] for w in ts))
                    toks += ts
            box = _union([w[:5] for w in toks]) if toks else zone_box(r, "value")
            out["fields"][key] = {"cands": cands, "box": box}
    # ore rows: everything below COMP (or below the difficulty row when COMP wasn't found)
    if comp_i is None:
        di = [i for i, r in enumerate(body) if r.get("diff")]
        comp_i = di[-1] + 1 if di else None
    if comp_i is not None:
        for r in body[comp_i + 1:]:
            real = [w for w in r["w"] if re.search(r"[0-9A-Za-z]", w[0]) and w[3] < 0.5 * W]
            if not real:
                continue                         # the dotted separator bar (one very wide "word")
            ore = {"pct": {"cands": [], "box": None}, "quality": {"cands": [], "box": None}}
            ptoks, qtoks = [], []
            for p in P:
                ts = _toks(r, p, "pct", W)
                if ts:
                    ore["pct"]["cands"].append("".join(w[0] for w in ts)); ptoks += ts
                ts = [w for w in _toks(r, p, "quality", W) if not _is_kind(w[0])]
                if ts:
                    ore["quality"]["cands"].append("".join(w[0] for w in ts)); qtoks += ts
            ore["pct"]["box"] = _union([w[:5] for w in ptoks]) if ptoks else zone_box(r, "pct")
            ore["quality"]["box"] = _union([w[:5] for w in qtoks]) if qtoks else zone_box(r, "quality")
            ore["name"] = _name_votes(r, P, W)
            good_pct = any(_norm_variants("pct", c) for c in ore["pct"]["cands"])
            good_q = any(_norm_variants("quality", c) for c in ore["quality"]["cands"])
            if not (ore["name"]["name"] or ore["name"]["kind"] or (good_pct and good_q)):
                continue                         # noise (separator bar, stray marks), not an ore row
            ore["cy"] = r["cy"]
            out["ores"].append(ore)
        _fill_row_gaps(out, W, hmed)
    return out


def _fill_row_gaps(out, W, hmed):
    """Ore rows are evenly spaced. A gap of about two rows means a whole row was missed by every
    pass: add an empty row there so it is re-read by the number pass and flagged."""
    ores = out["ores"]
    if len(ores) < 2:
        return
    gaps = [b["cy"] - a["cy"] for a, b in zip(ores, ores[1:])]
    pitch = sorted(gaps)[len(gaps) // 2]
    if pitch < hmed:
        return
    filled = [ores[0]]
    for a, b in zip(ores, ores[1:]):
        n = round((b["cy"] - a["cy"]) / pitch)
        for k in range(1, n):
            cy = a["cy"] + k * (b["cy"] - a["cy"]) / n
            def zb(zone):
                lo, hi = ZONES[zone]
                return (int(lo * W) + 4, int(cy - hmed * 0.75), int((hi - lo) * W) - 8, int(hmed * 1.5))
            filled.append({"pct": {"cands": [], "box": zb("pct")}, "quality": {"cands": [], "box": zb("quality")},
                           "name": {"name": None, "kind": None, "votes": 0, "full": None}, "cy": cy, "missed": True})
        filled.append(b)
    out["ores"] = filled


def _name_votes(row, P, W):
    """Vote the ore name and (ORE)/(RAW) kind over the passes."""
    names, kinds = {}, {}
    for p in P:
        ts = _toks(row, p, "name", W) if W else sorted([w for w in row["w"] if w[5] == p], key=lambda w: w[1])
        k = [x for x in (_is_kind(w[0]) for w in ts) if x]
        for x in k:
            kinds[x] = kinds.get(x, 0) + 1
        txt = " ".join(w[0] for w in ts if _is_kind(w[0]) is None)
        if txt.strip():
            n, sc = _match_ore(txt)
            if n:
                names[n] = names.get(n, 0) + sc
    name = max(names, key=names.get) if names else None
    kind = max(kinds, key=kinds.get) if kinds else None
    return {"name": name, "kind": kind, "votes": round(names.get(name, 0), 2) if name else 0,
            "full": (name if name == "INERT MATERIALS" else f"{name or '?'} ({kind})" if kind else name)}


def decide(lay: dict, extra: dict | None = None) -> dict:
    """Layout + (optional) re-read candidates -> final scan with an `unsure` map.
    extra: {field_key: [raw strings]} from the number re-read pass, keys like 'mass' or ('pct', i)."""
    extra = extra or {}
    unsure: dict[str, str] = {}
    scan = {"rock": None, "mass": None, "res": None, "inst": None, "difficulty": None, "comp_scu": None, "ores": []}
    if lay.get("rock"):
        scan["rock"] = lay["rock"]["full"]
        if not lay["rock"]["name"]:
            unsure["rock"] = "not read"
        elif not lay["rock"]["kind"]:
            unsure["rock"] = "(ORE)/(RAW) not read"
    if lay.get("difficulty"):
        scan["difficulty"] = lay["difficulty"][0]
        if lay["difficulty"][1] < 2:
            unsure["difficulty"] = "only 1 OCR read"
    else:
        unsure["difficulty"] = "not read"
    reason = {"single": "only 1 full OCR read", "conflict": "OCR reads disagree", "missing": "not read",
              "lead": "first digit unclear"}
    for key in ("mass", "res", "inst", "comp_scu"):
        f = lay["fields"].get(key, {"cands": []})
        v, st, ranked, _ = _vote(key, f["cands"] + extra.get(key, []))
        scan[key] = v
        if st != "ok":
            unsure[key] = reason[st] + (f" (maybe {ranked[1]})" if st == "lead" else
                                        f" ({', '.join(ranked[:3])})" if len(ranked) > 1 else "")
    pct_opts, pct_w, pct_status = [], [], []
    for i, o in enumerate(lay["ores"]):
        nm = o["name"]
        row = {"pct": None, "name": nm["full"], "quality": None}
        if o.get("missed"):
            unsure[f"ores[{i}].name"] = "whole row missed by the OCR"
        elif not nm["name"]:
            unsure[f"ores[{i}].name"] = "not read"
        elif nm["name"] != "INERT MATERIALS" and not nm["kind"]:
            unsure[f"ores[{i}].name"] = "(ORE)/(RAW) not read"
        v, st, ranked, w = _vote("pct", o["pct"]["cands"] + extra.get(("pct", i), []))
        row["pct"] = v
        pct_opts.append(ranked); pct_w.append(w); pct_status.append(st)
        if st != "ok":
            unsure[f"ores[{i}].pct"] = reason[st]
        if nm["name"] == "INERT MATERIALS":
            row["quality"] = 0.0                 # inert always shows 0
        else:
            v, st, ranked, _ = _vote("quality", o["quality"]["cands"] + extra.get(("quality", i), []))
            row["quality"] = v
            if st != "ok":
                unsure[f"ores[{i}].quality"] = reason[st] + (f" ({', '.join(ranked[:3])})" if len(ranked) > 1 else "")
        scan["ores"].append(row)
    # consistency: ore % must add up to 100
    ores = scan["ores"]
    if ores:
        combo, doubt = _pct_combo(pct_opts, pct_w)
        if combo:
            def w_of(i, v):
                return max((w for k, w in pct_w[i].items() if abs(float(k) - v) < 1e-9), default=0)
            overridden = {i for i, (o, p) in enumerate(zip(ores, combo))
                          if o["pct"] is not None and abs(o["pct"] - p) > 1e-9 and w_of(i, o["pct"]) > 1.25 * w_of(i, p)}
            if overridden:
                # the sum only works by overruling a clear vote in another row: then it confirms nothing
                doubt |= overridden | {i for i, st in enumerate(pct_status) if st != "ok"}
            for i, (o, p) in enumerate(zip(ores, combo)):
                o["pct"] = p
                if i in doubt:
                    unsure[f"ores[{i}].pct"] = "several readings add up to 100%"
                else:
                    unsure.pop(f"ores[{i}].pct", None)   # the sum decides it
        else:
            miss = [i for i, o in enumerate(ores) if o["pct"] is None]
            if len(miss) == 1 and len(ores) > 1:
                i = miss[0]
                ores[i]["pct"] = round(100 - sum(o["pct"] for o in ores if o["pct"] is not None), 2)
                ores[i]["pct_inferred"] = True
                unsure[f"ores[{i}].pct"] = "not read; inferred so the total is 100% (+-0.05)"
                for j in range(len(ores)):       # without a full sum the others aren't cross-checked
                    rivals = [v for v in pct_w[j] if ores[j]["pct"] is not None and abs(float(v) - ores[j]["pct"]) > 1e-9
                              and not _dropped(v, f"{ores[j]['pct']:.2f}")]
                    if j != i and rivals:
                        unsure.setdefault(f"ores[{j}].pct", "OCR reads disagree and the total can't be checked")
            elif abs(sum(o["pct"] or 0 for o in ores) - 100) > 0.05:
                tot = sum(o["pct"] or 0 for o in ores)
                for i in range(len(ores)):
                    unsure.setdefault(f"ores[{i}].pct", "percentages don't add up to 100")
                if tot < 99.9 and not any(o["pct"] is None for o in ores):
                    unsure["rows"] = f"the ore rows add up to {tot:.2f}% - a row may be missing"
    scan["unsure"] = unsure
    scan["problems"] = problems_of(scan)
    return scan


def problems_of(scan: dict) -> list[str]:
    """Short list of fields to check on the HUD (shown on the card)."""
    probs = []
    if not scan.get("ores") and scan.get("mass") is None:
        return ["layout"]
    for k, short in (("rock", "rock"), ("difficulty", "difficulty"), ("mass", "mass"), ("res", "res"), ("inst", "inst"), ("comp_scu", "comp")):
        if k in scan.get("unsure", {}):
            probs.append(short)
    if "rows" in scan.get("unsure", {}):
        probs.append("rows")
    for part in ("pct", "name", "quality"):
        if any(k.endswith("." + part) for k in scan.get("unsure", {})):
            probs.append(part)
    return probs


def parse_passes(passes: list[list], W: int | None = None) -> dict:
    """Word dumps of several OCR passes -> scan (no image needed; used by the tests)."""
    return decide(layout(passes, W))


def _crop(pim, box, pad=6):
    x, y, w, h = box
    from PIL import ImageOps
    c = pim.crop((max(0, x - pad), max(0, y - pad), x + w + pad, y + h + pad))
    return ImageOps.expand(c, 12, 255 if c.getpixel((0, 0)) > 127 else 0)


def stack(crops, gap=40):
    """Stack crops vertically on white; returns (image, [(y0, y1)] per crop)."""
    from PIL import Image
    W = max(c.width for c in crops) + 20
    H = sum(c.height for c in crops) + gap * (len(crops) + 1)
    bg = crops[0].getpixel((0, 0)) if crops else 255
    out = Image.new("L", (W, H), bg)
    y, spans = gap, []
    for c in crops:
        out.paste(c, (10, y))
        spans.append((y, y + c.height))
        y += c.height + gap
    return out, spans


def assign(words, spans):
    """Words (text, x, y, w, h) -> text per span (by vertical centre)."""
    res = [[] for _ in spans]
    for t, x, y, w, h in words:
        cy = y + h / 2
        for i, (a, b) in enumerate(spans):
            if a - 10 <= cy <= b + 10:
                res[i].append((x, t))
                break
    return ["".join(t for _, t in sorted(r)) for r in res]


GLYPH_UNITS = {"1": 0.65, ".": 0.45, "%": 1.3}      # width of HUD glyphs relative to a digit (measured on the HUD font)


def _ink_width(pim, box, zone, W):
    np = _np()
    x, y, w, h = box
    a, b = ZONES[zone]
    arr = np.asarray(pim)[max(0, y - 4):y + h + 4, int(a * W):int(b * W)] < 128
    cols = np.nonzero(arr.sum(0) > 1)[0]
    return int(cols[-1] - cols[0] + 1) if len(cols) else 0


def width_check(scan: dict, lay: dict, pim, W: int) -> None:
    """Thin glyphs (mostly a leading '1') get lost by OCR in *every* pass, so voting can't see it.
    Cross-check each number against the width of the ink actually in its box: the digit width is
    estimated from all fields of this panel (median), and a reading that is clearly too short
    (or too long) for its ink is flagged in scan["unsure"]."""
    items = []   # (unsure key, zone, box, text as shown on the HUD)
    def txt(v, dec):
        return None if v is None else (f"{v:.{dec}f}" if dec else str(int(v)))
    for key, dec, pct in (("mass", 0, False), ("res", 0, True), ("inst", 2, False), ("comp_scu", 2, False)):
        if key in lay["fields"] and scan.get(key) is not None:
            items.append((key, "value", lay["fields"][key]["box"], txt(scan[key], dec) + ("%" if pct else "")))
    for i, (o, lo) in enumerate(zip(scan["ores"], lay["ores"])):
        if o["pct"] is not None and not o.get("pct_inferred"):
            items.append((f"ores[{i}].pct", "pct", lo["pct"]["box"], txt(o["pct"], 2) + "%"))
        if o["quality"] is not None:
            items.append((f"ores[{i}].quality", "quality", lo["quality"]["box"], txt(o["quality"], 0)))
    meas = []
    for key, zone, box, t in items:
        units = sum(GLYPH_UNITS.get(c, 1.0) for c in t)
        ink = _ink_width(pim, box, zone, W)
        if ink and units:
            meas.append((key, t, units, ink))
    if len(meas) < 4:
        return
    ratios = sorted(ink / units for _, _, units, ink in meas)
    adv = ratios[len(ratios) // 2]                       # one digit's width in this image
    for key, t, units, ink in meas:
        extra = ink / adv - units
        if extra > 0.45:
            scan["unsure"].setdefault(key, "the ink is wider than the reading - a digit may be missing"
                                      + (f" (maybe 1{t})" if 0.45 < extra < 0.9 else ""))
        elif extra < -0.8:
            scan["unsure"].setdefault(key, "the reading is longer than the ink - a digit may be extra")
    scan["problems"] = problems_of(scan)


# where MASS / RES / INST / COMP values sit in the RESULTS panel (fractions of the 212x292 panel) - used
# when the OCR saw the label row but not the value (Windows OCR often skips '49%')
VALUE_BOXES = {"mass": (0.47, 0.185, 0.30, 0.075), "res": (0.47, 0.257, 0.30, 0.075),
               "inst": (0.47, 0.329, 0.30, 0.075), "comp_scu": (0.60, 0.52, 0.185, 0.075)}


def number_fields(lay: dict, img, scale: int) -> list:
    """(key, kind, box at `scale`) of every number to re-read."""
    fields = []
    for key in ("mass", "res", "inst", "comp_scu"):
        if key in lay["fields"]:
            fields.append((key, key, lay["fields"][key]["box"]))
        else:
            fx, fy, fw, fh = VALUE_BOXES[key]
            W, H = img.width * scale, img.height * scale
            fields.append((key, key, (int(fx * W), int(fy * H), int(fw * W), int(fh * H))))
    for i, o in enumerate(lay["ores"]):
        fields.append((("pct", i), "pct", o["pct"]["box"]))
        if o["name"]["name"] != "INERT MATERIALS":
            fields.append((("quality", i), "quality", o["quality"]["box"]))
    return fields


GRAY_VARIANTS = [(5, 1.6), (6, 1.0), (6, 1.6), (4, 1.6), (8, 1.6)]     # (upscale, gamma) - tuned with Windows OCR


def gray_variants_for(engine, cfg: dict) -> bool:
    g = cfg.get("gray_numbers", "auto")
    return bool(g) if g != "auto" else getattr(engine, "name", "") == "windows"


def gray_crop(img, box, scale: int, up: int, gamma: float, strip_pct: bool = False, soft=None):
    """Number box (at `scale`) -> dark-on-light grey crop of the original colours, upscaled `up` x (smooth,
    not binarized). strip_pct: cut off the trailing '%' glyph (about 0.85 x the text height wide)."""
    from PIL import Image, ImageOps
    np = _np()
    x, y, w, h = (v / scale for v in box)
    pad = 2
    c = img.crop((max(0, int(x - pad)), max(0, int(y - pad)), min(img.width, int(x + w + pad + 1)), min(img.height, int(y + h + pad + 1))))
    if soft is not None:            # bright background: grey from the hue map (the blue channel is all sand)
        v = np.clip(hud_soft(c, soft) / (3 * soft[3]), 0, 1) * 255
    else:
        v = np.asarray(c.convert("RGB")).astype(np.float32)[:, :, 2]
    if strip_pct and v.size:
        ink = v > max(110.0, float(v.max()) * 0.55)
        cols, rows = np.nonzero(ink.sum(0))[0], np.nonzero(ink.sum(1))[0]
        if len(cols) and len(rows):
            th = rows[-1] - rows[0] + 1
            cut = int(cols[-1] - 0.85 * th)
            if cut > cols[0] + 0.4 * th:
                v = v[:, :cut]
    lo, hi = float(v.min()) if v.size else 0, float(v.max()) if v.size else 1
    v = np.clip((v - lo) / max(1.0, hi - lo), 0, 1) ** gamma
    g = Image.fromarray((255 - v * 255).astype(np.uint8))
    g = g.resize((max(1, g.width * up), max(1, g.height * up)), Image.LANCZOS)
    return ImageOps.expand(g, 12, 255)


def number_variants(cfg: dict, scale: int) -> list:
    variants = [(scale, t, b, False) for t in cfg.get("number_thresholds", [130, 150, 170, 190]) for b in (0.0, 0.35)]
    for s2 in cfg.get("number_upscales", [2, 3]):
        if s2 != scale:
            variants += [(s2, t, 0.35, False) for t in (150, 175)]
    variants += [(scale, 160, 0.35, True)]
    return variants


_OPMODES = {0: None, 1: "INACTIVE", 2: "FLIGHT", 3: "COMBAT", 4: "TURRET", 5: "MISSILE", 6: "SCANNING",
            7: "MINING", 8: "QUANTUM_NAVIGATION", 9: "REFUEL", 11: "SALVAGE"}


def menu_or_not_ingame(state: dict) -> bool:
    """True when 5.0 telemetry reports a menu open or game state outside IN_GAME (pause screen grabs)."""
    if not isinstance(state, dict) or not state:
        return False
    for k in ("game.menu_open", "game.menuOpen"):
        if state.get(k) is True:
            return True
    st = state.get("game.state")
    if st is not None and st != "":
        if isinstance(st, (int, float)) and not isinstance(st, bool):
            return int(st) != 3  # GAME_STATE_IN_GAME = 3
        s = str(st).upper().replace("GAME_STATE_", "")
        if s and s != "UNSPECIFIED":
            return s != "IN_GAME"
    return False


def operator_mode_of(state: dict):
    """Flat telemetry state -> operator mode name (proto snake_case or JSON camelCase keys, enum name or number)."""
    v = None
    for k in ("actor.state.operator_mode", "actor.state.operatorMode"):
        if k in state:
            v = state[k]
            break
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return _OPMODES.get(int(v))
    s = str(v).upper().replace("ACTOR_OPERATOR_MODE_", "")
    return None if s in ("", "UNSPECIFIED") else s


def scan_good_enough(scan) -> bool:
    """True when a parse is complete enough to stop further (expensive) OCR preps."""
    if not isinstance(scan, dict):
        return False
    if not mass_ok(scan.get("mass"), scan.get("ocr") or ""):
        return False
    return scan.get("res") is not None or bool(scan.get("rock") and scan.get("ores"))


async def read_panel(engine, img, cfg: dict, debug_dir: Path | None = None) -> dict:
    """Read one RESULTS-panel crop -> parsed scan.

    Primary path: the numpy+Pillow glyph matcher (fast, no extra install). Windows OCR
    is only used to fill a blank rock/composition name, or as a fallback if glyphs miss
    mass and resistance.

    Older path (fallback): several OCR preps, line/strip parse, layout vote."""
    # --- glyph matcher (primary) ---
    gscan = None
    try:
        import hudocr5
        gscan = hudocr5.read_results(img)
    except Exception:
        gscan = None
    if isinstance(gscan, dict) and (gscan.get("mass") is not None or gscan.get("res") is not None):
        gscan.setdefault("unsure", {})
        gscan.setdefault("source", "results")
        _gp = [o.get("pct") for o in gscan.get("ores") or []]
        gscan["_ores_add_up"] = bool(_gp) and None not in _gp and abs(sum(_gp) - 100) <= 1.5
        need_names = not gscan.get("rock") or not gscan.get("ores")
        if need_names and engine is not None and color_ocr_on(engine, cfg):
            try:
                ref_h = cfg.get("region_ref", {}).get("h", 292)
                k = int(cfg.get("upscale", 4)) * ref_h / max(1, img.height)
                scale = max(3, min(8, round(k)))
                words = await engine.words(color_prep(img, scale))
                alt = parse_results_lines([words_to_lines(words)] if words else [])
                if not gscan.get("rock") and alt.get("rock"):
                    gscan["rock"] = alt["rock"]
                    gscan.setdefault("conf", {})["rock"] = "ocr"
                if not gscan.get("ores") and alt.get("ores"):
                    gscan["ores"] = alt["ores"]
                extra = words_as_text(words, 400) if words else ""
                if extra:
                    gscan["ocr"] = ((gscan.get("ocr") or "") + " | " + extra).strip(" |")
            except Exception:
                pass
        if scan_good_enough(gscan) and gscan.get("_ores_add_up"):
            gscan.pop("_ores_add_up", None)
            return gscan
        # glyphs misread rows / names (composition doesn't add up): let the OCR passes read it too

    ref_h = cfg.get("region_ref", {}).get("h", 292)
    k = int(cfg.get("upscale", 4)) * ref_h / max(1, img.height)       # text the same size at any resolution
    scale = max(3, min(8, round(k)))
    passes = []
    bright = bright_background(img)
    specs = bright_specs(img) if bright else cfg.get("thresholds", [170, 145, 195])
    if color_ocr_on(engine, cfg):
        # cheapest first: colour (Windows sees this cyan HUD here), then sharp, then soft; stop early
        preps = (("color", color_prep(img, scale)), ("sharp", sharp_prep(img, scale)),
                 ("soft", soft_prep(img, scale)))
        for name, pim in preps:
            words = await engine.words(pim)
            passes.append(words)
            if debug_dir:
                debug_dir.mkdir(parents=True, exist_ok=True)
                pim.save(debug_dir / f"prep_{name}.png")
                (debug_dir / f"words_{name}.txt").write_text("\n".join(map(str, words)), encoding="utf-8")
            alt_early = parse_results_lines([words_to_lines(words)] if words else [])
            if scan_good_enough(alt_early):
                alt_early["source"] = "results"
                alt_early["ocr"] = words_as_text(words, 400) or alt_early.get("ocr") or ""
                alt_early.setdefault("unsure", {})["layout"] = f"early exit after {name} OCR"
                return alt_early
    for thr in specs:
        pim = prep(img, thr, scale)
        words = await engine.words(pim)
        passes.append(words)
        if debug_dir:
            debug_dir.mkdir(parents=True, exist_ok=True)
            pim.save(debug_dir / f"prep_{spec_name(thr)}.png")
            (debug_dir / f"words_{spec_name(thr)}.txt").write_text("\n".join(map(str, words)), encoding="utf-8")
    lay = layout(passes, img.width * scale)
    line_passes = [words_to_lines(ws) for ws in passes if ws]
    alt = parse_results_lines(line_passes)
    best_ocr = max((words_as_text(ws, 400) for ws in passes if ws), key=len, default="") or alt.get("ocr") or ""
    if not lay["fields"] and not lay["ores"]:
        if alt.get("mass") is not None or alt.get("ores"):
            alt["source"] = "results"
            alt["ocr"] = best_ocr or alt.get("ocr") or ""
            alt.setdefault("unsure", {})["layout"] = "parsed from OCR lines (word boxes did not layout)"
            return alt
        try:
            strip_lines = []
            makers = (color_prep, soft_prep, sharp_prep) if color_ocr_on(engine, cfg) else (lambda im, sc: prep(im, 170, sc),)
            for y0, y1, strip in iter_row_strips(img):
                texts = []
                for make in makers:
                    try:
                        ls = await engine.lines(make(strip, 3))
                    except Exception:
                        ls = []
                    if ls:
                        texts.append(" ".join(ls))
                if texts:
                    strip_lines.append(max(texts, key=len))
            strip_alt = parse_results_lines([strip_lines]) if strip_lines else {}
            if strip_alt.get("mass") is not None or strip_alt.get("ores"):
                strip_alt["source"] = "results"
                strip_alt["ocr"] = best_ocr or strip_alt.get("ocr") or ""
                strip_alt.setdefault("unsure", {})["layout"] = "parsed from per-row OCR strips"
                return strip_alt
        except Exception as e:
            log.debug("row-strip OCR failed: %s", e)
        return {"rock": alt.get("rock"), "ores": [], "problems": ["layout"], "unsure": {}, "ocr": best_ocr}
    fields = number_fields(lay, img, scale)
    extra = {f[0]: [] for f in fields}
    variants = number_variants(cfg, scale)
    if bright:          # same upscales, the hue masks instead of blue thresholds
        variants = [(s2, sp, b, inv) for sp in specs for (s2, b, inv) in {(v[0], v[2], v[3]) for v in variants if not v[3]}]
    for s2, thr, blur, inv in variants:
        pim = prep(img, thr, s2, blur, invert=inv)
        f = s2 / scale
        crops = [_crop(pim, tuple(int(round(v * f)) for v in box), pad=max(3, int(6 * f))) for _, _, box in fields]
        texts = await engine.numbers(crops)
        for (key, _, _), t in zip(fields, texts):
            if t:
                extra[key].append(t)
    if gray_variants_for(engine, cfg):
        # Windows OCR reads these small HUD digits much better from a smooth grey upscale than from a
        # binarized one, and it drops a whole word ending in '%' ('49%' -> nothing): cut the '%' off and
        # put it back after the read
        for gsc, gamma in cfg.get("gray_variants", GRAY_VARIANTS):
            crops = [gray_crop(img, box, scale, gsc, gamma, strip_pct=kind in ("pct", "res"),
                               soft=specs[0] if bright else None) for _, kind, box in fields]
            texts = await engine.numbers(crops)
            for (key, kind, _), t in zip(fields, texts):
                t = (t or "").strip()
                if t and kind in ("pct", "res") and "%" not in t:
                    t += "%"
                if t:
                    extra[key].append(t)
    scan = decide(lay, extra)
    try:
        width_check(scan, lay, prep(img, specs[0] if bright else 170, scale), img.width * scale)
    except Exception as e:      # a check, never a reason to drop the scan
        log.debug("width check failed: %s", e)
    scan = merge_scan(scan, alt)
    if best_ocr:
        scan["ocr"] = scan.get("ocr") or best_ocr
    ocr_all = scan.get("ocr") or best_ocr or alt.get("ocr") or ""
    if scan.get("mass") is not None and not mass_ok(scan.get("mass"), ocr_all):
        if alt.get("mass") is not None and mass_ok(alt.get("mass"), ocr_all):
            scan["mass"] = alt["mass"]
            scan.setdefault("from_lines", []).append("mass")
        else:
            (scan.setdefault("unsure", {})).setdefault("mass", "rejected implausible mass")
            scan["mass"] = None
    if bright:
        scan["bright"] = True
    if debug_dir:
        (debug_dir / "number_candidates.json").write_text(json.dumps({str(k): v for k, v in extra.items()}, indent=1))
    return scan


# --------------------------------------------------------------------------- finding the panels (head tracking)
# Where label words sit inside each panel, in 2560x1440 pixels from the panel's top-left corner
# (measured on dev/samples/mining-scan-2560x1440.jpg and live-fracture-tungsten-2560x1440.png).
PANEL_WORDS = {
    "results": {"RESULTS": (16, 12), "MASS": (12, 62), "RES": (12, 83), "INST": (12, 104), "COMP": (12, 158)},
    "info": {"INFO": (73, 33), "PARTS": (196, 30), "CARGO": (342, 56), "FACTION": (319, 88), "NAME": (323, 129),
             "SCANNING": (196, 266)},
}
PANEL_SIZE = {"results": (212, 292), "info": (580, 320)}
PANEL_PAD = {"results": 0, "info": 30}


def _label(word: str) -> str | None:
    w = re.sub(r"[^A-Z]", "", word.upper())
    if len(w) < 3:
        return None
    for keys in PANEL_WORDS.values():
        if w in keys:
            return w
    long = [k for keys in PANEL_WORDS.values() for k in keys if len(k) >= 6]
    m = difflib.get_close_matches(w, long, n=1, cutoff=0.8)
    return m[0] if m else None


def panels_from_words(words, W: int, H: int, origin=(0, 0)) -> dict:
    """OCR words (text, x, y, w, h) of a screen area -> {"results": (x, y, w, h) | None, "info": ... | None}.
    Every label word votes for where its panel's corner is; a panel counts if enough labels agree
    (RESULTS alone, or 2 of the others)."""
    s = H / 1440
    votes = {k: [] for k in PANEL_WORDS}
    for t, x, y, w, h, *_ in words:
        lab = _label(t)
        if not lab:
            continue
        for panel, keys in PANEL_WORDS.items():
            if lab in keys:
                dx, dy = keys[lab]
                votes[panel].append((origin[0] + x - dx * s, origin[1] + y - dy * s, lab))
    # the RESULTS ore rows: a column of '6.56%'-like words 16-17 px apart (2560x1440), the first one
    # 199 px below the panel's top - an anchor when the labels are unreadable (bright sand)
    pw = sorted((x, y) for t, x, y, w, h, *_ in words if re.fullmatch(r"\d{1,2}[.,]\d{2}[%xX]?", str(t).strip()))
    used = set()
    for k, (x, y) in enumerate(pw):
        if k in used:
            continue
        col = [(xx, yy) for xx, yy in pw if abs(xx - x) <= 8 * s]
        ys = sorted(yy for _, yy in col)
        steps = [b - a for a, b in zip(ys, ys[1:])]
        if len(col) >= 3 and all(13 * s <= d <= 20 * s or 26 * s <= d <= 40 * s for d in steps):
            used.update(i for i, p in enumerate(pw) if p in col)
            votes["results"].append((origin[0] + min(xx for xx, _ in col) - 13 * s, origin[1] + ys[0] - 199 * s, "ROWS"))
    out = {}
    tol = 60 * s
    for panel, vs in votes.items():
        best = None
        for ox, oy, _ in vs:
            near = [v for v in vs if abs(v[0] - ox) <= tol and abs(v[1] - oy) <= tol]
            labs = {v[2] for v in near}
            ok = ("RESULTS" in labs) or len(labs) >= 2
            if ok and (best is None or len(labs) > len(best[1])):
                best = (near, labs)
        if not best:
            out[panel] = None
            continue
        near = best[0]
        lead = [v for v in near if v[2] == "RESULTS"] or near            # the header is the best anchor
        xs, ys = sorted(v[0] for v in lead), sorted(v[1] for v in lead)
        ox, oy = xs[len(xs) // 2], ys[len(ys) // 2]
        pw, ph = PANEL_SIZE[panel]
        pad = PANEL_PAD[panel] * s
        x0, y0 = max(0, int(round(ox - pad))), max(0, int(round(oy - pad)))
        out[panel] = (x0, y0, min(W - x0, int(round(pw * s + 2 * pad))), min(H - y0, int(round(ph * s + 2 * pad))))
        out[panel + "_labels"] = sorted(best[1])
    return out


def spooner_prep(rgb_img, ch: int = 0, scale: float = 2.0, screen_h: int | None = None):
    """Spooner Systems' SCAN RESULTS title prep (RockReader.Title): one colour channel (red: the title is
    orange/tan; green: 5.0 draws Argo's title green), minus a wide local blur, divided by how far it could
    stand out, cut at 0.38 -> black text on white. Bright rock / sky behind the panel drops out because only
    what is brighter than its own surroundings survives."""
    from PIL import Image, ImageFilter
    np = _np()
    y = np.asarray(rgb_img.convert("RGB")).astype(np.float32)[:, :, ch]
    h = screen_h or rgb_img.height
    rad = max(6, h // 70)
    bg = np.asarray(Image.fromarray(y.astype(np.uint8)).filter(ImageFilter.BoxBlur(rad))).astype(np.float32)
    d = (y - bg) / np.maximum(40.0, 255.0 - bg)
    o = Image.fromarray(np.where(d > 0.38, 0, 255).astype(np.uint8))
    if scale != 1:
        o = o.resize((max(1, int(o.width * scale)), max(1, int(o.height * scale))), Image.BICUBIC)
    return o.convert("RGB")


def _spooner_title(t: str) -> bool:
    """'RESULTS' as OCR reads it, incl. the Golem's letter-spaced title ('RESU}', 'RES**S')."""
    w = re.sub(r"[^A-Z]", "", str(t).upper())
    if len(w) < 4 or w.startswith("RESI"):
        return False
    if w.startswith("RESU") or w.startswith("SCANRES"):
        return True
    return bool(difflib.get_close_matches(w, ["RESULTS", "SCANRESULTS"], n=1, cutoff=0.75))


async def spooner_find_results(engine, frame, cfg: dict):
    """Find the RESULTS panel by its title the way Spooner does: search the right-hand HUD zone
    (x 0.40-1.0, y 0.12-0.97 of the screen: Golem y~450-800 and Prospector/Hyun y~530-890 at 1440p),
    red channel first then green, and anchor the panel on the title.
    -> (x, y, w, h) or None."""
    W, H = frame.size
    a = cfg.get("search_area", [0.40, 0.12, 1.0, 0.97])
    box = (int(a[0] * W), int(a[1] * H), int(a[2] * W), int(a[3] * H))
    crop = frame.crop(box)
    s = H / 1440.0
    scale = 2.0
    for ch in (0, 1, 2):
        try:
            words = await engine.words(spooner_prep(crop, ch, scale, H), sparse=True)
        except Exception as e:
            log.debug("spooner title prep failed: %s", e)
            continue
        for t, x, y, w, h, *_ in words:
            if not _spooner_title(t):
                continue
            x, y, w, h = x / scale, y / scale, w / scale, h / scale
            tx, ty = box[0] + x, box[1] + y
            # title -> panel: RESULTS sits 16 px right and 12 px below the panel corner (1440p)
            px0 = tx - 16 * s
            py0 = ty - 12 * s
            pw, ph = PANEL_SIZE["results"]
            x0, y0 = max(0, int(round(px0 - 8 * s))), max(0, int(round(py0 - 6 * s)))
            return (x0, y0, min(W - x0, int(round((pw + 24) * s))), min(H - y0, int(round((ph + 12) * s))))
    return None


async def find_panels(engine, frame, cfg: dict) -> dict:
    """Search the screen (signature.search_area) for the RESULTS and target INFO panels by their labels."""
    W, H = frame.size
    a = cfg.get("search_area", [0.40, 0.12, 1.0, 0.97])
    box = (int(a[0] * W), int(a[1] * H), int(a[2] * W), int(a[3] * H))
    crop = frame.crop(box)
    words = []
    if color_ocr_on(engine, cfg):
        # binary masks on the cyan HUD are empty for Windows OCR; colour/soft finds RESULTS + MASS
        cw, _ = await color_words(engine, crop, 2, cfg)
        words += cw
    for thr in (190, 150, 110):
        words += await engine.words(prep(crop, thr, 1, blur=0.3), sparse=True)
    found = panels_from_words(words, W, H, origin=box[:2])
    if not found.get("results") and cfg.get("spooner_title", True):
        # Spooner Systems' title prep finds 'SCAN RESULTS' on bright sunlit rock where the plain
        # masks read nothing (and bright_background() can say 'not bright' on a mixed frame)
        sp = await spooner_find_results(engine, frame, cfg)
        if sp:
            found["results"] = sp
            found["results_labels"] = ["RESULTS"]
            found["via"] = "spooner-title"
            return found
    bs = cfg.get("bright_search", "auto")      # auto: Tesseract only - Windows OCR read nothing from these masks (tested)
    bs = getattr(engine, "name", "") != "windows" if bs == "auto" else bool(bs)
    if not (found.get("results") or found.get("info")) and bs and bright_background(crop):
        # sunlit sand/snow: the labels only show in the hue masks (searched at 2x: thin text)
        # OCR'd in overlapping tiles: a whole noisy screen makes Windows OCR give up
        tile, ov = int(cfg.get("bright_tile", 600)), 90
        for thr in bright_specs(crop, "search"):
            pim = prep(crop, thr, 2, blur=0.3)
            for ty in range(0, max(1, crop.height - ov), tile - ov):
                for tx in range(0, max(1, crop.width - ov), tile - ov):
                    t_img = pim.crop((2 * tx, 2 * ty, 2 * min(crop.width, tx + tile), 2 * min(crop.height, ty + tile)))
                    ws = await engine.words(t_img, sparse=True)
                    words += [(t, tx + x / 2, ty + y / 2, w / 2, h / 2) for t, x, y, w, h, *_ in ws]
        found = panels_from_words(words, W, H, origin=box[:2])
        found["bright"] = True
    return found


def deskew_angle(img, lo: float = -12, hi: float = 12, step: float = 0.5) -> float:
    """Head tracking tilts the HUD panels; the angle (degrees, PIL rotate) that makes the text rows level."""
    from PIL import Image
    np = _np()
    a = ink_mask(img)
    if a.mean() < 0.002:
        return 0.0
    base = Image.fromarray((a * 255).astype(np.uint8))
    best, ang = -1.0, 0.0
    for t in np.arange(lo, hi + 1e-6, step):
        r = np.asarray(base.rotate(float(t), resample=Image.NEAREST)) > 0
        rows = r.sum(1).astype(float)
        v = float(((rows[1:] - rows[:-1]) ** 2).sum())
        if v > best:
            best, ang = v, float(t)
    return ang


_PCT = re.compile(r"(\d{1,3})\s?[.,]\s?(\d{2})\s*[%xX*]?")


def _pct_of(line: str):
    """'[30.08%]' -> 30.08; a '[' read as '1' ('130.08x') is dropped. -> (value, start index) or (None, -1)."""
    ms = list(_PCT.finditer(line))
    if not ms:
        return None, -1
    m = ms[-1]
    ip, fp = m.group(1), m.group(2)
    v = float(f"{ip}.{fp}")
    if v > 100 and ip.startswith("1"):
        v = float(f"{ip[1:]}.{fp}")
    return (v if 0 < v <= 100 else None), m.start()


def _ore_in(text: str):
    """Best ore name in the tail of a line ('COMPOSITION(2) TUNGSTEN (ORE)' -> 'TUNGSTEN (ORE)'), or None."""
    toks = text.split()
    best, score = None, 0.0
    for i in range(len(toks)):
        tail = " ".join(toks[i:])
        core = re.sub(r"[\(\[\{][^\)\]\}]*[\)\]\}]?\s*$", "", tail).strip() or tail     # without '(ORE)'
        name, sc = _match_ore(core)
        if name and sc > score and len(_letters(core).replace(" ", "")) >= max(3, len(name.replace(" ", "")) * 0.6):
            best, score = name, sc
    if not best:
        return None, 0.0
    if best != "INERT MATERIALS":
        U = text.upper()
        if "RAW" in U:
            best += " (RAW)"
        elif re.search(r"[\(\[\{L C]\s*[O0Q]R[E3]|[O0]R[E3]\s*[\)\]\}]", U):
            best += " (ORE)"
    return best, score


def parse_info_lines(passes: list[list[str]]) -> dict:
    """Text lines of the target INFO panel, from several OCR passes -> partial scan (what is visible).
    Composition rows: 'COMPOSITION[3] INERT MATERIALS [30.08%]'; NAME row: 'TUNGSTEN (ORE)';
    MASS / RESISTANCE / INSTABILITY rows when the list is scrolled to them. Votes over the passes."""
    from collections import Counter, defaultdict
    pcts: dict[str, Counter] = defaultdict(Counter)
    order: dict[str, float] = {}
    names, mass, res, inst = Counter(), Counter(), Counter(), Counter()
    for lines in passes:
        n = max(1, len(lines))
        for i, line in enumerate(lines):
            U = line.upper()
            if "TRANSFER" in U or "POWER" in U:          # 'POWER TRANSFER RESIST 0.07' is not the rock's resistance
                continue
            m = re.search(r"MASS\W{0,3}([\d][\d,. ]{1,9})", U)
            if m:
                v = re.sub(r"[^\d]", "", m.group(1).split(".")[0])
                if v:
                    mass[int(v)] += 1
                continue
            m = re.search(r"RESIST\w*\W{0,3}(\d{1,3}(?:[.,]\d+)?)\s*%", U)
            if m:
                res[float(m.group(1).replace(",", "."))] += 1
                continue
            m = re.search(r"INSTAB\w*\W{0,3}(\d{1,4}(?:[.,]\d+)?)", U)
            if m:
                inst[float(m.group(1).replace(",", "."))] += 1
                continue
            v, at = _pct_of(line)
            if v is not None:
                name, _ = _ore_in(line[:at])
                if name:
                    pcts[name][v] += 1
                    order[name] = min(order.get(name, 9), i / n)
                continue
            name, sc = _ore_in(line)
            if name and sc >= 0.75 and "(" in name:            # the NAME row: 'TUNGSTEN (ORE)'
                names[name] += 1
    for key in list(pcts):          # 'TUNGSTEN' read without its '(ORE)' -> the same row as 'TUNGSTEN (ORE)'
        if "(" in key or key == "INERT MATERIALS":
            continue
        full = next((k for k in list(pcts) + list(names) if k.startswith(key + " (")), None)
        if full:
            pcts[full].update(pcts.pop(key))
            order[full] = min(order.get(full, 9), order.pop(key))
    ores, unsure = [], {}
    for name in sorted(pcts, key=lambda k: order[k]):
        (v, nv), *rest = pcts[name].most_common()
        i = len(ores)
        ores.append({"name": name, "pct": v, "quality": None})
        if nv < 2 or (rest and rest[0][1] >= nv):
            unsure[f"ores[{i}].pct"] = "read only once / OCR disagreed: " + ", ".join(f"{p:g}%" for p in pcts[name])
    def pick(c: Counter, key):
        if not c:
            return None
        (v, nv), *rest = c.most_common()
        if nv < 2 or (rest and rest[0][1] >= nv):
            unsure[key] = "read only once / OCR disagreed"
        return v
    scan = {"source": "info", "partial": True, "rock": names.most_common(1)[0][0] if names else (ores and next(
            (o["name"] for o in ores if o["name"] != "INERT MATERIALS"), None)) or None,
            "mass": pick(mass, "mass"), "res": pick(res, "res"), "inst": pick(inst, "inst"), "comp_scu": None,
            "difficulty": None, "ores": ores, "unsure": unsure}
    scan["pct_seen"] = round(sum(o["pct"] or 0 for o in ores), 2)
    scan["problems"] = [k.split(".")[0] if "." in k else k for k in unsure]
    return scan


INFO_PASSES = [(190, 2), (190, 3), (170, 2), (170, 3)]
INFO_ROW_VARIANTS = [("gray", 2, 1.6), ("gray", 3, 1.0), ("bin", 3, 190)]     # tuned with Windows OCR
INFO_DIGIT_VARIANTS = [(4, 1.6), (5, 1.6), (6, 1.0), (8, 1.6)]


def info_bands(lvl) -> list:
    """Text rows of a levelled INFO panel: (y0, y1) runs of rows with bright text (measured right of the
    rock that often fills the panel's left side)."""
    np = _np()
    prof = ink_mask(lvl)[:, int(0.3 * lvl.width):].sum(1)
    if not prof.size or prof.max() == 0:
        return []
    on = prof > max(6, 0.12 * prof.max())
    out, y, n = [], 0, len(on)
    while y < n:
        if on[y]:
            y0 = y
            while y < n and (on[y] or on[min(n - 1, y + 1)] or on[min(n - 1, y + 2)]):
                y += 1
            if y - y0 >= 5:
                out.append((y0, y))
        y += 1
    return out


def split_bracket_pct(band):
    """A row crop ending in '[ 30.08% ]' -> (x where that starts, (x0, x1) of just the digits) or None.
    Windows OCR drops a word ending in '%' on small text, so the digits are read on their own."""
    np = _np()
    ink = ink_mask(band)
    rows = np.nonzero(ink.sum(1))[0]
    if not len(rows):
        return None
    h = max(4, rows[-1] - rows[0] + 1 - 2)
    cols = ink.sum(0) > 0
    runs, x = [], 0                        # glyph runs separated by >= 2 empty columns
    while x < len(cols):
        if cols[x]:
            x0 = x
            while x < len(cols) and (cols[x] or (x + 1 < len(cols) and cols[x + 1])):
                x += 1
            runs.append([x0, x])
        x += 1
    if len(runs) < 3:
        return None
    word_gap = 0.55 * h
    words, cur = [], [runs[0]]             # runs -> words (split at wide gaps)
    for r in runs[1:]:
        if r[0] - cur[-1][1] >= word_gap:
            words.append(cur)
            cur = []
        cur.append(r)
    words.append(cur)
    for last in reversed(words[1:]):       # rightmost word shaped '[' digits '%' ']' (HUD marks may follow)
        if len(last) < 3:
            continue
        first_w, end_w = last[0][1] - last[0][0], last[-1][1] - last[-1][0]
        if first_w > 0.6 * h or end_w > 0.6 * h:
            continue
        x0, x1 = last[1][0], last[-2][1] - int(0.75 * h)      # the digits: between '[' and '%'
        if x1 - x0 >= h:
            return last[0][0], (x0, x1)
    return None


def _gray_up(c, up: int, gamma: float, pad: int = 20, soft=None):
    from PIL import Image, ImageOps
    np = _np()
    if soft is not None:
        v = np.clip(hud_soft(c, soft) / (3 * soft[3]), 0, 1) * 255
    else:
        v = np.asarray(c.convert("RGB")).astype(np.float32)[:, :, 2]
    lo, hi = (float(v.min()), float(v.max())) if v.size else (0.0, 1.0)
    v = np.clip((v - lo) / max(1.0, hi - lo), 0, 1) ** gamma
    g = Image.fromarray((255 - v * 255).astype(np.uint8))
    return ImageOps.expand(g.resize((max(1, g.width * up), max(1, g.height * up)), Image.LANCZOS), pad, 255)


async def info_row_passes(engine, lvl, cfg: dict) -> list:
    """Windows OCR path: read the INFO panel row by row (grey upscale + binarized), with each
    '[ 30.08% ]' read as bare digits and the '%' put back -> extra passes of text lines."""
    from PIL import ImageOps
    W = lvl.width
    rows = []
    for y0, y1 in info_bands(lvl):
        c = lvl.crop((int(0.12 * W), max(0, y0 - 4), W, min(lvl.height, y1 + 4)))
        rows.append((c, split_bracket_pct(c)))
    from collections import Counter
    variants = cfg.get("info_row_variants", INFO_ROW_VARIANTS)

    bright = bright_background(lvl)
    spec = bright_specs(lvl)[0] if bright else None

    def render(c, kind, up, g):
        if kind == "gray":
            return _gray_up(c, up, g, soft=spec)
        return ImageOps.expand(prep(c, spec or int(g), up), 20, 255)

    table = []                  # per row: (texts per variant, voted digits, their vote count)
    for c, sp in rows:
        left_c = c.crop((0, 0, max(1, sp[0] - 2), c.height)) if sp else c
        texts = [" ".join(await engine.lines(render(left_c, *v))) for v in variants]
        num, n = None, 0
        if sp:
            x0, x1 = sp[1]
            dc = c.crop((max(0, x0 - 1), 0, x1 + 3, c.height))
            nums = Counter()
            for up, g in cfg.get("info_digit_variants", INFO_DIGIT_VARIANTS):
                t = re.sub(r"[^\d.]", "", "".join(await engine.lines(_gray_up(dc, up, g, soft=spec))))
                if re.fullmatch(r"\d{1,3}\.\d{2}", t):
                    nums[t] += 1
            if nums:
                num, n = nums.most_common(1)[0]
            named = [t for t in texts if _ore_in(t)[0]]
            texts = [t if _ore_in(t)[0] or not named else named[0] for t in texts]    # borrow the name if a pass missed it
        table.append((texts, num, n))
    passes = []
    for i in range(len(variants)):
        lines = []
        for texts, num, n in table:
            # the digits count once per agreeing read (not once per pass), so a lone read stays flagged
            lines.append(f"{texts[i]} [{num}%]" if num and i < n else texts[i])
        passes.append(lines)
    return passes


def info_rows_for(engine, cfg: dict) -> bool:
    g = cfg.get("info_rows", "auto")
    return bool(g) if g != "auto" else getattr(engine, "name", "") == "windows"


async def read_info(engine, img, cfg: dict, debug_dir: Path | None = None) -> dict:
    """OCR the target INFO panel crop (level it first) -> partial scan."""
    ang = deskew_angle(img)
    lvl = img.rotate(ang, resample=3, expand=True) if abs(ang) >= 0.75 else img
    k = 220 / max(1, lvl.height)        # text ~ the same size at any resolution
    passes = []
    bright = bright_background(lvl)
    info_passes = cfg.get("info_passes", INFO_PASSES)
    if bright:
        info_passes = [(sp, sc) for sp in bright_specs(lvl)[:2] for sc in (2, 3)]
    for thr, sc in info_passes:
        f = max(1, round(sc * max(1.0, k * 1.45)))
        f = max(1, min(f, int(2500 // max(lvl.size))))        # Windows OCR refuses images over ~2600 px
        pim = prep(lvl, thr, f)
        lines = await engine.lines(pim)
        passes.append(lines)
        if debug_dir:
            debug_dir.mkdir(parents=True, exist_ok=True)
            pim.save(debug_dir / f"info_{spec_name(thr)}_{sc}.png")
            (debug_dir / f"info_{spec_name(thr)}_{sc}.txt").write_text("\n".join(lines), encoding="utf-8")
    if info_rows_for(engine, cfg):
        rp = await info_row_passes(engine, lvl, cfg)
        passes += rp
        if debug_dir:
            (debug_dir / "info_rows.txt").write_text("\n\n".join("\n".join(p) for p in rp), encoding="utf-8")
    scan = parse_info_lines(passes)
    scan["tilt"] = ang
    return scan


# --------------------------------------------------------------------------- value + crack advisor
def ore_values(scan: dict, prices: dict) -> dict:
    """SCU per ore = COMP SCU x pct. Value uses the editable price table (refined price per SCU)."""
    total_scu = scan.get("comp_scu")
    table = prices.get("prices", {})
    rows, total, priced = [], 0.0, total_scu is not None
    for o in scan.get("ores", []):
        if total_scu is None:            # INFO panel: % only, no SCU -> no value
            rows.append({"name": o["name"], "pct": o.get("pct"), "quality": o.get("quality"), "scu": None,
                         "price": None, "value": None})
            continue
        scu = total_scu * (o.get("pct") or 0) / 100
        base = re.sub(r"\s*\((ORE|RAW)\)$", "", o["name"] or "").title()
        p = table.get(base) or table.get(o["name"] or "")
        price = p.get("price") if isinstance(p, dict) else p
        val = scu * price if price is not None else None
        if val is None and base.upper() != "INERT MATERIALS":
            priced = False
        rows.append({"name": o["name"], "pct": o.get("pct"), "quality": o.get("quality"), "scu": round(scu, 2),
                     "price": price, "value": round(val) if val is not None else None})
        total += val or 0
    return {"rows": rows, "total": round(total), "complete": priced, "basis": prices.get("_basis", ""),
            "source": prices.get("_source", ""), "as_of": prices.get("_as_of", "")}


def crack_advice(scan: dict, cfg: dict, gear: dict) -> dict:
    out = _crack_advice(scan, cfg, gear)
    shaky = [n for k, n in (("mass", "MASS"), ("res", "RES")) if k in (scan.get("unsure") or {})]
    if shaky and out.get("verdict") != "UNKNOWN":
        out["why"] = f"⚠ {' and '.join(shaky)} not confirmed by the OCR - check the HUD. " + out.get("why", "")
        out["unsure"] = shaky
    return out


def _setup_heads(cfg: dict, gear: dict):
    lasers, mods = gear.get("lasers", {}), gear.get("modules", {})
    heads = []
    for L in cfg.get("loadout", {}).get("lasers", []):
        h = lasers.get(L.get("head"))
        if not h:
            return None
        p, m = h["max_power"], 1 + h.get("resistance", 0)
        for mn in L.get("modules", []):
            md = mods.get(mn)
            if not md:
                return None
            p *= 1 + md.get("power", 0)
            m *= 1 + md.get("resistance", 0)
        heads.append({"name": " + ".join([L["head"]] + list(L.get("modules", []))), "p_active": p, "m": m})
    return heads or None


def _partial_advice(scan: dict, cfg: dict, gear: dict) -> dict:
    """Mass and/or resistance not on screen: say what IS known instead of a bare UNKNOWN."""
    mass, res, game = scan.get("mass"), scan.get("res"), scan.get("difficulty")
    miss = [n for n, v in (("mass", mass), ("resistance", res)) if v is None or (n == "mass" and not v)]
    known = [f"{o['name']} {o['pct']:g}%" for o in scan.get("ores", []) if o.get("pct") is not None]
    src = "INFO panel" if scan.get("source") == "info" else "RESULTS panel"
    parts = []
    if known:
        part = f"{src}: {', '.join(known)}"
        if scan.get("source") == "info" and scan.get("pct_seen", 100) < 99:
            part += f" ({scan['pct_seen']:g}% of the rock in view; scroll the list for the rest)"
        parts.append(part + ".")
    heads = _setup_heads(cfg, gear)
    verdict = "NEEDS " + " + ".join(m.upper() for m in miss)
    st = _scminer_setup(cfg, gear)
    if res is not None and not isinstance(st, str):
        p_raw, m, _ = st
        max_mass = scminer_assess(1.0, res, p_raw, m)["max_mass_kg"]
        parts.append(f"At {res:g}% resistance your setup cracks up to ~{max_mass:,} kg ({SCMINER_REF}).")
        verdict = f"UP TO ~{max_mass:,} KG"
    elif mass and not isinstance(st, str):
        p_raw, m, _ = st
        need = SCMINER_W_PER_KG * mass
        r_max = max(0.0, min(SCMINER_MAX_RES, (1 - need / p_raw) * 100 / m)) if p_raw else 0
        parts.append(f"{mass:,.0f} kg needs ~{need:,.0f} W; your setup manages it up to ~{r_max:.0f}% resistance ({SCMINER_REF}).")
        verdict = f"OK IF RES ≤ {r_max:.0f}%" if r_max > 0 else "TOO HEAVY FOR THIS SETUP"
    parts.append(f"{' and '.join(miss).capitalize()} not on screen - scan the rock (RESULTS panel) for the full advice"
                 + (f"; the game says {game}." if game else "."))
    return {"verdict": verdict, "estimate": True, "partial": True, "game_label": game, "why": " ".join(parts),
            "setup": "; ".join(h["name"] for h in heads) if heads else None}


# scminer.rocks "Can I Crack It?" model (game 4.10.3), read from the site's own JavaScript
# (https://scminer.rocks/calculators/rock-crackability, assessCrackability / calculateNetStats), 2026-11-27:
#   P_raw   = sum over active lasers of  max_power x prod(1 + module power)
#   M       = mean over lasers of  (1 + laser resistance) x prod(1 + module resistance), then x (1 + gadget resistance)
#   R_eff   = clamp(rock resistance x M, 0, 98) %
#   P_deliv = P_raw x (1 - R_eff/100)          P_need = 0.36 W/kg x mass         ratio = P_deliv / P_need
#   max crackable mass = P_deliv / 0.36
#   verdict: cracks (P_deliv >= P_need) and ratio >= 1.15 -> solo; cracks below 1.15, or ratio >= 0.70 ->
#            needs a boost/gadget; ratio < 0.70 -> power deficit (multi-crew).
SCMINER_W_PER_KG = 0.36
SCMINER_SOLO, SCMINER_BOOST, SCMINER_MAX_RES = 1.15, 0.70, 98.0
SCMINER_REF = "per scminer.rocks model (Can I Crack It?, 4.10.3)"


def _scminer_setup(cfg: dict, gear: dict):
    """-> (P_raw W, M resistance factor, setup name) or an error string."""
    lasers, mods = gear.get("lasers", {}), gear.get("modules", {})
    p_raw, ms, names = 0.0, [], []
    for L in cfg.get("loadout", {}).get("lasers", []):
        h = lasers.get(L.get("head"))
        if not h:
            return f"laser '{L.get('head')}' not in mining_gear.json"
        p, m = float(h["max_power"]), 1 + h.get("resistance", 0)
        for mn in L.get("modules", []):
            md = mods.get(mn)
            if not md:
                return f"module '{mn}' not in mining_gear.json"
            p *= 1 + md.get("power", 0)
            m *= 1 + md.get("resistance", 0)
        p_raw += p
        ms.append(m)
        names.append(" + ".join([L["head"]] + list(L.get("modules", []))))
    if not ms:
        return "no laser in ore_config.json loadout"
    return p_raw, sum(ms) / len(ms), "; ".join(names)


def scminer_assess(mass: float, res: float, p_raw: float, m: float, gadget_res: float = 0.0) -> dict:
    r_eff = max(0.0, min(SCMINER_MAX_RES, res * m * (1 + gadget_res)))
    deliv = p_raw * (1 - r_eff / 100)
    need = SCMINER_W_PER_KG * mass
    ratio = deliv / max(1.0, need)
    cracks = deliv >= need
    tier = ("easy" if ratio >= SCMINER_SOLO else "possible") if cracks else ("possible" if ratio >= SCMINER_BOOST else "impossible")
    return {"r_eff": round(r_eff, 1), "deliv_w": round(deliv), "need_w": round(need), "ratio": round(ratio, 3),
            "cracks": cracks, "tier": tier, "max_mass_kg": round(deliv / SCMINER_W_PER_KG)}


def _crack_advice(scan: dict, cfg: dict, gear: dict) -> dict:
    """The verdict per the scminer.rocks model (see above), with the Mort13 estimate alongside
    (cfg crack_model: "scminer" (default) or "mort13")."""
    if str(cfg.get("crack_model", "scminer")).lower() == "mort13":
        return _mort13_advice(scan, cfg, gear)
    mass, res = scan.get("mass"), scan.get("res")
    if not mass or res is None:
        return _partial_advice(scan, cfg, gear)
    st = _scminer_setup(cfg, gear)
    if isinstance(st, str):
        return {"verdict": "UNKNOWN", "why": st, "estimate": True}
    p_raw, m, setup = st
    a = scminer_assess(mass, res, p_raw, m)
    gadgets = gear.get("gadgets", {})
    opts = []
    for gname in cfg.get("loadout", {}).get("gadgets_available", list(gadgets)):
        g = gadgets.get(gname)
        if g:
            ga = scminer_assess(mass, res, p_raw, m, g.get("resistance", 0))
            opts.append({"gadget": gname, "resistance": g.get("resistance", 0), "effects": g.get("effects", ""),
                         "deliv_w": ga["deliv_w"], "ratio": ga["ratio"], "cracks": ga["cracks"], "tier": ga["tier"]})
    works = sorted([o for o in opts if o["cracks"]], key=lambda o: -o["ratio"])
    mort = _mort13_advice(scan, cfg, gear)
    base = {"model": "scminer", "setup": setup, "estimate": True, "game_label": scan.get("difficulty"),
            "p_raw_w": round(p_raw), "res_mult": round(m, 3), "r_eff": a["r_eff"], "deliv_w": a["deliv_w"],
            "need_w": a["need_w"], "ratio": a["ratio"], "tier": a["tier"], "max_mass_kg": a["max_mass_kg"],
            "options": opts, "ref": SCMINER_REF,
            "formula": "P_need = 0.36 W/kg x mass; P_deliv = P_raw x (1 - R x M); solo >= 115%, gadget/boost 70-114%, "
                       "below 70% multi-crew - " + SCMINER_REF,
            "alt": {"model": "Mort13", "verdict": mort.get("verdict"), "need_mw": mort.get("need_mw"),
                    "have_mw": mort.get("have_mw"), "max_mass_kg": mort.get("max_mass_kg")}}
    pct = f"{a['ratio']:.0%}"
    head = (f"{setup} delivers ~{a['deliv_w']:,} W at {a['r_eff']:g}% effective resistance vs a ~{a['need_w']:,} W "
            f"threshold ({pct} power ratio) - {SCMINER_REF}.")
    if a["tier"] == "easy":
        verdict, why = "SOLO CRACKABLE", head
    elif a["cracks"]:
        verdict = "CRACKABLE WITH BOOST / GADGET"
        why = head + " Borderline: full power, stay in the green zone" + (f", or add {works[0]['gadget']} ({works[0]['ratio']:.0%})." if works else ".")
    elif works:
        pick = sorted(works, key=lambda o: o["ratio"])[0]            # the least it takes
        verdict = f"NEEDS {pick['gadget'].upper()}"
        why = head + f" With {pick['gadget']} ({pick['resistance']:+.0%} resistance): {pick['ratio']:.0%}. " + (
            "Also works: " + ", ".join(f"{o['gadget']} {o['ratio']:.0%}" for o in works if o is not pick) + "." if len(works) > 1 else "")
    elif a["tier"] == "possible":
        best = max(opts, key=lambda o: o["ratio"]) if opts else None
        verdict = "CRACKABLE WITH BOOST / GADGET"
        why = head + (f" Even {best['gadget']} only gets {best['ratio']:.0%}; " if best else " ") +             "it needs a power boost (e.g. a Surge consumable) or a second laser."
    else:
        best = max(opts, key=lambda o: o["ratio"]) if opts else None
        verdict = "POWER DEFICIT (UNCRACKABLE)"
        why = head + (f" Best gadget {best['gadget']}: {best['ratio']:.0%}. " if best else " ") +             f"Max crackable at {res:g}%: ~{a['max_mass_kg']:,} kg (this rock {mass:,.0f} kg) - multi-crew or a bigger laser."
    notes = []
    if scan.get("inst") is not None:
        calm = [(n, gadgets[n].get("instability", 0)) for n in cfg.get("loadout", {}).get("gadgets_available", [])
                if n in gadgets and gadgets[n].get("instability", 0) < 0]
        if calm:
            notes.append(f"Instability {scan['inst']:g} isn't in the power check; to calm the charge use "
                         + ", ".join(f"{n} ({v:+.0%})" for n, v in sorted(calm, key=lambda t: t[1])) + ".")
    if mort.get("verdict"):
        notes.append(f"Mort13 estimate: {mort['verdict']}" + (f" (~{mort['have_mw']:,}/{mort['need_mw']:,})" if mort.get("need_mw") else "") + ".")
    if (scan.get("difficulty") or "").upper() == "IMPOSSIBLE" and a["cracks"]:
        notes.append("The game's own label says IMPOSSIBLE; trust the game over this estimate.")
    return {**base, "verdict": verdict, "why": why, "gadget": works[0]["gadget"] if works and verdict.startswith("NEEDS") else None,
            "note": " ".join(notes)}


def _mort13_advice(scan: dict, cfg: dict, gear: dict) -> dict:
    """Community estimate (Mort13, 2025; used by grimhex.net and DCal Breaker):
         power needed  P_need = 0.2 * mass
         effective     P_eff  = P_active * (1 - R * M)
       P_active = laser max power x module power multipliers; M = laser x modules x gadget resistance
       multipliers; R = rock resistance (0-1). Several lasers: add their P_eff. Not an official CIG formula."""
    mass, res = scan.get("mass"), scan.get("res")
    if not mass or res is None:
        return _partial_advice(scan, cfg, gear)
    R = res / 100
    lasers, mods, gadgets = gear.get("lasers", {}), gear.get("modules", {}), gear.get("gadgets", {})
    heads = []
    for L in cfg.get("loadout", {}).get("lasers", []):
        h = lasers.get(L.get("head"))
        if not h:
            return {"verdict": "UNKNOWN", "why": f"laser '{L.get('head')}' not in mining_gear.json", "estimate": True}
        p, m = h["max_power"], 1 + h.get("resistance", 0)
        names = [L["head"]]
        for mn in L.get("modules", []):
            md = mods.get(mn)
            if not md:
                return {"verdict": "UNKNOWN", "why": f"module '{mn}' not in mining_gear.json", "estimate": True}
            p *= 1 + md.get("power", 0)
            m *= 1 + md.get("resistance", 0)
            names.append(mn)
        heads.append({"name": " + ".join(names), "p_active": p, "m": m})
    if not heads:
        return {"verdict": "UNKNOWN", "why": "no laser in ore_config.json loadout", "estimate": True}
    need = 0.2 * mass

    def eff(gm=1.0):
        return sum(h["p_active"] * max(0.0, 1 - min(1.0, R * h["m"] * gm)) for h in heads)

    have = eff()
    setup = "; ".join(h["name"] for h in heads)
    base = {"need_mw": round(need), "have_mw": round(have), "p_active_mw": round(sum(h["p_active"] for h in heads)),
            "r_eff": round(R * heads[0]["m"] * 100, 1), "setup": setup, "estimate": True,
            "game_label": scan.get("difficulty"),
            "formula": "P_need = 0.2*mass; P_eff = P_active*(1 - R*M)  (Mort13 community estimate)"}
    opts = []
    for gname in cfg.get("loadout", {}).get("gadgets_available", list(gadgets)):
        g = gadgets.get(gname)
        if not g:
            continue
        gm = 1 + g.get("resistance", 0)
        opts.append({"gadget": gname, "have_mw": round(eff(gm)), "resistance": g.get("resistance", 0),
                     "effects": g.get("effects", "")})
    helpful = sorted([o for o in opts if o["resistance"] < 0], key=lambda o: -o["have_mw"])
    no_res = [o["gadget"] for o in opts if not o["resistance"]]
    game = (scan.get("difficulty") or "").upper()
    note_game = ""
    calm = [(n, gadgets[n].get("instability", 0)) for n in cfg.get("loadout", {}).get("gadgets_available", [])
            if n in gadgets and gadgets[n].get("instability", 0) < 0]
    inst_note = ""
    if scan.get("inst") is not None and calm:
        inst_note = (f"Instability {scan['inst']:g} isn't in the power formula; to calm the charge use "
                     + ", ".join(f"{n} ({v:+.0%})" for n, v in sorted(calm, key=lambda t: t[1])) + ".")
    if have >= need:
        verdict = "CRACKABLE"
        why = f"needs ~{need:,.0f} MW, your {setup} gives ~{have:,.0f} MW ({have / need:.0%})."
        if have < need * 1.1:
            why += " Marginal: use full power and stay in the green window."
        if game == "IMPOSSIBLE":
            note_game = "The game's own label says IMPOSSIBLE; trust the game over this estimate."
        return {**base, "verdict": verdict, "why": why, "gadget": None, "options": opts, "note": " ".join(x for x in (note_game, inst_note) if x)}
    works = [o for o in helpful if o["have_mw"] >= need]
    if works:
        # smallest resistance cut that still works (keeps side effects lowest)
        pick = sorted(works, key=lambda o: -o["resistance"])[0]
        why = (f"needs ~{need:,.0f} MW, you have ~{have:,.0f} MW. {pick['gadget']} ({pick['resistance']:+.0%} resistance) "
               f"raises that to ~{pick['have_mw']:,.0f} MW.")
        if no_res:
            why += f" {', '.join(no_res)} don't change resistance, so they don't help it crack."
        return {**base, "verdict": f"NEEDS {pick['gadget'].upper()}", "gadget": pick["gadget"], "why": why,
                "options": opts, "note": " ".join(x for x in (note_game, inst_note) if x)}
    best = helpful[0] if helpful else None
    p_act = sum(h["p_active"] for h in heads)
    best_m = (1 + best["resistance"]) if best else 1
    max_mass = sum(5 * h["p_active"] * max(0.0, 1 - R * h["m"] * best_m) for h in heads)
    gap = need - (best["have_mw"] if best else have)
    why = (f"needs ~{need:,.0f} MW; your {setup} gives ~{have:,.0f} MW"
           + (f", ~{best['have_mw']:,.0f} MW even with {best['gadget']}" if best else "") + ". "
           f"At {res:g}% resistance this setup cracks up to ~{max_mass:,.0f} kg (this rock is {mass:,.0f} kg). "
           f"Short by ~{gap:,.0f} MW: bring a second laser/ship or a stronger laser head.")
    if no_res:
        why += f" {', '.join(no_res)} don't change resistance."
    return {**base, "verdict": "NOT CRACKABLE WITH THIS SETUP", "gadget": None, "why": why, "options": opts,
            "max_mass_kg": round(max_mass), "best_gadget": best["gadget"] if best else None, "note": " ".join(x for x in (note_game, inst_note) if x),
            "p_active_mw": round(p_act)}


# --------------------------------------------------------------------------- prices (UEX)
def refresh_prices(path: Path) -> dict:
    """Pull current average refined sell prices from the public UEX API (uexcorp.space)."""
    import statistics
    import urllib.request
    def get(url):
        req = urllib.request.Request(url, headers={"User-Agent": "sc-dash"})
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.load(r)
    cur = load_json(path, {"prices": {}})
    comms = get("https://api.uexcorp.space/2.0/commodities")["data"]
    out, ver = {}, ""
    for c in comms:
        if c.get("is_refined") != 1 or c.get("kind") not in ("Metal", "Mineral", "Gas", "Halogen", "Other", "Non-Metal"):
            continue
        rows = get(f"https://api.uexcorp.space/2.0/commodities_prices?id_commodity={c['id']}").get("data") or []
        sells = [r["price_sell"] for r in rows if r.get("price_sell")]
        if sells:
            out[c["name"]] = {"price": round(statistics.median(sells)), "terminals": len(sells)}
            ver = max([ver] + [r.get("game_version") or "" for r in rows])
    cur["prices"].update(out)
    cur["_as_of"] = time.strftime("%Y-%m-%d")
    cur["_source"] = f"UEX api.uexcorp.space/2.0/commodities_prices, median refined sell price per SCU (game {ver})"
    path.write_text(json.dumps(cur, indent=2), encoding="utf-8")
    return cur


# --------------------------------------------------------------------------- scan signatures
def load_signatures(path: Path | None = None) -> dict:
    return load_json(path or HERE / "signatures.json", {"types": []})


def sig_label(m: dict) -> str:
    """Ship rocks: "2× Gold". ROC / FPS gems and salvage: only "Gems (ROC) ×4" (no gem type or wreck name)."""
    if m.get("category", "SHIP") == "SHIP":
        return f"{m['n']}× {m['name']}"
    return f"{m['name']} ×{m['n']}"


def sig_lookup(value: int, table: dict) -> dict:
    """Radar signature -> rock type and count. A cluster's signature = base x rocks (1..max).
    Exact matches first; otherwise the nearest values within the table's tolerance (SCMDB uses 10%)."""
    exact, near = [], []
    tol = float(table.get("near_tolerance", 0.10))
    for t in table.get("types", []):
        for n in range(1, int(t["max"]) + 1):
            v = int(t["base"]) * n
            m = {"name": t["name"], "n": n, "value": v, "base": t["base"], "rarity": t.get("rarity", ""),
                 "category": t.get("category", "SHIP")}
            if v == value:
                exact.append(m)
            elif abs(v - value) <= tol * value:
                near.append({**m, "diff": v - value})
    seen = set()            # same label twice (a wreck and one panel both read 2,000 "Salvage ×1"): once
    exact = [m for m in exact if not (sig_label(m) in seen or seen.add(sig_label(m)))]
    near.sort(key=lambda m: (abs(m["diff"]), m["n"]))
    near = near[:5]
    if exact:
        text = f"{value:,} = " + " · ".join(sig_label(m) for m in exact)
    elif near:
        text = (f"{value:,}: no exact match - nearest " +
                ", ".join(f"{m['value']:,} = {sig_label(m)}" for m in near[:3]))
    else:
        text = f"{value:,}: no match"
    return {"value": value, "exact": exact, "near": near, "text": text}


# --------------------------------------------------------------------------- automatic signature reading
# After a scan ping the HUD shows each signature as a small box: a pink map-pin icon followed by the
# number in white ("7,140"). With head tracking the whole HUD moves, tilts and changes size, so nothing
# here uses a fixed screen region: every poll finds the pin icons on the frame (or, after a hit, in a
# window around the last one), cuts the strip to the right of each pin and OCRs it a few ways.
# A reading only counts when it matches signatures.json exactly (base x rocks); other HUD numbers
# never do, so nothing is guessed.

def _shift_max(c, r: int, axis: int):
    """Max filter of radius r along one axis (edges not wrapped)."""
    import numpy as np
    o = c.copy()
    for d in range(1, r + 1):
        if axis == 0:
            np.maximum(o[d:], c[:-d], out=o[d:]); np.maximum(o[:-d], c[d:], out=o[:-d])
        else:
            np.maximum(o[:, d:], c[:, :-d], out=o[:, d:]); np.maximum(o[:, :-d], c[:, d:], out=o[:, :-d])
    return o


def _maxf(c, r: int = 1):
    return _shift_max(_shift_max(c, r, 0), r, 1) if r else c


def sig_mask(a, thr: int = 170):
    """HUD white/pink/purple ink. The HUD has chromatic aberration (R, G and B are offset by a pixel or
    two), so the channels are compared after a 3x3 max filter. Orange terrain (low blue), the cyan scan
    glow (low red) and dark space drop out."""
    import numpy as np
    R, G, B = a[..., 0], a[..., 1], a[..., 2]
    Rm, Gm, Bm = _maxf(R), _maxf(G), _maxf(B)
    v = np.minimum(np.minimum(Rm, Bm), np.maximum(np.maximum(R, G), B))
    return (v > thr) & (Bm.astype(np.int16) >= Gm.astype(np.int16) - 10)


def components(m):
    """8-connected components of a boolean mask -> [(x0, y0, x1, y1, pixels)] (run-length + union-find)."""
    import numpy as np
    H, W = m.shape
    parent: list[int] = []

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    d = np.diff(np.pad(m, ((0, 0), (1, 1))).astype(np.int8), axis=1)
    prev, runs = [], []
    for y in range(H):
        row = d[y]
        starts = np.flatnonzero(row == 1)
        if not len(starts):
            prev = []
            continue
        ends = np.flatnonzero(row == -1)
        cur, j = [], 0
        for s, e in zip(starts.tolist(), ends.tolist()):
            lab = None
            while j < len(prev) and prev[j][1] < s:
                j += 1
            k = j
            while k < len(prev) and prev[k][0] <= e:
                pl = find(prev[k][2])
                if lab is None:
                    lab = pl
                elif pl != lab:
                    parent[pl] = lab
                k += 1
            if lab is None:
                lab = len(parent)
                parent.append(lab)
            cur.append((s, e, lab))
            runs.append((y, s, e, lab))
        prev = cur
    boxes: dict[int, list] = {}
    for y, s, e, lab in runs:
        r = find(lab)
        b = boxes.get(r)
        if b is None:
            boxes[r] = [s, y, e - 1, y, e - s]
        else:
            b[0] = min(b[0], s); b[2] = max(b[2], e - 1); b[3] = y; b[4] += e - s
    return [tuple(b) for b in boxes.values()]


def sig_bright_frame(a) -> bool:
    """Most of the screen is bright (sunlit sand/snow/sky): the white/purple ink threshold can't find the HUD."""
    import numpy as np
    sub = a[::8, ::8].astype(np.float32)
    return bool(sub.size) and float((sub.mean(2) > 200).mean()) > 0.30


def sig_excess(a, block: int = 32):
    """Colour-agnostic HUD ink on a bright background. The HUD is drawn as added light, so the HUD pixels
    are brighter than the ground around them in whichever channels the ground isn't already saturated in
    (white digits on yellow sand show up in blue, a pink pin in blue and red, ...). -> float map: the summed
    per-channel excess over the local background (block median), after a 3x3 max for the colour fringes."""
    import numpy as np
    from PIL import Image
    f = a.astype(np.float32)
    # background = block medians of a 4x subsampled frame (fast enough for every ping frame), scaled back up
    H, W = a.shape[:2]
    small = _local_bg(Image.fromarray(np.ascontiguousarray(a[::4, ::4])), max(4, block // 4))
    bg = np.asarray(Image.fromarray(np.clip(small, 0, 255).astype(np.uint8)).resize((W, H), Image.BILINEAR)).astype(np.float32)
    ex = np.zeros(a.shape[:2], np.float32)
    for ch in range(3):
        ex += np.maximum(0.0, _maxf(f[..., ch], 1) - bg[..., ch])
    return np.where(f.mean(2) >= bg.mean(2) - 4, ex, 0.0)


def sig_mask_bright(a, sc: dict):
    return sig_excess(a) >= float(sc.get("bright_excess", 40))


def _badge_split(a, box, hp: int):
    """Inside a wide HUD capsule (pin + number merged by the lavender fill), split out the pin and
    the number by local contrast of the min channel: the glyphs and pin are brighter than the fill.
    -> (pin, number_box, pin_h) in image coordinates, or None."""
    import numpy as np
    x0, y0, x1, y1 = box
    H, W = a.shape[:2]
    x0, y0 = max(0, x0), max(0, y0)
    x1, y1 = min(W - 1, x1), min(H - 1, y1)
    if x1 - x0 < 2 * hp or y1 - y0 < 4:
        return None
    patch = a[y0:y1 + 1, x0:x1 + 1]
    mn = patch.min(2).astype(np.float32)
    # also the inverse green channel (lavender fill is greener than the near-white ink)
    invg = 255.0 - patch[:, :, 1].astype(np.float32)
    # pick the map that separates ink from fill more cleanly
    def ink(v):
        med = float(np.median(v))
        return v >= med + 10
    # for inv-G, ink is *darker* in G so inv-G is *higher* on the fill, lower on white text - invert sense:
    # we want high-on-ink. Use min-channel first; fall back to (max-invG) if needed.
    m = ink(mn)
    blobs = [(bx0, by0, bx1, by1, bn) for bx0, by0, bx1, by1, bn in components(m) if bn >= 0.2 * hp * hp]
    if len(blobs) < 2:
        m = ink(255.0 - invg)   # green channel itself (white ink is high-G too)
        blobs = [(bx0, by0, bx1, by1, bn) for bx0, by0, bx1, by1, bn in components(m) if bn >= 0.2 * hp * hp]
    if len(blobs) < 2:
        return None
    blobs.sort(key=lambda b: b[0])
    pin = None
    for bx0, by0, bx1, by1, bn in blobs:
        pw, ph = bx1 - bx0 + 1, by1 - by0 + 1
        if 0.5 * hp <= ph <= 1.35 * hp and 0.5 * hp <= pw <= 1.55 * hp:
            pin = (bx0, by0, bx1, by1, bn)
            break
    if pin is None:
        return None
    rights = [b for b in blobs if b[0] >= pin[2] - max(3, hp // 6) and b is not pin]
    # `is not pin` is identity; compare coords
    rights = [b for b in blobs if b[0] >= pin[2] - max(3, hp // 6) and (b[0], b[1], b[2], b[3]) != pin[:4]]
    if not rights:
        return None
    rx0 = min(b[0] for b in rights)
    ry0 = min(b[1] for b in rights)
    rx1 = max(b[2] for b in rights)
    ry1 = max(b[3] for b in rights)
    # do not let the number strip include the pin (they almost touch in the capsule)
    rx0 = max(rx0, pin[2] + 1)
    nw, nh = rx1 - rx0 + 1, ry1 - ry0 + 1
    if nw < 1.15 * hp or nh > 1.6 * hp:
        return None
    pad = max(1, int(round(0.18 * hp)))
    pin_abs = (x0 + pin[0], y0 + pin[1], x0 + pin[2], y0 + pin[3])
    box_abs = (max(0, x0 + rx0), max(0, y0 + ry0 - pad),
               min(W, x0 + rx1 + pad + 1), min(H, y0 + ry1 + pad + 1))
    return pin_abs, box_abs, max(pin[3] - pin[1] + 1, hp)


def sig_markers(a, sc: dict, scale: float, bright: bool = False) -> list[dict]:
    """Pin-icon candidates with a one-line strip of HUD ink to their right. Sizes scale with the
    screen height (scale = height / 1440) and allow for the HUD growing/shrinking with head tracking.
    bright: use the colour-agnostic mask (sig_excess) for a bright background."""
    import numpy as np
    if bright and not sc.get("_half"):
        # the colour-agnostic mask is slow at full size: find the pins at half size, map the boxes back
        half = sig_markers(np.ascontiguousarray(a[::2, ::2]), {**sc, "_half": True}, scale / 2, True)
        H2, W2 = a.shape[:2]
        for c in half:
            c["pin"] = tuple(2 * v for v in c["pin"])
            x0, y0, x1, y1 = c["box"]
            c["box"] = (2 * x0, 2 * y0, min(W2, 2 * x1), min(H2, 2 * y1))
            c["h"] = 2 * c["h"]
        return half
    m = sig_mask_bright(a, sc) if bright else sig_mask(a, int(sc.get("mask_threshold", 170)))
    r = 2
    lo, hi = sc.get("pin_px", [13, 32])
    H, W = m.shape
    out = []
    for x0, y0, x1, y1, n in components(_maxf(m, r)):
        w, h = x1 - x0 + 1, y1 - y0 + 1
        hp = h - 2 * r                                    # pin height without the dilation
        if not (lo * scale <= hp <= hi * scale and 0.6 * h <= w <= 1.5 * h and n >= 0.45 * w * h):
            continue
        rx0, rx1 = x1 + 1, min(W, x1 - r + int(3.4 * hp))
        ry0, ry1 = max(0, y0 + r - hp // 3), min(H, y1 - r + hp // 3)
        if rx1 - rx0 < 2 * hp:
            continue
        sub = m[ry0:ry1, rx0:rx1]
        ink = int(sub.sum())
        if ink < 0.15 * hp * hp or sub.any(0).sum() < 1.1 * hp:
            continue
        rows = np.flatnonzero(sub.any(1))
        if rows[-1] - rows[0] + 1 > 1.3 * hp:             # more than one line of text: not a signature box
            continue
        white = int((a[ry0:ry1, rx0:rx1].min(2) > 150).sum())   # white digits, not purple HUD text
        out.append({"pin": (x0 + r, y0 + r, x1 - r, y1 - r), "box": (rx0, ry0, rx1, ry1), "h": hp,
                    "score": 1.0 if bright else white / max(ink, 1), "bright": bright})
    # Wide one-line capsules (planet signature above the compass): the lavender fill merges the pin
    # and the number into one component, so the compact-pin test above rejects them. Split by local
    # contrast (min channel / green): the near-white pin and digits sit on a fainter fill.
    badges = []
    for x0, y0, x1, y1, n in components(_maxf(m, r)):
        w, h = x1 - x0 + 1, y1 - y0 + 1
        hp = h - 2 * r
        if not (lo * scale <= hp <= hi * scale * 1.25 and 1.55 * h <= w <= 5.8 * h and n >= 0.28 * w * h):
            continue
        split = _badge_split(a, (x0, y0, x1, y1), max(8, int(hp)))
        if not split:
            continue
        pin, box, ph = split
        # skip if a compact pin already sits on the same icon
        if any(abs(pin[0] - d["pin"][0]) < 6 * scale and abs(pin[1] - d["pin"][1]) < 6 * scale for d in out):
            continue
        badges.append({"pin": pin, "box": box, "h": ph, "score": 8.0,
                       "bright": bright, "badge": True})
    out.sort(key=lambda c: -c["score"])
    cap = int(sc.get("max_candidates", 6))
    out = out[:cap]
    # badges are extra (they must not evict a compact space-style pin). Keep at most two, and
    # only if a bright compass-like band sits just below (heading ticks).
    def compass_ink(c):
        x0, y0, x1, y1 = c["box"]
        px0 = c["pin"][0]
        by0, by1 = y1 + 6, min(H, y1 + 6 + max(24, int(2.4 * c["h"])))
        bx0, bx1 = max(0, px0 - 40), min(W, x1 + 40)
        if by1 <= by0 or bx1 <= bx0:
            return 0
        band = a[by0:by1, bx0:bx1]
        return int(((band.max(2) >= 220) & (band.max(2) - band.min(2) < 50)).sum())
    kept_b = []
    for c in sorted(badges, key=compass_ink, reverse=True):
        if compass_ink(c) < 1000:
            continue
        if any(abs(c["pin"][0] - d["pin"][0]) < 6 * scale and abs(c["pin"][1] - d["pin"][1]) < 6 * scale for d in out):
            continue
        kept_b.append(c)
        if len(kept_b) >= 2:
            break
    return (kept_b + out)[:cap + len(kept_b)]


SIG_ALIGN = True


def _align_shift(ref, c, r=2):
    """(dy, dx) that best lines channel c up with ref (the HUD's colour fringes are offset copies)."""
    import numpy as np
    best, bd = None, (0, 0)
    H, W = ref.shape
    rr = ref[r:H - r, r:W - r]
    rr = rr - rr.mean()
    for dy in range(-r, r + 1):
        for dx in range(-r, r + 1):
            cc = c[r + dy:H - r + dy, r + dx:W - r + dx]
            sc = float((rr * (cc - cc.mean())).sum())
            if best is None or sc > best:
                best, bd = sc, (dy, dx)
    return bd


def _sig_white(sub):
    """White-ness of a crop after lining the red and blue channels up with green: min(R, G, B)."""
    import numpy as np
    f = sub.astype(np.float32)
    H, W = f.shape[:2]
    if H < 8 or W < 8:
        return f.mean(2)
    G = f[..., 1]
    out = G.copy()
    for ch in (0, 2):
        dy, dx = _align_shift(G, f[..., ch])
        sh = np.roll(np.roll(f[..., ch], -dy, 0), -dx, 1)
        out = np.minimum(out, sh)
    return out


def _badge_crop(a, c: dict, blur: float = 0.0, text_h: int = 48, stretch: float = 1.0, delta: float = 10.0):
    """Washed-out planet badge (near-white digits on a pale lavender fill): keep only pixels brighter
    than the fill (min-channel median + delta), invert them onto a plain white field, and upscale.
    Tesseract reads 3,385 / 64,000 from this; a hard cut of the raw capsule does not."""
    import numpy as np
    from PIL import Image, ImageFilter, ImageOps
    x0, y0, x1, y1 = c["box"]
    patch = a[y0:y1, x0:x1].astype(np.float32)
    if patch.size == 0:
        return Image.new("L", (32, 32), 255)
    mn = patch.min(2)
    med = float(np.median(mn))
    ink = mn >= med + delta
    g = np.full(mn.shape, 255, dtype=np.float32)
    if ink.any():
        lo, hi = float(mn[ink].min()), float(mn[ink].max())
        g[ink] = np.clip(255 - (mn[ink] - lo) / max(1.0, hi - lo) * 255, 0, 255)
    scale = max(8.0, text_h / max(1.0, 0.35 * (y1 - y0)))
    im = Image.fromarray(g.astype(np.uint8)).resize(
        (max(8, int(g.shape[1] * scale * stretch)), max(8, int(g.shape[0] * scale))), Image.LANCZOS)
    if blur:
        im = im.filter(ImageFilter.GaussianBlur(blur))
    im = ImageOps.expand(im, 24, 255)
    im.info["badge"] = True
    return im


def sig_crop(a, c: dict, th: int = 85, blur: float = 1.0, text_h: int = 36, stretch: float = 1.0):
    """The number strip right of a pin -> black-on-white image with digits about text_h px tall
    (stretch > 1 widens it, which separates the narrow "1" from its neighbours)."""
    import numpy as np
    from PIL import Image, ImageFilter, ImageOps
    if c.get("badge"):
        return _badge_crop(a, c, blur, text_h, stretch)
    x0, y0, x1, y1 = c["box"]
    if c.get("bright"):
        sub = a[y0:y1, x0:x1].astype(np.float32)
        bg = np.median(sub.reshape(-1, 3), 0)
        v = sum(np.maximum(0.0, _maxf(sub[..., ch], 1) - bg[ch]) for ch in range(3))
    else:
        v = _sig_white(a[y0:y1, x0:x1]) if SIG_ALIGN else a[y0:y1, x0:x1].astype(np.float32).mean(2)
    # washed-out planet badges (near-white digits on a pale lavender fill / bright sky): a tighter
    # stretch, and if the min-channel contrast is still weak, use the green channel (or its inverse).
    p_lo, p_hi = (5, 99.7) if c.get("badge") or float(np.median(v)) > 200 else (10, 99.5)
    lo, hi = np.percentile(v, p_lo), np.percentile(v, p_hi)
    if (hi - lo) < 40 and not c.get("bright"):
        sub = a[y0:y1, x0:x1].astype(np.float32)
        g = sub[:, :, 1]
        # white ink is higher in G than the lavender fill; if not, the inverse is
        g_lo, g_hi = np.percentile(g, 5), np.percentile(g, 99.7)
        if (g_hi - g_lo) >= (hi - lo):
            v, lo, hi = g, g_lo, g_hi
        else:
            inv = 255.0 - g
            v, lo, hi = inv, float(np.percentile(inv, 5)), float(np.percentile(inv, 99.7))
    v = np.clip((v - lo) / max(1.0, hi - lo) * 255, 0, 255).astype(np.uint8)
    up = text_h / (0.50 * c["h"] if c.get("badge") else 0.55 * c["h"])
    im = Image.fromarray(255 - v).resize((max(1, int(v.shape[1] * up * stretch)), max(1, int(v.shape[0] * up))), Image.LANCZOS)
    if blur:
        im = im.filter(ImageFilter.GaussianBlur(blur))
    if th and th > 0:
        im = im.point(lambda q: 0 if q < th else 255)
    return ImageOps.expand(im, 12, 255)


# (threshold, blur, digit height, stretch) for sig_crop. All 18 combinations of 85/100/115 x 0.7/1.4/2.0 x
# 1.0/1.35 at 40 px read 7,140 on the real ping screenshots in dev/samples (scan glow: 15 of 18); these 6 are used.
SIG_VARIANTS_QUICK = [(100, 1.4, 40, 1.0), (85, 0.7, 40, 1.35)]
SIG_VARIANTS_MORE = [(100, 0.7, 40, 1.0), (85, 2.0, 40, 1.0), (115, 1.4, 40, 1.35), (100, 2.0, 40, 1.35)]
# washed-out planet badges: Windows OCR reads a smooth grey upscale much better than a hard cut
SIG_BADGE_QUICK = [(0, 0.0, 64, 1.0), (0, 0.0, 80, 1.0)]
SIG_BADGE_MORE = [(0, 0.0, 56, 1.15), (0, 0.0, 72, 1.2), (0, 0.25, 64, 1.0), (0, 0.0, 64, 1.35)]
SIG_NUM = re.compile(r"(?<!\d)(\d{1,3})[,.]?(\d{3})(?!\d)")


def sig_parse(text: str) -> int | None:
    t = str(text).replace(" ", "").translate(str.maketrans({"O": "0", "o": "0", "l": "1", "I": "1", "!": "1"}))
    m = SIG_NUM.search(t)
    return int(m.group(1) + m.group(2)) if m else None


def _sig_key(a, c):
    """Fingerprint of a number strip (64x16 thumbnail, black/white) so an unchanged box isn't OCR'd again."""
    import numpy as np
    from PIL import Image
    x0, y0, x1, y1 = c["box"]
    v = a[y0:y1, x0:x1].mean(2)
    lo, hi = float(v.min()), float(v.max())
    t = np.asarray(Image.fromarray(((v - lo) / max(1.0, hi - lo) * 255).astype(np.uint8)).resize((64, 16), Image.BILINEAR))
    return np.packbits(t > 110).tobytes()


async def read_sig_frame(engine, a, table: dict, sc: dict, origin=(0, 0), scale: float | None = None,
                         cache: dict | None = None, expect: int | None = None, min_votes: int | None = None,
                         bright: bool | None = None) -> dict:
    """One frame (numpy RGB array) -> {"found": [...], "candidates": n, "ms": {...}, "raw": [...]}.
    found: one entry per signature box, the value voted by most OCR variants, exact table matches only -
    or, when the OCR agrees strongly on a number that isn't in the table, an "unknown" entry (shown as
    the number with no type, so you see what the game showed).
    cache (optional, kept by SigReader): OCR texts of boxes seen in earlier frames.
    expect: the value currently shown; a box whose quick reads both give it is confirmed without the extra variants.
    min_votes: override (SigReader lowers it right after a ping, when the value is only up for ~1 s).
    bright: also look with the colour-agnostic mask (default: when most of the frame is bright).
    raw: every number the OCR made of each box (for sig.log), in or out of the table."""
    t0 = time.perf_counter()
    scale = scale or a.shape[0] / 1440
    cands = await asyncio.to_thread(sig_markers, a, sc, scale)
    if bright is None:
        bright = sig_bright_frame(a) and bool(sc.get("bright", True))
    if bright:
        more_c = await asyncio.to_thread(sig_markers, a, sc, scale, True)
        for c in more_c:      # skip pins the normal mask already has
            x0, y0, x1, y1 = c["pin"]
            if not any(abs(x0 - d["pin"][0]) < 6 * scale and abs(y0 - d["pin"][1]) < 6 * scale for d in cands):
                cands.append(c)
    t1 = time.perf_counter()
    found, weak, ocrd, raw = [], [], 0, []
    if cands:
        keys = [_sig_key(a, c) + (b"B" if c.get("bright") else b"") for c in cands] if cache is not None else [None] * len(cands)
        texts = {i: cache[k] for i, k in enumerate(keys) if k is not None and k in cache}
        todo = [i for i in range(len(cands)) if i not in texts]
        if todo:
            ocrd = len(todo)
            def variants(i, more=False):
                if cands[i].get("badge"):
                    return SIG_BADGE_MORE if more else SIG_BADGE_QUICK
                return SIG_VARIANTS_MORE if more else SIG_VARIANTS_QUICK
            quick_imgs, quick_ix = [], []
            for i in todo:
                vs = variants(i)
                quick_ix.append((i, len(vs)))
                quick_imgs.extend(sig_crop(a, cands[i], *v) for v in vs)
            quick = await engine.numbers(quick_imgs, "0123456789,.")
            off = 0
            for i, nq in quick_ix:
                texts[i] = quick[off:off + nq]
                off += nq
            # only strips that looked like a number get the extra variants
            more = [i for i in todo if any(len(re.sub(r"\D", "", t)) >= 3 for t in texts[i])
                    and not (expect is not None and all(sig_parse(t) == expect for t in texts[i]))]
            if more:
                more_imgs, more_ix = [], []
                for i in more:
                    vs = variants(i, True)
                    more_ix.append((i, len(vs)))
                    more_imgs.extend(sig_crop(a, cands[i], *v) for v in vs)
                res = await engine.numbers(more_imgs, "0123456789,.")
                off = 0
                for i, nm in more_ix:
                    texts[i] = texts[i] + res[off:off + nm]
                    off += nm
            if cache is not None:
                for i in todo:
                    cache[keys[i]] = texts[i]
                while len(cache) > 64:
                    cache.pop(next(iter(cache)))
        mv = int(sc.get("min_votes", 3)) if min_votes is None else int(min_votes)
        # off by default: on the live captures Windows OCR read chat/MFD text next to pin-like icons
        # ("1000q" -> 1,000, "10.69M" -> 10,691) as clean numbers; sig.log lists them all anyway
        unk_votes = int(sc.get("unknown_min_votes", 0))
        for i, c in enumerate(cands):
            votes: dict[int, int] = {}
            allv: dict[int, int] = {}
            for t in texts[i]:
                v = sig_parse(t)
                if v is None:
                    continue
                allv[v] = allv.get(v, 0) + 1
                if sig_lookup(v, table)["exact"]:
                    votes[v] = votes.get(v, 0) + 1
            if allv:
                raw.append(allv)
            x0, y0, x1, y1 = c["pin"]
            pin = [x0 + origin[0], y0 + origin[1], x1 + origin[0], y1 + origin[1]]
            if not votes:
                # a number the OCR agrees on (>= unknown_min_votes of the variants, nothing else close)
                # but that isn't in signatures.json: show it as "unknown" instead of dropping it.
                # Compass-badge reads (planet pin box above the compass) always qualify: values like
                # 64,000 may be a large cluster / gems / derelict and are not in the table.
                need = unk_votes if unk_votes > 0 else (2 if c.get("badge") else 0)
                if allv and need > 0:
                    rk = sorted(allv.items(), key=lambda kv: -kv[1])
                    v, n = rk[0]
                    if n >= need and (len(rk) == 1 or n >= 3 * rk[1][1]) and 1000 <= v <= 200000:
                        found.append({"value": v, "exact": [], "near": [], "unknown": True,
                                      "text": f"{v:,}: not in the table (unknown)", "votes": n,
                                      "reads": len(texts[i]), "alts": [], "pin": pin, "bright": bool(c.get("bright"))})
                continue
            ranked = sorted(votes.items(), key=lambda kv: -kv[1])
            best, nb = ranked[0]
            second = ranked[1][1] if len(ranked) > 1 else 0
            confirm = best == expect and nb == len(texts[i]) == len(SIG_VARIANTS_QUICK)
            if nb < 2 * second:            # a near tie: don't guess
                continue
            r = sig_lookup(best, table)
            entry = {**r, "votes": nb, "reads": len(texts[i]),
                     "alts": [{"value": v, "votes": n} for v, n in ranked[1:]], "pin": pin, "bright": bool(c.get("bright"))}
            # single clean frame: min_votes agree, or (lowered right after a ping) agree with no other table value read
            if nb >= int(sc.get("min_votes", 3)) or confirm or (nb >= mv and second == 0):
                found.append(entry)
            elif nb >= 2 and keys[i] is not None:   # nearly agreed: accepted if a *different* frame agrees too
                weak.append({**entry, "_key": keys[i]})
    found.sort(key=lambda f: (bool(f.get("unknown")), -f["votes"]))
    weak.sort(key=lambda f: -f["votes"])
    return {"found": found, "weak": weak, "candidates": len(cands), "ocr_boxes": ocrd, "raw": raw, "bright": bright,
            "ms": {"find": round((t1 - t0) * 1000), "ocr": round((time.perf_counter() - t1) * 1000)}}


def sig_debug_dir(sc: dict) -> Path | None:
    """Ping frame dumps for diagnosis, OFF by default: signature.debug_frames = a folder, or create a
    folder named dbg_ping next to oreocr.py. Each ping gets a sub-folder of JPEGs named by ms since the press/release."""
    d = str(sc.get("debug_frames", "") or "")
    if d:
        p = Path(d)
        return p if p.is_absolute() else HERE / p
    p = HERE / "dbg_ping"
    return p if p.is_dir() else None


# --------------------------------------------------------------------------- planet ping marker labels
# On a planet (seen in the 4.x LIVE clips of 2026-11-27), a ping shows no signature number. Each contact gets a
# marker: a small pin/arrow icon, the deposit name in capitals ("BERADOM", "IRON (ORE)", "UNKNOWN") and the
# distance under it ("7.5km", "104.4m"). Pale blue-white text (UNKNOWN in purple), first drawn as a bloomed
# blank bar for ~1 s, then the name. These labels are read instead when no number is found.
PING_NAMES = sorted(set(KNOWN_ORES + ["BERADOM", "UNKNOWN"]) - {"INERT MATERIALS", "ALUMINIUM", "QUANTAINIUM"})
PING_DIST = re.compile(r"(\d{1,3}(?:[.,]\d{1,2})?)\s*(k\s*[mnr]{1,2}|m)\b", re.I)


def _ping_name(t: str):
    """'BERADOM' / 'IRON' / 'UNKN06.7km' -> canonical name (or None); fuzzy for OCR slips (O/0, l/I)."""
    import difflib
    u = re.sub(r"[^A-Z]", "", t.upper().replace("0", "O").replace("1", "I"))
    if len(u) < 3:
        return None
    if u in PING_NAMES:
        return u
    if u.startswith("UNKN") or "NKNOWN" in u:
        return "UNKNOWN"
    for tail in ("ORE", "RAW", "DRE"):                          # 'GOLDMIORE' = 'GOLD (ORE)' run together
        if len(u) > len(tail) + 3 and u.endswith(tail):
            u = u[:-len(tail)].rstrip("MI")
            if u in PING_NAMES:
                return u
    m = difflib.get_close_matches(u, PING_NAMES, 1, 0.8 if len(u) > 4 else 0.74)
    return m[0] if m and len(u) >= 4 else None


def _ping_km(t: str):
    m = PING_DIST.search(t.replace(" ", ""))
    if not m:
        return None
    v = float(m.group(1).replace(",", "."))
    return round(v if m.group(2).lower().startswith("k") else v / 1000, 3)


PANEL_KEYS = ["RESULTS", "MASS", "INST", "COMP", "FRACTURE", "MODE", "SCANNING", "COMPOSITION", "MATERIALS",
              "INERT", "SCU", "EXTRACTION", "INSTABILITY", "RESISTANCE", "MINING", "MODULE", "PASSIVE"]


def _panel_word(t: str) -> bool:
    import difflib
    u = re.sub(r"[^A-Z]", "", t.upper())
    return len(u) >= 3 and bool(difflib.get_close_matches(u, PANEL_KEYS, 1, 0.75))


def ping_labels(words, W: int, H: int) -> list[dict]:
    """Marker labels of a planet ping from OCR words (text, x, y, w, h) of the whole frame.
    A label = a known deposit name (or any 4+ capital letters) with a distance just under it; a known name in
    capitals inside the middle of the view also counts on its own (the distance is often too small to read).
    Chat (mixed case, left side) and the HUD panels at the bottom are left out."""
    out, used = [], set()
    panel = [(x, y) for t, x, y, w, h in words if _panel_word(t)]     # mining panels / modules list
    for i, (t, x, y, w, h) in enumerate(words):
        if y > H * 0.70 or y < H * 0.06:
            continue
        letters = re.sub(r"[^A-Za-z]", "", t)
        if len(letters) < 3 or letters != letters.upper():
            continue
        name = _ping_name(t)
        km = _ping_km(t) if name == "UNKNOWN" else None          # 'UNKN06.7km': one merged word
        cx = x + w / 2
        if km is None:
            for j, (t2, x2, y2, w2, h2) in enumerate(words):
                if j == i or j in used:
                    continue
                if 0 < y2 - y <= max(h, 10) * 3.2 and abs((x2 + w2 / 2) - cx) <= max(w, 40) * 0.9:
                    km = _ping_km(t2)
                    if km is not None:
                        used.add(j)
                        break
        if name is None and (km is None or len(letters) < 4):
            continue
        if km is None and not (W * 0.2 <= cx <= W * 0.85 and y <= H * 0.62 and name):
            continue
        if km is None and any("%" in t2 and abs(y2 - y) < max(h, 10) and 0 < x - (x2 + w2) < 160
                              for t2, x2, y2, w2, h2 in words):
            continue                      # a row of the mining panel's composition ("5.76%  GOLD (ORE)  553")
        if km is None and any(abs(px - x) < 260 and abs(py - y) < 140 for px, py in panel):
            continue                      # the rock name in the RESULTS panel, or the fracture-mode header
        if km is None and name and name not in ("UNKNOWN",) and len(letters) < 4:
            continue
        label = name or letters.upper()
        if "(ORE)" in t.upper() or (name and re.sub(r"[^A-Z]", "", t.upper()).endswith(("ORE", "DRE")) and not name.endswith("ORE")) or (i + 1 < len(words) and re.sub(r"[^A-Z]", "", words[i + 1][0].upper()) in ("ORE", "RAW", "DRE")
                                     and abs(words[i + 1][2] - y) < h):
            label += " (ORE)" if "RAW" not in words[min(i + 1, len(words) - 1)][0].upper() else " (RAW)"
        out.append({"label": label, "km": km, "box": (int(x), int(y), int(x + w), int(y + h)), "known": name is not None})
    seen, uniq = set(), []
    for o in out:
        k = (o["label"], o["km"])
        if k not in seen:
            seen.add(k)
            uniq.append(o)
    return sorted(uniq, key=lambda o: (o["km"] is None, o["km"] or 0))


def label_text(label: str, km) -> str:
    nm = label.title().replace("(Ore)", "(ore)").replace("(Raw)", "(raw)")
    if km is None:
        return nm
    return f"{nm} · {km:.1f} km" if km >= 1 else f"{nm} · {km * 1000:.0f} m"


class SigReader:
    """Live signature reader: after a hit it searches a window around the last box first (the HUD moves
    with your head) and falls back to the full frame.
    What is shown never blanks on a miss: a reading stays "live" through short misses (live_grace_s),
    then shows as "held" until hold_s after it was last seen, unless a different valid value replaces it.
    A value is accepted from one frame (min_votes of the 6 OCR variants agree on an exact table value),
    or from two frames in a row that each nearly agree on the same value (>= 2 votes)."""

    def __init__(self, engine, sc: dict, table: dict | None = None):
        self.engine, self.sc = engine, sc
        self.table = table or load_signatures()
        self.last_pin = None          # full-frame coordinates of the last hit
        self.current = None           # last published payload
        self.seen_at = 0.0
        self.last_full = 0.0
        self.last_hit = False         # did the last poll() read a value
        self.weak_prev = None         # last nearly-agreed reading {value, votes, t, ...}
        self.cache: dict = {}         # OCR texts of number strips already read
        self.burst_until = float("-inf")  # time.time() until which a ping was just made (values are up ~1 s)
        self.last_raw: list = []      # every number the OCR made of each box in the last poll (sig.log)
        self.labels: dict = {}        # planet marker labels: name -> {label, km, box, t, n}
        self.last_labels: list = []   # labels read in the last poll (sig.log)

    @property
    def hold_s(self) -> float:
        return float(self.sc.get("hold_s", 20))

    def _window(self, W, H, scale):
        mx, my = self.sc.get("search_margin_px", [700, 400])
        x0, y0, x1, y1 = self.last_pin
        return (max(0, int(x0 - mx * scale)), max(0, int(y0 - my * scale)),
                min(W, int(x1 + mx * scale)), min(H, int(y1 + my * scale)))

    def _miss(self, now: float):
        """No value in this frame (or between frames): keep showing the last one; never blank before hold_s."""
        if not self.current:
            return None
        age = now - self.seen_at
        if age > self.hold_s:
            self.current, self.last_pin = None, None
        elif age > float(self.sc.get("live_grace_s", 1.5)):
            self.current = {**self.current, "state": "held", "ts": now, "age": round(age, 1)}
        # else: a short miss (head moving, ping fading in): leave it exactly as shown - no live/held flicker
        return self.current

    async def _labels(self, frame, now: float, W: int, H: int) -> list:
        """Planet ping: read the marker labels ("BERADOM 7.5km") from the band of the view where markers sit.
        Each marker is tracked by name and distance (several UNKNOWNs at 6 and 12 km are two markers); its
        distance is the median of its last 3 reads. A marker is shown once read in 2 frames (a name not in
        the list: 3); markers seen in the last label_keep_s stay listed, so nothing flips between frames."""
        from PIL import Image
        t0 = time.monotonic()
        # the band where markers are drawn, enlarged (the labels are ~13 px high at 1440p)
        x0, x1, y0, y1 = int(W * 0.12), int(W * 0.88), int(H * 0.05), int(H * 0.70)
        k = float(self.sc.get("label_zoom", 1.6))
        im = Image.fromarray(frame[y0:y1, x0:x1])
        if k != 1:
            im = im.resize((int(im.width * k), int(im.height * k)), Image.LANCZOS)
        words = [(t, x / k + x0, y / k + y0, w / k, h / k) for t, x, y, w, h in await self.engine.words(im, True)]
        got = ping_labels(words, W, H)
        self.last_labels = got
        keep = float(self.sc.get("label_keep_s", 8.0))
        ents = [e for e in self.labels.get("_list", []) if now - e["t"] <= keep]
        merged = []                       # the HUD often draws a label twice, slightly offset: one marker
        for g in got:
            b = g["label"].split(" (")[0]
            if not any(m["label"].split(" (")[0] == b and (m["km"] is None or g["km"] is None or
                       abs(m["km"] - g["km"]) <= max(0.4, 0.12 * g["km"])) and
                       abs(m["box"][0] - g["box"][0]) < 120 and abs(m["box"][1] - g["box"][1]) < 60 for m in merged):
                merged.append(g)
        for g in merged:
            base = g["label"].split(" (")[0]                   # 'GOLD' and 'GOLD (ORE)' are one marker
            same = [e for e in ents if e["base"] == base and e.get("seen") != now]
            km = g["km"]
            if km is None:                                     # no distance read: the nearest of that name
                e = min(same, key=lambda e: e["km"] if e["km"] is not None else 1e9) if same else None
            else:                                              # several markers of one name: by distance
                near = [e for e in same if e["km"] is None or abs(e["km"] - km) <= max(0.4, 0.12 * km)]
                e = min(near, key=lambda e: 0 if e["km"] is None else abs(e["km"] - km)) if near else None
            if e is None:
                e = {"base": base, "label": g["label"], "kms": [], "km": None, "n": 0, "known": False}
                ents.append(e)
            e["n"] += 1
            e["t"] = e["seen"] = now
            e["box"] = g["box"]
            e["known"] = e["known"] or bool(g.get("known"))
            if len(g["label"]) > len(e["label"]):
                e["label"] = g["label"]
            if km is not None:
                e["kms"] = (e["kms"] + [km])[-3:]
                e["km"] = sorted(e["kms"])[len(e["kms"]) // 2]    # median of the last 3: one misread can't move it
        self.labels["_list"] = ents

        def shown(e):
            if e["known"]:
                return e["n"] >= 2                             # two frames, so a one-off misread never shows
            u = e["base"]
            vowels = sum(c in "AEIOUY" for c in u) / max(1, len(u))
            return e["n"] >= 3 and len(u) >= 5 and vowels >= 0.25   # a name not in the list: 3 frames, word-like
        ok = []
        for e in sorted((e for e in ents if shown(e)), key=lambda e: -e["n"]):    # one line per marker
            if not any(o["base"] == e["base"] and (o["km"] is None) == (e["km"] is None) and
                       (e["km"] is None or abs(o["km"] - e["km"]) <= max(0.4, 0.12 * e["km"])) for o in ok):
                ok.append(e)
        if not got or not ok:
            return []
        ok.sort(key=lambda v: (v["base"] == "UNKNOWN", v["km"] is None, v["km"] or 0))
        ok = ok[:int(self.sc.get("label_max", 5))]
        ms = round((time.monotonic() - t0) * 1000)
        return [{"kind": "label", "value": None, "label": v["label"], "km": v["km"], "pin": v["box"],
                 "text": label_text(v["label"], v["km"]), "votes": v["n"], "ms": ms} for v in ok]

    def search_box(self, W: int, H: int) -> tuple[int, int, int, int]:
        """signature.search_region (reference pixels, scaled like region_ref) as x0,y0,x1,y1 on this frame;
        the whole frame when it is not set."""
        r = self.sc.get("search_region")
        if not isinstance(r, dict):
            return 0, 0, W, H
        try:
            sx, sy = W / float(r.get("ref_w", 2560)), H / float(r.get("ref_h", 1440))
            x0, y0 = max(0, int(r["x"] * sx)), max(0, int(r["y"] * sy))
            x1, y1 = min(W, int((r["x"] + r["w"]) * sx)), min(H, int((r["y"] + r["h"]) * sy))
        except (KeyError, TypeError, ValueError):
            return 0, 0, W, H
        return (x0, y0, x1, y1) if x1 - x0 >= 60 and y1 - y0 >= 30 else (0, 0, W, H)

    def tick(self, now: float | None = None):
        """Between reads (no new frame): a live reading becomes "held"; drop it after hold_s."""
        return self._miss(time.time() if now is None else now)

    async def poll(self, frame, now: float | None = None, in_burst: bool | None = None, labels: bool | None = None) -> dict:
        """frame: numpy RGB array of the whole screen. Returns the payload to show (may be a held one).
        in_burst: the frame was grabbed right after a ping (default: now <= burst_until)."""
        now = time.time() if now is None else now
        H, W = frame.shape[:2]
        scale = H / 1440
        res, where, weak = None, "full", []
        expect = self.current["found"][0].get("value") if self.current and self.current.get("found") else None
        in_burst = (now <= self.burst_until) if in_burst is None else in_burst
        labels = in_burst if labels is None else labels
        mv = int(self.sc.get("burst_min_votes", 2)) if in_burst else None
        bright = sig_bright_frame(frame) and bool(self.sc.get("bright", True))
        raw = []
        rx0, ry0, rx1, ry1 = self.search_box(W, H)
        if self.last_pin is not None:
            x0, y0, x1, y1 = self._window(W, H, scale)
            x0, y0, x1, y1 = max(x0, rx0), max(y0, ry0), min(x1, rx1), min(y1, ry1)
            if x1 - x0 < 40 or y1 - y0 < 20:
                x0, y0, x1, y1 = rx0, ry0, rx1, ry1
            res = await read_sig_frame(self.engine, frame[y0:y1, x0:x1], self.table, self.sc, (x0, y0), scale, self.cache,
                                       expect, mv, bright)
            raw += res.get("raw", [])
            where = "window"
            if not res["found"]:
                weak, res = res.get("weak", []), None
        if res is None:
            res = await read_sig_frame(self.engine, frame[ry0:ry1, rx0:rx1], self.table, self.sc, (rx0, ry0), scale,
                                       self.cache, expect, mv, bright)
            raw += res.get("raw", [])
            where = "full"
            self.last_full = now
        self.last_raw = raw
        found = res["found"]
        if found and all(f.get("unknown") for f in found) and not in_burst:
            found = []          # an off-table number only counts right after a ping (it could be other HUD text)
        if bright:
            where += " bright"
        weak = res.get("weak") or weak
        if not found and weak:
            w, p = weak[0], self.weak_prev
            if (p and p["value"] == w["value"] and p["_key"] != w["_key"]       # same value from a different-looking strip
                    and now - p["t"] <= float(self.sc.get("two_frame_s", 1.5))):
                found = [{**{k: v for k, v in w.items() if k != "_key"},
                          "votes": w["votes"] + p["votes"], "reads": w["reads"] + p["reads"], "frames": 2}]
                where += "+2 frames"
            self.weak_prev = {**w, "t": now}
        self.last_labels = []
        lab = self.sc.get("labels", "auto")       # auto: with Windows OCR only (full-frame Tesseract is far too slow)
        has_number = bool(self.current and any(f.get("value") for f in self.current.get("found", [])))
        # numbers first: labels are only a fallback, and never replace a number that is shown or held
        if not found and labels and not has_number and (lab is True or lab == "always" or (lab == "auto" and getattr(self.engine, "name", "") == "windows")):
            found = await self._labels(frame, now, W, H)
            if found:
                where = "labels" + (" bright" if bright else "")
        self.last_hit = bool(found)
        self.last_ms = res["ms"]
        if found:
            self.weak_prev = None
            self.last_pin = found[0]["pin"]
            self.seen_at = now
            self.current = {"state": "live", "ts": now, "seen": now, "found": found, "ms": res["ms"], "where": where,
                            "hold_s": self.hold_s}
            return self.current
        return self._miss(now)


class SigScheduler:
    """When to read the screen. keybind mode: read from the moment the ping bind goes down, then right after
    it is released read back to back (fast_hz) for fast_s, then at burst_hz until burst_s after the release;
    idle otherwise (or a slow fallback poll if no bind could be watched). The tablet's SCAN button = a release.
    poll mode: always at signature.hz.
    Scan mode (set_scan): also read continuously at signature.hz, in any trigger mode. The ping
    bind stays a fallback burst in every operator mode, including scan."""

    def __init__(self, sc: dict, watching: bool):
        t = sc.get("trigger", {}) or {}
        self.mode = "poll" if str(t.get("mode", "keybind")).lower() == "poll" else "keybind"
        self.burst_s = float(t.get("burst_s", 8.0))
        self.burst_period = 1 / max(0.5, float(t.get("burst_hz", 3.5)))
        self.fast_s = float(t.get("fast_s", 2.0))
        self.fast_period = 1 / max(1.0, float(t.get("fast_hz", 8.0)))
        self.read_on_press = bool(t.get("read_on_press", True))
        self.press_s = float(t.get("press_max_s", 8.0))
        self.extra = sorted(float(x) for x in t.get("after_release_s", []) or [])
        # back-to-back grabs (into a buffer, OCR'd newest first, the rest after) from the press until dense_s
        # after the release: the value is only on screen for about a second
        self.dense = bool(t.get("dense", True))
        self.dense_s = float(t.get("dense_s", 1.8))
        self.dense_until = -1e9
        self.poll_period = 1 / max(0.2, float(sc.get("hz", 3.0)))
        fb = float(t.get("fallback_poll_s", 2.0))
        self.idle_period = (self.poll_period if self.mode == "poll" else
                            None if watching else (fb if fb > 0 else None))
        self.start = self.until = self.fast_until = -1e9
        self.pending: list[float] = []
        self.last = -1e9
        self.why, self.phase = "", ""
        self.scan_on = False

    def burst(self, now: float, why: str = "", phase: str = "release") -> bool:
        """phase: "press" (bind went down) or "release" (bind released / SCAN button). -> False if ignored."""
        if phase == "press":
            if not self.read_on_press:
                return False
            self.until = self.fast_until = now + self.press_s
            self.dense_until = now + self.press_s
        else:
            self.until, self.fast_until = now + self.burst_s, now + self.fast_s
            self.dense_until = now + self.dense_s
        self.start, self.why, self.phase = now, why, phase
        self.pending = sorted([now] + [now + x for x in self.extra])     # first read: right now
        return True

    def bursting(self, now: float) -> bool:
        return self.start <= now <= self.until

    def dense_now(self, now: float) -> bool:
        return self.dense and self.start <= now <= self.dense_until

    def period(self, now: float) -> float:
        return self.fast_period if now <= self.fast_until else self.burst_period

    def set_scan(self, on: bool) -> bool:
        """Continuous reads while Scanning Operator Mode is on. Does not start or cancel a ping burst."""
        on = bool(on)
        if on == self.scan_on:
            return False
        self.scan_on = on
        if on:
            self.last = -1e9          # read immediately when scan mode turns on
        return True

    def due(self, now: float) -> bool:
        if self.pending and self.pending[0] <= now:
            return True
        if self.start <= now <= self.until and now - self.last >= self.period(now) - 1e-6:
            return True
        if self.scan_on and now - self.last >= self.poll_period - 1e-6:
            return True
        return self.idle_period is not None and now - self.last >= self.idle_period - 1e-6

    def next_in(self, now: float) -> float:
        """Seconds until the next read is due (for the loop's sleep)."""
        cands = [p - now for p in self.pending]
        if self.start <= now <= self.until:
            cands.append(self.last + self.period(now) - now)
        if self.scan_on:
            cands.append(self.last + self.poll_period - now)
        if self.idle_period is not None:
            cands.append(self.last + self.idle_period - now)
        return max(0.0, min(cands)) if cands else 1.0

    def polled(self, now: float):
        self.last = now
        self.pending = [t for t in self.pending if t > now]


class BurstTimer:
    """Timing of one ping, for diagnosis: trigger -> first frame grabbed -> first value read -> pushed to the
    tablet (ms). One line per ping to the bridge console and appended to signature.timing_log (sig.log)."""

    def __init__(self, path: Path | None):
        self.path, self.rec = path, None
        self.lines: list[str] = []

    def start(self, now: float, why: str, phase: str, showing: str | None):
        if phase == "release" and self.rec and self.rec["why"] == why and self.rec["phase"] == "press":
            r = self.rec                       # the release of the press we're already timing
            r.update(phase="release", release=now, rf=None, rr=None, rp=None, rframes=0, rhits=0)
            return
        self.finish()
        self.rec = {"why": why, "phase": phase, "t0": now, "release": now if phase != "press" else None,
                    "f": None, "r": None, "p": None, "rf": None, "rr": None, "rp": None, "showing": showing,
                    "frames": 0, "hits": 0, "rframes": 0, "rhits": 0, "read_ms": [], "value": None, "where": "",
                    "raw": {}, "late": 0}

    def frame(self, now: float):
        r = self.rec
        if not r:
            return
        r["frames"] += 1
        r["frame_after_release"] = r["release"] is not None
        if r["f"] is None:
            r["f"] = now
        if r["release"] is not None:
            r["rframes"] += 1
            if r["rf"] is None:
                r["rf"] = now

    def saw(self, raw: list, labels: list | None = None):
        """Every number the OCR made of the signature boxes (in the table or not), for the log:
        value -> number of frames it was read in; and planet marker labels read (label -> frames)."""
        r = self.rec
        if not r:
            return
        for g in labels or []:
            k = label_text(g["label"], g["km"])
            r.setdefault("labels", {})[k] = r.setdefault("labels", {}).get(k, 0) + 1
        for box in raw or []:
            for v in box:           # frames in which the OCR made this number of a box
                r["raw"][v] = r["raw"].get(v, 0) + 1

    def read(self, now: float, hit: bool, ms: float, value=None, where="", late: bool = False):
        r = self.rec
        if not r:
            return
        r["read_ms"].append(ms)
        if late:
            r["late"] += 1
        if not hit:
            return
        r["hits"] += 1
        if r["r"] is None or (r["release"] is not None and r.get("frame_after_release") and r["rr"] is None):
            r["value"], r["where"] = value, where       # the first reading (after the release, if any)
        if r["r"] is None:
            r["r"] = now
        if r["release"] is not None and r.get("frame_after_release"):
            r["rhits"] += 1
            if r["rr"] is None:
                r["rr"] = now

    def pushed(self, now: float, showing: bool):
        """showing: the tablet now has a value (sent now, or already there and unchanged)."""
        r = self.rec
        if not r or not showing:
            return
        if r["p"] is None and r["r"] is not None:
            r["p"] = now
        if r["release"] is not None and r["rp"] is None and r["rr"] is not None and r.get("frame_after_release"):
            r["rp"] = now

    def finish(self):
        r, self.rec = self.rec, None
        if not r:
            return None
        ms = lambda a, b: "-" if a is None or b is None else f"+{(a - b) * 1000:.0f} ms"   # noqa: E731
        if r["release"] is not None and r["phase"] == "release" and r["release"] != r["t0"]:
            head = f"ping {r['why']} (held {(r['release'] - r['t0']) * 1000:.0f} ms)"
            press = (f" | from press: first read {ms(r['r'], r['t0'])}" if r["r"] is not None and
                     (r["rr"] is None or r["r"] < r["release"]) else "")
            base, f, rd, p, fr, hi = r["release"], r["rf"], r["rr"], r["rp"], r["rframes"], r["rhits"]
            label = "release"
        else:
            head, press = f"ping {r['why']}", ""
            base, f, rd, p, fr, hi = r["t0"], r["f"], r["r"], r["p"], r["frames"], r["hits"]
            label = "press (not released yet)" if r["phase"] == "press" else ("SCAN button" if r["why"] == "tablet" else "release")
        rm = r["read_ms"]
        val = ((f"{r['value']:,}" if isinstance(r["value"], int) else str(r["value"])) + f" ({r['where']})"
               if r["value"] else "no value read")
        late = f" ({r['late']} buffered frames read late)" if r["late"] else ""
        rawt = ", ".join(f"{v:,}×{n}" for v, n in sorted(r["raw"].items(), key=lambda kv: -kv[1])[:8])
        line = (f"{head}: {label} -> first frame {ms(f, base)} -> first read {ms(rd, base)} -> pushed {ms(p, base)}"
                f"{press} | {val} | {fr} frames, {hi} with a value, read {(sum(rm) / len(rm)) if rm else 0:.0f} ms avg"
                f"{'' if not rm else f' / {max(rm):.0f} max'}"
                f"{late}"
                f" | OCR saw (value×box reads): {rawt or 'no number'}"
                f"{' | marker labels (frames): ' + ', '.join(f'{k}×{n}' for k, n in r['labels'].items()) if r.get('labels') else ''}"
                f"{' | was showing ' + r['showing'] if r['showing'] else ''}")
        log.info("signature timing: %s", line)
        self.lines.append(line)
        if self.path:
            try:
                with open(self.path, "a", encoding="utf-8") as fh:
                    fh.write(time.strftime("%Y-%m-%d %H:%M:%S ") + line + "\n")
            except OSError as e:
                log.warning("can't write %s: %s", self.path, e)
        return line


def bright_panel_hint(frame, box) -> str | None:
    """No panel could be read: is that because a panel-like block of HUD sits on a bright background
    around the RESULTS box? (bright area + a long HUD rule line in the hue mask + a sane amount of ink).
    Never a reading - only the reason to show instead of nothing."""
    np = _np()
    if not box:
        return None
    W, H = frame.size
    s = H / 1440
    x, y, w, h = box
    m = int(40 * s)
    crop = frame.crop((max(0, x - m), max(0, y - m), min(W, x + w + m), min(H, y + h + m)))
    if not bright_background(crop):
        return None
    (i, j) = hue_pairs(crop, 1)[0]
    ink = hud_mask(crop, ("hue", i, j, 0.06, False))
    if not 0.02 <= float(ink.mean()) <= 0.30:
        return None
    need = int(0.6 * 212 * s)
    for row in ink:
        d = np.diff(np.concatenate(([0], row.astype(np.int8), [0])))
        starts, ends = np.nonzero(d == 1)[0], np.nonzero(d == -1)[0]
        if len(starts) and int((ends - starts).max()) >= need:
            return ("a mining HUD panel seems to be on screen, but the background behind it is too bright to read "
                    "it reliably (sunlit sand/snow). Nothing is guessed - turn so the panel sits over darker "
                    "ground or rock, or use the INFO panel.")
    return None


def _bright_ok(scan: dict) -> bool:
    """A RESULTS read on a bright background is only used when the core is confirmed: mass and resistance
    read and agreed on, and the ore % adding up."""
    U = scan.get("unsure") or {}
    if scan.get("mass") is None or scan.get("res") is None or "mass" in U or "res" in U:
        return False
    pcts = [o.get("pct") for o in scan.get("ores") or []]
    return bool(pcts) and None not in pcts and abs(sum(pcts) - 100) <= 0.1


class PanelReader:
    """One screen frame at a time -> the mining scan to show. Finds the RESULTS panel and the target INFO panel
    by their labels (they move with head tracking), reads whichever shows data (RESULTS first: it has mass,
    resistance and SCU), and only re-searches the screen when a panel is lost (anchor_search_s) or now and then
    while one is shown (anchor_refresh_s)."""

    def __init__(self, engine, cfg: dict):
        self.engine, self.cfg = engine, cfg
        self.auto = str(cfg.get("anchor", "auto")).lower() != "fixed"
        self.boxes: dict = {"results": None, "info": None}
        self.titled = False                # results box came from the SCAN RESULTS title (spooner_find_results)
        self.last_search = -1e9
        self.hash = {"results": None, "info": None}
        self.shown = None                  # source of what is shown ("results" / "info") or None
        self.last_results = None           # (scan, time) of the last RESULTS read, to fill mass/res for INFO
        self.searches = 0
        self.unreadable = None             # why nothing could be read although a panel seems to be there
        self.last_reject = None            # short reason the last frame did not become a card
        self.last_ocr = ""                 # raw colour/layout OCR text from the last read attempt
        self.last_partial = None           # last scan dict, even if incomplete

    @staticmethod
    def _hash(img):
        return img.resize((32, 40)).convert("L").tobytes()

    def _crop(self, frame, box):
        x, y, w, h = box
        return frame.crop((x, y, x + w, y + h))

    def _note_read(self, img, header, scan):
        """Remember why a frame was kept or dropped, for a failed-ping card."""
        self.last_partial = scan if isinstance(scan, dict) else None
        self.last_ocr = (scan or {}).get("ocr") or self.last_ocr or ""
        if isinstance(scan, dict) and (scan.get("mass") is not None or scan.get("ores")):
            if scan.get("bright") and not _bright_ok(scan):
                self.last_reject = "bright-background parse was not confirmed"
            else:
                self.last_reject = None
            return
        if not header:
            self.last_reject = "no RESULTS header (and no mass / ore rows)"
        elif isinstance(scan, dict) and scan.get("problems") == ["layout"]:
            self.last_reject = "layout not read" + (f" (OCR: {self.last_ocr})" if self.last_ocr else "")
        else:
            self.last_reject = "OCR ran but no mass and no ore rows"

    async def search(self, frame, now: float):
        self.last_search = now
        self.searches += 1
        found = await find_panels(self.engine, frame, self.cfg)
        if found.get("results"):
            self.titled = found.get("via") == "spooner-title"
        tol = 6 * frame.size[1] / 1440
        for k in ("results", "info"):
            if found.get(k):
                old = self.boxes[k]
                if old and all(abs(p - q) <= tol for p, q in zip(old, found[k])):
                    continue                    # OCR jitter of a pixel or two: keep the box (and its cached read)
                self.hash[k] = None
                self.boxes[k] = found[k]
            elif k == "info":
                self.boxes[k] = None
        return found

    async def _spooner_fallback(self, frame, now):
        if not self.cfg.get("spooner_reader", True):
            return None
        if now - getattr(self, "_last_spooner", -1e9) < float(self.cfg.get("spooner_cooldown_s", 4.0)):
            return None
        self._last_spooner = now
        try:
            import spooner5
            title = await spooner5.spooner_title_lines(self.engine, frame, self.cfg)
            if not title:
                return None
            scan = await asyncio.to_thread(spooner5.spooner_read5, frame, title)
            if isinstance(scan, dict) and (scan.get("mass") is not None or scan.get("ores")):
                scan.setdefault("unsure", {})
                scan["source"] = "results"
                scan["via"] = "spooner5"
                self.last_results = (scan, now)
                return scan
        except Exception as e:
            log.debug("spooner5 fallback failed: %s", e)
        return None

    async def _results(self, frame, now):
        box = self.boxes["results"]
        if not box:
            return None, False
        img = self._crop(frame, box)
        if not await asyncio.to_thread(has_text, img) and not self.titled:
            # a crop anchored on the SCAN RESULTS title itself (Spooner-style find) is read anyway:
            # on bright sunlit rock the ink test sees one blob, not separate text rows
            self.hash["results"] = None
            self.last_reject = "has_text failed (crop does not look like a RESULTS panel)"
            return None, False
        hsh = self._hash(img)
        if hsh == self.hash["results"] and self.shown == "results":
            return "same", True
        header = await has_results_header(self.engine, img, cfg=self.cfg)
        if not header:
            # still try a full read: Windows colour OCR often gets values even when the header word
            # was cut off or a binary header pass was empty
            scan = await read_panel(self.engine, img, self.cfg)
            self._note_read(img, header, scan)
            if scan.get("mass") is not None or scan.get("ores"):
                if scan.get("bright") and not _bright_ok(scan):
                    return None, True
                scan["source"] = "results"
                self.hash["results"] = hsh
                self.last_results = (scan, now)
                return scan, True
            sp_scan = await self._spooner_fallback(frame, now)
            if sp_scan:
                self.hash["results"] = hsh
                return sp_scan, True
            self.hash["results"] = None
            return None, False
        self.hash["results"] = hsh
        scan = await read_panel(self.engine, img, self.cfg)
        self._note_read(img, True, scan)
        if scan.get("bright") and not _bright_ok(scan):
            # on sunlit sand the OCR makes things up more often than not: show nothing rather than
            # half-read numbers (the "can't read" hint says why)
            log.debug("bright background: RESULTS read rejected %s", {k: scan.get(k) for k in ("mass", "res", "problems")})
            self.last_reject = "bright-background parse was not confirmed"
            return None, True
        if scan.get("mass") is not None or scan.get("ores"):
            scan["source"] = "results"
            self.last_results = (scan, now)
            return scan, True
        sp_scan = await self._spooner_fallback(frame, now)
        if sp_scan:
            return sp_scan, True
        self.last_reject = "OCR ran but no mass and no ore rows"
        return None, True

    async def _info(self, frame, now):
        box = self.boxes["info"]
        if not box or not self.cfg.get("info_panel", True):
            return None
        img = self._crop(frame, box)
        hsh = self._hash(img)
        if hsh == self.hash["info"] and self.shown == "info":
            return "same"
        self.hash["info"] = hsh
        scan = await read_info(self.engine, img, self.cfg)
        if not (scan.get("ores") or scan.get("mass")):
            return None
        lr = self.last_results
        base = lambda n: re.sub(r"\s*\((ORE|RAW)\)$", "", n or "")      # noqa: E731
        if lr and now - lr[1] < 180 and base(lr[0].get("rock")) == base(scan.get("rock")):
            for k in ("mass", "res", "inst", "difficulty"):     # same rock scanned a moment ago: use its numbers
                if scan.get(k) is None and lr[0].get(k) is not None:
                    scan[k] = lr[0][k]
                    scan.setdefault("from_scan", []).append(k)
        return scan

    async def step(self, frame, now: float | None = None, _again: bool = True):
        """frame: PIL RGB image of the whole screen. -> scan dict, "same" (keep showing) or None (nothing)."""
        now = time.monotonic() if now is None else now
        if _again:
            frame = stretch_levels(frame, self.cfg)
        W, H = frame.size
        if self.boxes["results"] is None:
            self.boxes["results"] = region_for(self.cfg, W, H)           # first guess: the configured region
        got, header = await self._results(frame, now)
        if got is None:
            got = await self._info(frame, now)
        if got is None and self.auto and now - self.last_search >= float(self.cfg.get("anchor_search_s", 2.5)):
            before = dict(self.boxes)
            await self.search(frame, now)
            if _again and self.boxes != before:
                return await self.step(frame, now, _again=False)       # read the panel where it is now
        elif got is not None and self.auto and now - self.last_search >= float(self.cfg.get("anchor_refresh_s", 6.0)):
            await self.search(frame, now)                               # follow the head for the next frame
        if got not in (None, "same"):
            self.shown = got.get("source")
            self.unreadable = None
        elif got is None:
            self.shown = None
            if self.auto and self.cfg.get("bright_hint", True) and (self.searches <= 1 or self.last_search == now):
                self.unreadable = await asyncio.to_thread(bright_panel_hint, frame, self.boxes.get("results"))
        return got


# --------------------------------------------------------------------------- live loop (bridge)
class OreHold:
    """Steadies what the ore card shows (no flashing or flip-flopping between frames):
    - the last complete good read stays up; a read that disagrees with it only replaces it when a
      *matching* new read comes confirm_frames (2) in a row, or at once when it's clearly another rock
      (different rock name, or mass off by more than new_rock_mass, 25 %);
    - numeric "same" / "matching" uses a tolerance (mass, resistance, instability, ore %), not exact
      equality, so OCR jitter (30996 / 30986 / 31010) counts as one reading instead of never confirming;
    - a read that only adds what was missing (same numbers within tolerance, more filled in) replaces it at once;
      a jittered re-read with the same fill keeps the value already on the card (no flashing);
    - an INFO-panel read doesn't replace a RESULTS read seen in the last results_hold_s (4 s): no
      RESULTS <-> INFO swapping frame to frame;
    - frames with nothing readable keep the card; "HUD NOT READABLE" only after reads have failed for
      unreadable_after_s (2.5 s) with the bright-background hint still seen (hint_recent_s), and the card is cleared only
      after clear_after_s (6 s) without any read."""

    def __init__(self, cfg: dict | None = None):
        c = (cfg or {}).get("hold", {}) or {}
        self.confirm = int(c.get("confirm_frames", 2))
        self.new_rock = float(c.get("new_rock_mass", 0.25))
        self.mass_rel = float(c.get("mass_rel", 0.01))       # 1 %
        self.mass_abs = float(c.get("mass_abs", 15))         # or 15 kg
        self.res_abs = float(c.get("res_abs", 1.0))          # resistance points
        self.inst_rel = float(c.get("inst_rel", 0.02))
        self.inst_abs = float(c.get("inst_abs", 1.0))
        self.pct_abs = float(c.get("pct_abs", 0.5))          # ore % points
        self.results_hold = float(c.get("results_hold_s", 4.0))
        self.unreadable_after = float(c.get("unreadable_after_s", 2.5))
        self.clear_after = float(c.get("clear_after_s", 6.0))
        self.hint_recent = float(c.get("hint_recent_s", 1.5))   # the bright hint must still be showing
        self.shown = None          # scan dict on the card
        self.state = "none"        # "scan" | "unreadable" | "none"
        self.last_ok = -1e9        # last frame that read (or confirmed) something
        self.last_results = -1e9   # last time a RESULTS read was shown/confirmed
        self.hint_t = -1e9
        self.fail_since = None     # first frame of the current run of frames that read nothing
        self.pending, self.pending_n = None, 0
        self.log: list = []        # (now, what) for tests / diagnosis

    @staticmethod
    def _base(n):
        return re.sub(r"\s*\((ORE|RAW)\)$", "", str(n or "")).strip().upper()

    @classmethod
    def key(cls, s: dict):
        return (cls._base(s.get("rock")), s.get("mass"), s.get("res"),
                tuple(round(float(p), 1) if p is not None else None for p, n, q in ore_rows(s)))

    @staticmethod
    def _near(a, b, rel: float, abs_tol: float) -> bool:
        """True if either value is missing, or they are within max(abs_tol, rel * larger)."""
        if a is None or b is None:
            return True
        a, b = float(a), float(b)
        return abs(a - b) <= max(float(abs_tol), float(rel) * max(abs(a), abs(b), 1e-9))

    def _agrees(self, new: dict, old: dict) -> bool:
        """new has nothing that contradicts old (it may fill in what old was missing).
        Mass / resistance / instability / ore % compare with a tolerance so OCR jitter is not a conflict."""
        if self._base(new.get("rock")) and self._base(old.get("rock")) and self._base(new.get("rock")) != self._base(old.get("rock")):
            return False
        if not self._near(new.get("mass"), old.get("mass"), self.mass_rel, self.mass_abs):
            return False
        if not self._near(new.get("res"), old.get("res"), 0.0, self.res_abs):
            return False
        if not self._near(new.get("inst"), old.get("inst"), self.inst_rel, self.inst_abs):
            return False
        po = [p for p, n, q in ore_rows(old)]
        pn = [p for p, n, q in ore_rows(new)]
        if po and pn:
            if len(po) != len(pn):
                return False
            if any(not self._near(a, b, 0.0, self.pct_abs) for a, b in zip(po, pn)):
                return False
        return True

    def _filled(self, s: dict) -> int:
        return sum(s.get(k) is not None for k in ("mass", "res", "inst", "rock")) + len(s.get("ores") or [])

    def _other_rock(self, new: dict, old: dict) -> bool:
        a, b = self._base(new.get("rock")), self._base(old.get("rock"))
        if a and b and a != b:
            return True
        m1, m0 = new.get("mass"), old.get("mass")
        return bool(m1 and m0 and abs(m1 - m0) > self.new_rock * max(m0, m1))

    def feed(self, got, hint: str | None, now: float):
        """got: scan dict, "same" or None from PanelReader.step; hint: its unreadable text.
        -> ("scan", scan) / ("unreadable", text) / ("none", None) to publish, or None (leave the card)."""
        if hint:
            self.hint_t = now
        if got is not None:
            self.fail_since = None
        elif self.fail_since is None:
            self.fail_since = now
        if got == "same":
            self.last_ok = now
            if self.shown and self.shown.get("source") == "results":
                self.last_results = now
            return None
        if isinstance(got, dict):
            src = got.get("source", "results")
            old = self.shown if self.state == "scan" else None
            if old is not None and src == "info" and old.get("source") == "results" and now - self.last_results < self.results_hold:
                self.last_ok = now                  # the INFO panel is up too; keep the RESULTS read
                return None
            accept = (old is None or self._other_rock(got, old)
                      or (self._agrees(got, old) and self._filled(got) > self._filled(old)))
            if not accept and old is not None and self._agrees(got, old):
                self.last_ok = now                  # same rock within tolerance (jitter or less complete): keep what's shown
                return None
            if not accept:
                if self.pending is not None and self._agrees(got, self.pending) and self._agrees(self.pending, got):
                    self.pending_n += 1
                else:
                    self.pending, self.pending_n = got, 1
                if self.pending_n >= self.confirm:
                    accept = True
                else:
                    self.log.append((now, "pending"))
                    self.last_ok = now
                    return None
            self.pending, self.pending_n = None, 0
            self.last_ok = now
            if src == "results":
                self.last_results = now
            changed = self.state != "scan" or old is None or self.key(got) != self.key(old) or got != old
            self.shown, self.state = got, "scan"
            self.log.append((now, "scan"))
            return ("scan", got) if changed else None
        # nothing read this frame
        self.pending, self.pending_n = None, 0
        idle = now - max(self.last_ok, self.fail_since)   # also at start-up: a single bad frame isn't enough
        if self.state != "unreadable" and idle >= self.unreadable_after and now - self.hint_t <= self.hint_recent and self.hint_t > self.last_ok:
            self.state = "unreadable"
            self.log.append((now, "unreadable"))
            return ("unreadable", hint or "the panel can't be read here")
        if self.state != "none" and now - self.last_ok >= self.clear_after and idle >= self.clear_after and now - self.hint_t > self.clear_after:
            self.state, self.shown = "none", None
            self.log.append((now, "none"))
            return ("none", None)
        return None


def pick_burst(scans, cfg: dict | None = None):
    """Choose the parse to show from a ping burst.
    Mid-flicker / empty reads should already have been dropped. Cluster remaining scans with the
    same tolerance as OreHold; prefer a value that agrees on 2+ frames; if two different rocks
    appear, take the majority cluster, then the most complete parse in it."""
    hold = OreHold(cfg)
    usable = [s for s in (scans or []) if isinstance(s, dict) and (s.get("mass") is not None or s.get("ores"))]
    if not usable:
        return None
    clusters: list[list] = []
    for s in usable:
        for c in clusters:
            if hold._agrees(s, c[0]) and hold._agrees(c[0], s) and not hold._other_rock(s, c[0]):
                c.append(s)
                break
        else:
            clusters.append([s])
    confirmed = [c for c in clusters if len(c) >= 2]
    pool = confirmed if confirmed else clusters

    def ck(c):
        return (len(c), max(OreScanner.score_scan(s) if hasattr(OreScanner, "score_scan") else 0 for s in c),
                max(hold._filled(s) for s in c))
    # score_scan is on the class defined below; at call time it exists. Use a local fallback at import? 
    best = max(pool, key=ck)
    return max(best, key=lambda s: (score_scan_of(s), hold._filled(s)))


def score_scan_of(got) -> float:
    if not isinstance(got, dict):
        return -1.0
    n = 0.0
    if got.get("source") == "results":
        n += 20
    if got.get("mass") is not None:
        n += 8
        if mass_ok(got.get("mass"), got.get("ocr") or ""):
            n += 6
            if int(round(float(got["mass"]))) >= 10000:
                n += 4
        else:
            n -= 12
    if got.get("res") is not None:
        n += 8
    if got.get("rock"):
        n += 3
    if got.get("inst") is not None:
        n += 2
    n += min(6, 2 * len(got.get("ores") or []))
    n -= len(got.get("problems") or [])
    n -= 0.5 * len(got.get("unsure") or {})
    u = (got.get("unsure") or {}).get("mass") or ""
    if "digit" in u.lower() or "unclear" in u.lower() or "implausible" in u.lower():
        n -= 12
    return n


class OreScanner:
    def __init__(self, hub, cfg_path: Path | None = None, image: str | None = None):
        self.hub = hub
        self.image = image   # test mode: read this screenshot instead of the screen
        self.cfg = load_config(cfg_path)
        self.gear = load_json(HERE / "mining_gear.json", {})
        self.prices = load_json(HERE / "ore_prices.json", {"prices": {}})
        self.last_sig = None

    def publish(self, payload: dict):
        self.hub.ore = payload
        self.hub.broadcast({"type": "ore", "ore": payload})

    async def run(self):
        try:
            from PIL import Image
            engine = make_engine(self.cfg)
            if self.image:
                return await self.run_image(engine)
            import mss
        except Exception as e:
            msg = f"ore OCR off: {e}. Install: .venv\\Scripts\\python.exe -m pip install -r requirements-ore.txt"
            log.warning(msg)
            self.hub.meta["ore_ocr"] = msg
            self.publish({"state": "error", "text": msg})
            return
        self.hub.meta["ore_ocr"] = f"on ({engine.name} OCR)"
        log.info("ore OCR running with %s OCR", engine.name)
        if self.cfg.get("_migrated"):
            log.info("ore_config.json: %s", self.cfg["_migrated"])
        # Signature reader gets its own OCR engine + the main asyncio loop. Ore OCR runs on a
        # dedicated thread/loop so a ping burst does not share the WinRT engine or block sig reads.
        sig_engine = engine
        if self.cfg.get("signature", {}).get("enabled"):
            try:
                sig_engine = make_engine(self.cfg)
            except Exception:
                sig_engine = engine
            self.sig_task = asyncio.create_task(self.run_signatures(sig_engine, mss))
        elif self.ore_trigger_ping():
            self.sig_task = asyncio.create_task(self.run_ore_ping_watch())
        import threading
        from concurrent.futures import ThreadPoolExecutor
        self._ore_ocr_loop = None
        ready = threading.Event()

        def _ore_ocr_thread():
            loop_t = asyncio.new_event_loop()
            asyncio.set_event_loop(loop_t)
            self._ore_ocr_loop = loop_t
            ready.set()
            loop_t.run_forever()

        threading.Thread(target=_ore_ocr_thread, name="oreocr", daemon=True).start()
        ready.wait(2.0)
        pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="oregrab")
        loop = asyncio.get_running_loop()
        g = {}

        def grab():
            if "sct" not in g:
                g["sct"] = mss.mss()
                g["mon"], g["why"] = pick_monitor(g["sct"].monitors, self.cfg.get("monitor", "game"), game_window_rect(),
                                             bool(self.cfg.get("monitor_strict", False)))
                g["checked"] = time.monotonic()
                log.info("ore OCR: capturing %s", g["why"])
            elif str(self.cfg.get("monitor", "game")).lower() == "game" and time.monotonic() - g["checked"] > 5:
                g["checked"] = time.monotonic()
                mon, why = pick_monitor(g["sct"].monitors, "game", game_window_rect())
                if mon != g["mon"]:
                    g["mon"] = mon
                    log.info("ore OCR: capturing %s", why)
            shot = g["sct"].grab(g["mon"])
            return Image.frombytes("RGB", shot.size, shot.rgb)

        log.info("ore OCR: capture during the ping window, OCR afterwards on a dedicated thread")
        await self.ore_loop(lambda: loop.run_in_executor(pool, grab), PanelReader(engine, self.cfg))

    def operator_mode(self):
        """5.0 telemetry actor.state.operatorMode -> 'MINING' / 'SCANNING' / ... or None if not sent."""
        op = operator_mode_of(getattr(self.hub, "state", None) or {})
        if op is None:                          # no telemetry (PTU service off): the dash's manual FLIGHT/MINING toggle
            return getattr(self.hub, "manual_mode", None)
        return op

    def ore_auto_on(self) -> bool:
        """Read the RESULTS panel without needing a ping: ore_auto = "on" always, "off" never,
        "auto" (default) only while the dash's manual mode is in charge (no operatorMode from the game)."""
        mode = str(self.cfg.get("ore_auto", "auto")).lower()
        if mode in ("on", "always", "true"):
            return True
        if mode in ("off", "never", "false"):
            return False
        return operator_mode_of(getattr(self.hub, "state", None) or {}) is None \
            and getattr(self.hub, "manual_mode", None) == "MINING"

    def hud_paused_by_game(self) -> bool:
        return menu_or_not_ingame(getattr(self.hub, "state", None) or {})

    def ore_active(self) -> bool:
        """The ore advisor only grabs and OCRs while mining mode is on (the mining-mode key / joystick bind,
        the dash's MODE or MINE layout button; off on leaving the seat). ore_config "ore_gate": "always"
        reads all the time; without mining-mode tracking (hub.mine missing) it reads all the time too.
        This gate is mining-only and must never start or stop the signature reader (scan mode is separate)."""
        if self.hud_paused_by_game():
            return False
        if str(self.cfg.get("ore_gate", "minemode")).lower() == "always":
            return True
        op = self.operator_mode()
        if op is not None:                      # 5.0: the game tells us
            return op == "MINING"
        mine = getattr(self.hub, "mine", None)
        return mine is None or bool(getattr(mine, "on", False))

    def scan_active(self) -> bool:
        """Scanning Operator Mode is on. Independent of ore_active() / mining mode."""
        if self.hud_paused_by_game():
            return False
        op = operator_mode_of(getattr(self.hub, "state", None) or {})      # telemetry only (not the manual toggle)
        if op is not None:
            return op == "SCANNING"
        mine = getattr(self.hub, "mine", None)
        return bool(mine) and getattr(mine, "mode", None) == "scan"

    def ore_trigger_ping(self) -> bool:
        """Default: the RESULTS panel is read only after a ping, not polled continuously."""
        return str(self.cfg.get("ore_trigger", "ping")).lower() != "always"

    def ore_ping(self, why: str = "ping", phase: str = "release") -> bool:
        """Start a short RESULTS-panel burst (v_invoke_ping / the same bind the signature reader uses).
        Ignored when mining mode is off. -> True if a burst was armed."""
        if not self.ore_active():
            return False
        self._burst_auto = (why == "auto")      # an automatic read stays quiet when no panel is on screen
        now = time.monotonic()
        self._ore_burst_start = now
        self._ore_burst_until = now + float(self.cfg.get("ore_burst_s", 2.5))
        self._burst_attempts = 0
        self._burst_kept = 0
        self._ore_burst_why = f"{why} {phase}".strip()
        ev = getattr(self, "ore_wake", None)
        if ev is not None:
            ev.set()
        log.info("ore OCR: ping burst (%s)", self._ore_burst_why)
        return True

    def ore_bursting(self, now: float | None = None) -> bool:
        """True during the capture window only. OCR of those frames runs after the window closes."""
        now = time.monotonic() if now is None else now
        return now <= float(getattr(self, "_ore_burst_until", -1e9))

    @staticmethod
    def score_scan(got) -> float:
        """Higher is a more complete RESULTS parse. Non-dicts score -1."""
        return score_scan_of(got)

    def ore_miss(self, reader, last, burst_got) -> dict:
        """Payload when a ping burst produced no usable parse: say why, keep any partial and the last good read."""
        why = getattr(reader, "last_reject", None) or "no parse"
        ocr = getattr(reader, "last_ocr", "") or ""
        partial = getattr(reader, "last_partial", None)
        n = len(burst_got or [])
        nf = int(getattr(self, "_burst_flicker", 0) or 0)
        na = int(getattr(self, "_burst_attempts", 0) or 0)
        if why == "no parse":
            if n == 0 and na == 0 and nf:
                why = f"no parse ({nf} flicker dropped, no OCR attempted)"
            elif n == 0 and na == 0:
                why = "no parse (no frame finished before the burst ended)"
            elif n == 0:
                why = f"no parse ({na} frames tried, {nf} flicker dropped)"
        if not isinstance(partial, dict):
            partial = None
        bits = []
        if isinstance(partial, dict):
            if partial.get("rock"):
                bits.append(str(partial["rock"]))
            if partial.get("mass") is not None:
                bits.append(f"{partial['mass']} kg")
            if partial.get("res") is not None:
                bits.append(f"{partial['res']}% RES")
        text = why
        if bits:
            text = f"{why} — partial: {', '.join(bits)}"
        if ocr and ocr not in text:
            text = f"{text}. OCR: {ocr}" if text else f"OCR: {ocr}"
        if not text:
            text = "The RESULTS panel could not be parsed. Ping again?"
        return {"state": "miss", "ts": time.time(), "why": why, "text": text, "ocr": ocr,
                "partial": partial, "frames": len(burst_got or []),
                "last": last and {**last, "stale": True}}

    def ore_log(self, line: str):
        """Append one line to ore.log (same folder convention as sig.log)."""
        path = str(self.cfg.get("ore_log", "ore.log") or "")
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        msg = f"{stamp} {line}"
        if not path:
            return
        try:
            p = Path(path)
            if not p.is_absolute():
                p = Path(__file__).resolve().parent / p
            with p.open("a", encoding="utf-8") as f:
                f.write(msg + chr(10))
        except Exception as e:
            log.debug("ore.log write failed: %s", e)

    def _burst_timing(self, kind: str, extra: str = "") -> str:
        """Suffix for ore.log: grab/OCR timings from the last ping burst."""
        grab_s = float(getattr(self, "_burst_grab_s", 0) or 0)
        ocr_s = float(getattr(self, "_burst_ocr_s", 0) or 0)
        ngrab = int(getattr(self, "_burst_n_grabbed", 0) or 0)
        na = int(getattr(self, "_burst_attempts", 0) or 0)
        nf = int(getattr(self, "_burst_flicker", 0) or 0)
        bits = [f"{ngrab} grabbed in {grab_s:.2f}s", f"{na} OCR in {ocr_s:.2f}s", f"{nf} flicker"]
        if extra:
            bits.append(extra)
        return " [" + ", ".join(bits) + "]"

    def _burst_reset(self):
        self._burst_fracs, self._burst_flicker = [], 0
        self._burst_attempts = int(getattr(self, "_burst_attempts", 0) or 0)
        # attempts/kept are zeroed in ore_ping; also reset here if a burst starts without it
        if not getattr(self, "_burst_reset_ok", False):
            self._burst_attempts, self._burst_kept = 0, 0
        self._burst_reset_ok = False

    async def burst_step_frame(self, frame, reader):
        """One ping-burst frame: the same flicker filter + PanelReader.step the live loop uses.
        -> ('flicker', stats) | ('got', scan) | ('same', 'same') | ('none', None)."""
        stats = {}
        if hasattr(frame, "crop") and hasattr(frame, "size"):
            box = (reader.boxes or {}).get("results") or region_for(self.cfg, frame.size[0], frame.size[1])
            if box:
                x, y, w, ht = box
                crop = frame.crop((x, y, x + w, y + ht))
                peers = getattr(self, "_burst_fracs", [])
                frac, bands = ink_stats(crop)
                stats = {"frac": frac, "bands": bands, "size": crop.size, "box": box}
                if flicker_frame(crop, self.cfg, peers):
                    self._burst_flicker = getattr(self, "_burst_flicker", 0) + 1
                    stats["drop"] = "flicker"
                    return "flicker", stats
                self._burst_fracs = list(peers) + [frac]
        got = await reader.step(frame)
        self._burst_attempts = int(getattr(self, "_burst_attempts", 0) or 0) + 1
        if isinstance(got, dict):
            self._burst_kept = int(getattr(self, "_burst_kept", 0) or 0) + 1
            return "got", got
        if got == "same":
            return "same", "same"
        return "none", got

    async def burst_from_frames(self, frames, reader):
        """End-to-end ping burst over a provided frame list (no wall-clock window).
        Same flicker + step + pick_burst path the bridge uses after v_invoke_ping.
        If the flicker filter would drop every frame, still OCR a few (a bright cyan sky can look
        like 'no ink' to a stale mask). Stop early once two frames agree on a good parse."""
        frames = list(frames or [])
        cap = int(self.cfg.get("ore_burst_max_frames", 8))
        if cap and len(frames) > cap:
            step = max(1, len(frames) / cap)
            frames = [frames[min(len(frames) - 1, int(i * step))] for i in range(cap)]
        self._burst_fracs, self._burst_flicker = [], 0
        self._burst_attempts, self._burst_kept = 0, 0
        # probe flicker without stepping, then decide whether to force-OCR
        would_drop = 0
        if frames and hasattr(frames[0], "crop") and hasattr(frames[0], "size"):
            for frame in frames:
                box = (reader.boxes or {}).get("results") or region_for(self.cfg, frame.size[0], frame.size[1])
                if not box:
                    continue
                x, y, w, ht = box
                crop = frame.crop((x, y, x + w, y + ht))
                if flicker_frame(crop, self.cfg, getattr(self, "_burst_fracs", [])):
                    would_drop += 1
                else:
                    frac, _ = ink_stats(crop)
                    self._burst_fracs = list(getattr(self, "_burst_fracs", [])) + [frac]
        force = would_drop == len(frames) and len(frames) > 0
        burst_got, records = [], []
        # reset peer list so burst_step_frame logs flicker the same way; force skips the drop
        self._burst_fracs, self._burst_flicker = [], 0
        for frame in frames:
            if force:
                # skip the drop path: still record ink, then step
                stats = {}
                if hasattr(frame, "crop") and hasattr(frame, "size"):
                    box = (reader.boxes or {}).get("results") or region_for(self.cfg, frame.size[0], frame.size[1])
                    if box:
                        x, y, w, ht = box
                        crop = frame.crop((x, y, x + w, y + ht))
                        frac, bands = ink_stats(crop)
                        stats = {"frac": frac, "bands": bands, "size": crop.size, "box": box, "force": True}
                        self._burst_fracs = list(getattr(self, "_burst_fracs", [])) + [frac]
                got = await reader.step(frame)
                self._burst_attempts = int(getattr(self, "_burst_attempts", 0) or 0) + 1
                if isinstance(got, dict):
                    self._burst_kept = int(getattr(self, "_burst_kept", 0) or 0) + 1
                    kind, rec = "got", got
                elif got == "same":
                    kind, rec = "same", "same"
                else:
                    kind, rec = "none", got
                records.append((kind, rec if not isinstance(rec, dict) else dict(rec)))
            else:
                kind, rec = await self.burst_step_frame(frame, reader)
                records.append((kind, rec if not isinstance(rec, dict) else dict(rec)))
            if kind == "got" and isinstance(rec, dict):
                burst_got.append(rec)
                agreed = pick_burst(burst_got, self.cfg)
                if isinstance(agreed, dict) and scan_good_enough(agreed):
                    hold_tmp = OreHold(self.cfg)
                    n_ag = sum(1 for s in burst_got if isinstance(s, dict)
                               and hold_tmp._agrees(s, agreed) and hold_tmp._agrees(agreed, s)
                               and not hold_tmp._other_rock(s, agreed))
                    if n_ag >= 2 or (n_ag >= 1 and len(frames) == 1):
                        break
        best = pick_burst(burst_got, self.cfg)
        return best, burst_got, records

    async def _ocr_burst(self, frames, reader):
        """Run burst_from_frames on the dedicated ore-OCR loop when one exists (off the sig-reader thread)."""
        loop = getattr(self, "_ore_ocr_loop", None)
        here = None
        try:
            here = asyncio.get_running_loop()
        except RuntimeError:
            here = None
        if loop is None or loop is here or not loop.is_running():
            return await self.burst_from_frames(frames, reader)
        fut = asyncio.run_coroutine_threadsafe(self.burst_from_frames(frames, reader), loop)
        return await asyncio.wrap_future(fut)

    async def ore_loop(self, grab, reader, clock=time.monotonic, sleep=asyncio.sleep, stop=None):
        """grab: async () -> PIL frame.
        Default (ore_trigger=ping): in mining mode a ping starts a short burst of RESULTS captures;
        the best parse is shown and held until the next ping or leaving the seat. Between pings there
        is no grab and no OCR, so a run of failed frames cannot flip the card to HUD NOT READABLE.
        ore_trigger=always keeps the old continuous poll (for debug)."""
        ping = self.ore_trigger_ping()
        burst_s = float(self.cfg.get("ore_burst_s", 2.5))
        log.info("ore OCR: %s; %s",
                 "finding the RESULTS / INFO panels on screen (anchor auto)" if reader.auto
                 else f"fixed region {self.cfg.get('region_px') or self.cfg.get('region_ref')}",
                 f"on ping (v_invoke_ping) for {burst_s:g}s" if ping else "continuous poll")
        showing, seen = False, {}
        hold = OreHold(self.cfg)
        last = None                      # last scan payload (kept until the next ping or seat exit)
        active = None
        in_burst, burst_got, burst_frames = False, [], []
        auto_last = -1e9
        while not (stop and stop()):
            t0 = clock()
            on = self.ore_active()
            if on != active:
                active = on
                if not on:
                    log.info("ore OCR: paused (mining mode off / left the seat)")
                    self._ore_burst_until = -1e9
                    in_burst, burst_got, burst_frames, showing = False, [], [], False
                    self.publish({"state": "off", "ts": time.time(), "last": last and {**last, "stale": True}})
                else:
                    log.info("ore OCR: mining mode on (%s)", "waiting for ping" if ping else "continuous read")
                    hold, showing = OreHold(self.cfg), bool(last)
                    reader.hash = {k: None for k in reader.hash}
                    if last:
                        self.publish(last)
                    else:
                        self.publish({"state": "waiting", "why": "idle", "ts": time.time(), "last": None})
            if not on:
                await sleep(0.1)
                continue
            if (ping and not in_burst and not self.ore_bursting(clock()) and self.ore_auto_on()
                    and clock() - auto_last >= float(self.cfg.get("ore_auto_s", 6.0))):
                auto_last = clock()
                self.ore_ping("auto")               # own trigger: no ping needed
            bursting = (not ping) or self.ore_bursting(clock())
            if bursting and not in_burst:
                in_burst, burst_got, burst_frames = True, [], []
                self._burst_fracs, self._burst_flicker = [], 0
                self._burst_attempts = int(getattr(self, "_burst_attempts", 0) or 0)
                self._burst_kept = int(getattr(self, "_burst_kept", 0) or 0)
                self._burst_t0 = t0
                self._burst_grab_s = self._burst_ocr_s = 0.0
                self._burst_n_grabbed = 0
                hold = OreHold(self.cfg)
                reader.hash = {k: None for k in reader.hash}
                if ping:
                    self.publish({"state": "waiting", "why": "ping", "ts": time.time(),
                                  "last": last and {**last, "stale": True}})
                    log.info("ore OCR: capturing this ping (OCR after the window)")
            if in_burst and not bursting:
                self._burst_grab_s = clock() - float(getattr(self, "_burst_t0", clock()))
                self._burst_n_grabbed = len(burst_frames)
                t_ocr0 = clock()
                if ping and burst_frames:
                    # OCR the captured frames NOW, off the sig-reader thread when a loop is set.
                    # Do not drop them at the deadline — they were taken during the window.
                    best, burst_got, _recs = await self._ocr_burst(burst_frames, reader)
                else:
                    best = pick_burst(burst_got, self.cfg)
                self._burst_ocr_s = clock() - t_ocr0
                in_burst = False
                if isinstance(best, dict) and self.score_scan(best) >= 0:
                    last = self.build(best)
                    self.publish(last)
                    showing = True
                    log.info("ore card: scan (best of %d ping frame(s), %s: %s %s kg %s%%)",
                             len(burst_got), best.get("source"), best.get("rock"), best.get("mass"), best.get("res"))
                    n_flick = int(getattr(self, "_burst_flicker", 0) or 0)
                    self.ore_log(f"SCAN {best.get('rock')} {best.get('mass')} kg {best.get('res')}% "
                                 f"({len(burst_got)} kept, {n_flick} flicker dropped)"
                                 + self._burst_timing("scan"))
                elif getattr(self, "_burst_auto", False):
                    # automatic read and no panel (or no parse): keep what is on the card, no 'not readable'
                    self.ore_log("auto-read: no panel/parse" + self._burst_timing("auto-miss"))
                    self.publish(last if last else {"state": "waiting", "why": "idle", "ts": time.time(), "last": None})
                    showing = bool(last)
                else:
                    miss = self.ore_miss(reader, last, burst_got)
                    self.publish(miss)
                    showing = False
                    log.info("ore OCR: ping burst had no parse (%s)", miss.get("text"))
                    n_flick = int(getattr(self, "_burst_flicker", 0) or 0)
                    self.ore_log("MISS " + (miss.get("text") or "no parse")
                                 + f" ({len(burst_got)} kept, {n_flick} flicker dropped)"
                                 + self._burst_timing("miss"))
                burst_got, burst_frames = [], []
            if not bursting:
                await sleep(0.1)
                continue
            try:
                frame = await grab()
                if ping:
                    burst_frames.append(frame)
                    got = None
                else:
                    got = await reader.step(frame)
                for k in ("results", "info"):
                    if reader.boxes.get(k) != seen.get(k) and reader.boxes.get(k):
                        log.info("ore OCR: %s panel at %s", k.upper(), reader.boxes[k])
                    seen[k] = reader.boxes.get(k)
                if ping:
                    pass  # OCR happens when the capture window closes
                else:
                    act = hold.feed(got, reader.unreadable if got is None else None, clock())
                    if act and self.ore_active():
                        kind, val = act
                        if kind == "scan":
                            last = self.build(val)
                            self.publish(last)
                            showing = True
                        elif kind == "unreadable":
                            self.publish({"state": "unreadable", "ts": time.time(), "text": val})
                            showing = "unreadable"
                        else:
                            self.publish({"state": "none"})
                            showing = False
                        log.info("ore card: %s%s", kind, f" ({val.get('source')}: {val.get('rock')} {val.get('mass')} kg {val.get('res')}%)"
                                 if kind == "scan" else "")
            except Exception as e:  # keep going: a bad frame shouldn't stop the reader
                log.warning("ore OCR frame failed: %s", e)
            hz = (float(self.cfg.get("ore_burst_hz", 4.0)) if ping
                  else (self.cfg.get("ocr_hz", 2.0) if showing else self.cfg.get("idle_check_hz", 1.0)))
            end = t0 + max(0.05, 1 / max(0.2, hz))
            while clock() < end and self.ore_active() and not (stop and stop()) and (
                    (not ping) or self.ore_bursting(clock()) or in_burst):
                await sleep(min(0.1, max(0.0, end - clock())))

    def publish_sig(self, payload):
        if payload:   # the tablet doesn't need the "nearest values" lists
            payload = {**payload, "found": [{k: v for k, v in f.items() if k != "near"} for f in payload["found"]]}
        self.hub.sig = payload
        self.hub.broadcast({"type": "sig", "sig": payload})

    def sig_burst(self, why: str = "tablet", phase: str = "release") -> bool:
        """Start reading signatures now: the tablet's SCAN button, or the ping bind going down / released."""
        sched = getattr(self, "sig_sched", None)
        if not sched:
            return False
        now = time.monotonic()
        if not sched.burst(now, why, phase):
            return True
        rd = getattr(self, "sig_reader", None)
        if rd is not None:      # fewer votes needed for a value read in the next few seconds
            rd.burst_until = time.time() + (sched.press_s if phase == "press" else float(
                (self.cfg.get("signature", {}) or {}).get("burst_votes_s", 3.0)))
        timer = getattr(self, "sig_timer", None)
        if timer:
            cur = self.hub.sig
            timer.start(now, why, phase, cur["found"][0]["text"] + f" ({cur['state']})" if cur and cur.get("found") else None)
        if getattr(self, "sig_wake", None):
            self.sig_wake.set()               # wake the reader loop at once (it may be sleeping)
        self.hub.broadcast({"type": "sigscan", "active": True, "why": why, "phase": phase,
                            "s": round(sched.until - now, 1)})
        return True

    async def watch_binds(self, watcher, hz: float):
        """Check the ping bind ~50x a second (read-only). Runs apart from the OCR so a quick tap isn't missed."""
        period = 1 / max(5.0, hz)
        while True:
            try:
                for kind, bind in watcher.poll():
                    log.info("ping bind %s %s: reading signatures", bind, "down" if kind == "press" else "released")
                    self.sig_burst(bind, kind)
                    self.ore_ping(bind, kind)          # mining-mode RESULTS burst (no-op if mining is off)
            except Exception as e:
                log.warning("input watcher: %s", e)
                await asyncio.sleep(1)
            await asyncio.sleep(period)

    async def run_ore_ping_watch(self, watcher_source=None):
        """When the signature reader is off, still watch v_invoke_ping so the ore advisor can burst."""
        tcfg = (self.cfg.get("signature", {}) or {}).get("trigger", {}) or {}
        try:
            import inputwatch
            watcher, notes = inputwatch.build_watcher(tcfg, watcher_source)
        except Exception as e:
            notes, watcher = [f"ore ping watcher failed: {e}"], None
        for n in notes:
            log.info("ore ping trigger: %s", n)
        if not watcher:
            log.info("ore OCR: ping bind not watched - set signature.trigger.actionmaps or use --actionmaps")
            return
        await self.watch_binds(watcher, float(tcfg.get("input_hz", 50)))

    async def run_signatures(self, engine, mss_mod=None, image=None, watcher_source=None):
        """signature.enabled: read scan signatures from the whole screen. Continuously while scan mode
        is on; also from each ping (fallback in any mode) or always in poll trigger mode.
        Not gated by the ore advisor's mining-mode flag."""
        import numpy as np
        from concurrent.futures import ThreadPoolExecutor
        sc = self.cfg.get("signature", {})
        tcfg = sc.get("trigger", {}) or {}
        reader = SigReader(engine, sc)
        watcher = None
        if str(tcfg.get("mode", "keybind")).lower() != "poll":
            try:
                import inputwatch
                watcher, notes = inputwatch.build_watcher(tcfg, watcher_source)
            except Exception as e:
                notes = [f"input watcher failed: {e}"]
            for n in notes:
                log.info("signature trigger: %s", n)
        self.sig_sched = sched = SigScheduler(sc, watching=watcher is not None)
        tl = str(sc.get("timing_log", "sig.log") or "")
        self.sig_timer = timer = BurstTimer((Path(tl) if Path(tl).is_absolute() else HERE / tl) if tl else None)
        self.sig_wake = asyncio.Event()
        if watcher:
            self.hub.meta["sig_trigger"] = ("continuously in scan mode; ping fallback: "
                                            + ", ".join(b.describe() for b in watcher.binds))
            asyncio.create_task(self.watch_binds(watcher, float(tcfg.get("input_hz", 50))))
        elif sched.mode == "poll":
            self.hub.meta["sig_trigger"] = f"always, {1 / sched.poll_period:.1f}/s"
        else:
            self.hub.meta["sig_trigger"] = (f"continuously in scan mode; ping bind not watched - every {sched.idle_period:g} s"
                                            if sched.idle_period else
                                            "continuously in scan mode; ping bind not watched - SCAN button / ping fallback")
        self.hub.meta["sig_hold_s"] = reader.hold_s
        sr = sc.get("search_region")
        self.hub.meta["sig_region"] = (f"region {sr.get('x')},{sr.get('y')} {sr.get('w')}x{sr.get('h')}"
                                       if isinstance(sr, dict) else "whole screen")
        self.hub.sig_burst = self.sig_burst
        log.info("signature reader: %s", self.hub.meta["sig_trigger"])
        self.sig_reader = reader
        last_key, was_bursting, last_tick = None, False, 0.0
        # screen grabs run on one worker thread (mss handles belong to the thread that made them), so a grab
        # never holds up the input watcher or the websocket
        pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="siggrab")
        loop = asyncio.get_running_loop()
        grabber = {}
        still = {}
        from collections import deque
        maxbuf = max(2, int(sc.get("buffer_frames", 16)))      # ~11 MB each at 2560x1440
        dense_gap = float(tcfg.get("dense_ms", 40)) / 1000
        frames: deque = deque()        # grabbed, not read yet (t, frame); newest last
        deferred: deque = deque()      # skipped while a newer frame was read; read when nothing newer is waiting
        new_frame = asyncio.Event()
        state = {"hit": False}         # a value was read since the last ping
        dbg = sig_debug_dir(sc)
        dbg_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="sigdbg") if dbg else None
        dbg_state = {"dir": None, "start": None, "n": 0}
        if dbg:
            log.info("signature debug: saving ping frames to %s", dbg)

        def grab():
            if "sct" not in grabber:
                grabber["sct"] = sct = mss_mod.mss()
                grabber["mon"], why = pick_monitor(sct.monitors, self.cfg.get("monitor", "game"), game_window_rect(),
                                             bool(self.cfg.get("monitor_strict", False)))
                grabber["checked"] = time.monotonic()
                log.info("signature reader: capturing %s", why)
            elif str(self.cfg.get("monitor", "game")).lower() == "game" and time.monotonic() - grabber["checked"] > 5:
                grabber["checked"] = time.monotonic()
                mon, why = pick_monitor(sct.monitors, "game", game_window_rect())
                if mon != grabber["mon"]:
                    grabber["mon"] = mon
                    log.info("signature reader: capturing %s", why)
            shot = grabber["sct"].grab(grabber["mon"])
            return np.frombuffer(shot.rgb, np.uint8).reshape(shot.height, shot.width, 3)

        def save_dbg(path, frame):
            try:
                from PIL import Image
                Image.fromarray(frame).save(path, quality=92)
            except Exception as e:
                log.warning("signature debug frame: %s", e)

        async def grab_loop():
            while True:
                now = time.monotonic()
                if self.hud_paused_by_game():
                    sched.set_scan(False)
                    await asyncio.sleep(0.25)
                    continue
                if sched.set_scan(self.scan_active()) and sched.scan_on and getattr(self, "sig_wake", None):
                    self.sig_wake.set()
                dense = sched.dense_now(now)
                try:
                    if sched.due(now) or dense:
                        sched.polled(now)
                        if sched.start != dbg_state["start"]:
                            dbg_state.update(start=sched.start, dir=None, n=0)
                            state["hit"] = False
                        if mss_mod:
                            frame = await loop.run_in_executor(pool, grab)
                        else:
                            if "f" not in still:
                                from PIL import Image
                                still["f"] = np.asarray(Image.open(image).convert("RGB"))
                            frame = still["f"]
                        t = time.monotonic()
                        timer.frame(t)
                        frames.append((t, frame))
                        while len(frames) > 2:                # the reader takes the newest; older go to deferred
                            deferred.append(frames.popleft())
                        new_frame.set()
                        if dbg and sched.bursting(t) and dbg_state["n"] < int(sc.get("debug_max_frames", 60)):
                            if dbg_state["dir"] is None:
                                dbg_state["dir"] = dbg / time.strftime("%Y%m%d-%H%M%S")
                                dbg_state["dir"].mkdir(parents=True, exist_ok=True)
                            dbg_state["n"] += 1
                            loop.run_in_executor(dbg_pool, save_dbg, dbg_state["dir"] /
                                                 f"f{(t - sched.start) * 1000:+06.0f}ms-{sched.phase}.jpg", frame)
                        if dense:
                            await asyncio.sleep(max(0.0, dense_gap - (time.monotonic() - now)))
                            continue
                except Exception as e:
                    log.warning("signature grab failed: %s", e)
                    await asyncio.sleep(0.2)
                now = time.monotonic()
                wait = min(0.25 if not sched.scan_on else 1.0, sched.next_in(now))
                if sched.dense and sched.start <= now and sched.dense_until > now:
                    wait = 0
                if wait > 0:
                    self.sig_wake.clear()
                    try:
                        await asyncio.wait_for(self.sig_wake.wait(), wait)
                    except asyncio.TimeoutError:
                        pass
                else:
                    await asyncio.sleep(0)

        grab_task = asyncio.create_task(grab_loop())
        try:
            while True:
                now = time.monotonic()
                cur, changed, polled = None, False, False
                try:
                    item, late = None, False
                    if frames:
                        item = frames.pop()                  # newest first: the value may be up for ~1 s only
                        while frames:                        # the rest wait their turn
                            deferred.append(frames.popleft())
                        if len(deferred) > maxbuf:            # keep them spread over the whole second
                            keep = list(deferred)[::2]
                            deferred.clear()
                            deferred.extend(keep)
                    elif deferred and not state["hit"]:
                        item, late = deferred.pop(), True    # nothing newer: read a frame skipped earlier
                    elif deferred:
                        deferred.clear()
                    if item is not None:
                        t_frame, frame = item
                        fresh = sched.scan_on or sched.start <= t_frame <= sched.start + max(
                            float(sc.get("burst_votes_s", 3.0)), sched.press_s if sched.phase == "press" else 0)
                        t_read = time.monotonic()
                        # planet marker labels can come up ~3 s after the ping and stay: read them for label_s
                        # (and the whole time scan mode is on — labels stay on screen while you are in scan)
                        lab_ok = sched.scan_on or (not late and sched.start <= t_frame <= sched.start + float(sc.get("label_s", 8.0))
                                  + (sched.press_s if sched.phase == "press" else 0))
                        cur, changed, polled = await reader.poll(frame, in_burst=fresh, labels=lab_ok), True, True
                        t_done = time.monotonic()
                        timer.saw(reader.last_raw, reader.last_labels)
                        if reader.last_hit:
                            state["hit"] = True
                        timer.read(t_done, reader.last_hit, (t_done - t_read) * 1000,
                                   (cur["found"][0].get("value") or cur["found"][0]["text"]) if reader.last_hit else None,
                                   (cur.get("where", "") + (" late" if late else "")) if cur else "", late)
                    elif now - last_tick >= 1.0:        # age / expire the held reading once a second
                        last_tick = now
                        cur, changed = reader.tick(), reader.current is not None or last_key is not None
                    if changed:
                        key = None if cur is None else (cur["state"], tuple(f.get("value") or f.get("label") for f in cur["found"]))
                        if key != last_key or (cur and cur["state"] == "held"):
                            last_key = key
                            self.publish_sig(cur)
                        if polled and reader.last_hit:
                            timer.pushed(time.monotonic(), True)
                except Exception as e:  # a bad frame shouldn't stop the reader
                    log.warning("signature frame failed: %s", e)
                now = time.monotonic()
                b = (sched.bursting(now) or sched.scan_on or bool(sched.pending) or bool(frames)
                     or (bool(deferred) and not state["hit"]))
                if was_bursting and not b:
                    self.hub.broadcast({"type": "sigscan", "active": False})
                    timer.finish()
                was_bursting = b
                if frames or (deferred and not state["hit"]):
                    await asyncio.sleep(0)
                    continue
                new_frame.clear()
                try:
                    await asyncio.wait_for(new_frame.wait(), 0.1 if was_bursting else max(0.05, 1.0 - (now - last_tick)))
                except asyncio.TimeoutError:
                    pass
        finally:
            grab_task.cancel()
            timer.finish()
            if "sct" in grabber:
                try:
                    await loop.run_in_executor(pool, grabber["sct"].close)
                except Exception:
                    pass
            pool.shutdown(wait=False)
            if dbg_pool:
                dbg_pool.shutdown(wait=True)

    async def run_image(self, engine):
        """--ore-image: replay one screenshot (testing without the game)."""
        from PIL import Image
        im = Image.open(self.image).convert("RGB")
        self.hub.meta["ore_ocr"] = f"on ({engine.name} OCR, replaying {Path(self.image).name})"
        if self.cfg.get("signature", {}).get("enabled"):
            self.sig_task = asyncio.create_task(self.run_signatures(engine, image=self.image))
        reader = PanelReader(engine, self.cfg)
        while True:
            reader.hash = {"results": None, "info": None}
            got = await reader.step(im)
            self.publish(self.build(got) if isinstance(got, dict) else {"state": "none"})
            await asyncio.sleep(30)

    def build(self, scan: dict) -> dict:
        return {"state": "scan", "ts": time.time(), "scan": scan,
                "value": ore_values(scan, self.prices), "crack": crack_advice(scan, self.cfg, self.gear)}


# --------------------------------------------------------------------------- CLI
def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--image", help="screenshot to read (full screen; the RESULTS / INFO panels are found on it)")
    ap.add_argument("--crop", action="store_true", help="--image is already just the RESULTS panel")
    ap.add_argument("--config", help="ore_config.json path")
    ap.add_argument("--save-debug", metavar="DIR", help="save the crop and cleaned images here")
    ap.add_argument("--refresh-prices", action="store_true", help="update ore_prices.json from UEX")
    ap.add_argument("--engine", help="auto | windows | tesseract")
    ap.add_argument("--sig", type=int, metavar="N", help="look up a radar scan signature (e.g. 7170)")
    ap.add_argument("--sig-image", metavar="SHOT", help="OCR radar signatures from a screenshot (scan ping)")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    if a.refresh_prices:
        p = refresh_prices(HERE / "ore_prices.json")
        print(f"updated {len(p['prices'])} prices ({p['_source']}, {p['_as_of']})")
        return 0
    if a.sig:
        print(sig_lookup(a.sig, load_signatures())["text"])
        return 0
    if a.sig_image:
        from PIL import Image
        cfg = load_config(Path(a.config) if a.config else None)
        if a.engine:
            cfg["engine"] = a.engine
        try:
            eng = make_engine(cfg)
        except OcrUnavailable as e:
            print(f"Ore reader can't start: {e}", file=sys.stderr)
            return 2
        import numpy as np
        frame = np.asarray(Image.open(a.sig_image).convert("RGB"))
        res = asyncio.run(read_sig_frame(eng, frame, load_signatures(), cfg["signature"]))
        for f in res["found"]:
            print(f"{f['text']}   (pin at {f['pin'][0]},{f['pin'][1]}; {f['votes']}/{f['reads']} OCR reads agree)")
        if not res["found"]:
            print("no signature found")
        print(f"{res['candidates']} pin-like boxes checked; find {res['ms']['find']} ms, OCR {res['ms']['ocr']} ms ({eng.name})")
        return 0
    if not a.image:
        ap.print_help()
        return 1
    from PIL import Image
    cfg = load_config(Path(a.config) if a.config else None)
    if a.engine:
        cfg["engine"] = a.engine
    im = Image.open(a.image).convert("RGB")
    try:
        eng = make_engine(cfg)
    except OcrUnavailable as e:
        print(f"Ore reader can't start: {e}", file=sys.stderr)
        return 2
    s = OreScanner.__new__(OreScanner)
    s.cfg, s.gear, s.prices = cfg, load_json(HERE / "mining_gear.json", {}), load_json(HERE / "ore_prices.json", {"prices": {}})
    dbg = Path(a.save_debug) if a.save_debug else None
    if not a.crop:
        # full screenshot: find the panels like the live reader does
        reader = PanelReader(eng, cfg)
        got = asyncio.run(reader.step(im, 0.0))
        print(f"panels on {im.width}x{im.height}: RESULTS {reader.boxes['results']}, INFO {reader.boxes['info']}"
              f" ({reader.searches} screen search{'es' if reader.searches != 1 else ''})")
        if dbg:
            dbg.mkdir(parents=True, exist_ok=True)
            for k, box in reader.boxes.items():
                if box:
                    im.crop((box[0], box[1], box[0] + box[2], box[1] + box[3])).save(dbg / f"{k}.png")
            if reader.boxes["info"] and got and isinstance(got, dict) and got.get("source") == "info":
                x, y, w, h = reader.boxes["info"]
                asyncio.run(read_info(eng, im.crop((x, y, x + w, y + h)), cfg, dbg))
        if not isinstance(got, dict):
            if reader.unreadable:
                print(json.dumps({"state": "unreadable", "text": reader.unreadable}, indent=2))
                return 0
            print(json.dumps({"state": "none", "text": "no mining RESULTS or target INFO panel with data on screen"}, indent=2))
            return 0
        print(json.dumps({"engine": eng.name, **s.build(got)}, indent=2))
        return 0
    if dbg:
        dbg.mkdir(parents=True, exist_ok=True)
        im.save(dbg / "crop.png")
    if not has_text(im) or not asyncio.run(has_results_header(eng, im)):
        print(json.dumps({"state": "none", "text": "no mining RESULTS panel in the crop"}, indent=2))
        return 0
    scan = asyncio.run(read_panel(eng, im, cfg, dbg))
    print(json.dumps({"engine": eng.name, **s.build(scan)}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
