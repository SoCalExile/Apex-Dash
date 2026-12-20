"""Incoming-missile seeker detector (IR / EM / CS) from the "INBOUND MISSILE <icon>" cockpit HUD alert.

Zero cost while idle: nothing is captured unless Star Citizen telemetry reports the MISL annunciator active
(vehicle.state.annunciators.misl contains MINOR = missile lock, or MAJOR = incoming missile).
While active, a daemon thread grabs the upper screen band with mss (already in the Dash .venv) at ~15-20 Hz,
finds red HUD blobs, and compares icon-sized blobs with the three native templates (normalised cross-correlation).
Head tracking moves the HUD on screen, so the primary centre ROI is tried first and a wide upper band
(x 10-90 %, y 0-60 %) is searched when the centre has no match.
The latched seeker is held until MISL clears so flashing OFF frames do not flicker the badge.
No-op on non-Windows platforms (tests on the box call classify() directly on saved frames).
"""
from __future__ import annotations

import json
import logging
import sys
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ASSET_DIR = HERE / "assets" / "missile_icons"
SEEKERS = ("IR", "EM", "CS")
R_MIN = 110
R_DIFF = 35
# Live PU footage (Dec 18 7:51 PM clip) renders the alert dimmer/softer than the arena clips: EM peaked at 0.77 and
# many alert frames scored 0.55-0.61 with a 0.05-0.08 lead. 0.55 / 0.05 keeps every non-alert frame rejected.
MATCH_THRESHOLD = 0.55
MARGIN = 0.05
log = logging.getLogger("missile")
POLL_HZ = 18.0
PRIMARY = (0.30, 0.15, 0.70, 0.50)
WIDE = (0.10, 0.0, 0.90, 0.60)


def misl_active(state: dict) -> bool:
    """True when the MISL annunciator shows a missile lock / incoming missile."""
    if not isinstance(state, dict):
        return False
    v = state.get("vehicle.state.annunciators.misl")
    s = str(v or "").upper()
    return ("MINOR" in s) or ("MAJOR" in s)


def _red_strength(rgb):
    import numpy as np
    r = rgb[..., 0].astype(np.int16)
    g = rgb[..., 1].astype(np.int16)
    b = rgb[..., 2].astype(np.int16)
    d = r - np.maximum(g, b)
    ok = (r > R_MIN) & (d > R_DIFF)
    return np.where(ok, d, 0).astype(np.float32)


def _dilate(mask, rad):
    """Binary dilation by a (2*rad+1) square: separable running max via shifts (numpy only)."""
    import numpy as np
    rad = int(rad)
    h = mask.copy()
    for d in range(1, rad + 1):
        h[:, d:] |= mask[:, :-d]
        h[:, :-d] |= mask[:, d:]
    out = h.copy()
    for d in range(1, rad + 1):
        out[d:, :] |= h[:-d, :]
        out[:-d, :] |= h[d:, :]
    return out


def _components(mask):
    """Bounding boxes of 4-connected True blobs (iterative flood fill over blob pixels only)."""
    import numpy as np
    h, w = mask.shape
    seen = np.zeros_like(mask, dtype=bool)
    boxes = []
    ys, xs = np.nonzero(mask)
    for y0, x0 in zip(ys.tolist(), xs.tolist()):
        if seen[y0, x0]:
            continue
        stack = [(y0, x0)]
        seen[y0, x0] = True
        minx = maxx = x0
        miny = maxy = y0
        while stack:
            y, x = stack.pop()
            minx = min(minx, x); maxx = max(maxx, x)
            miny = min(miny, y); maxy = max(maxy, y)
            for ny, nx in ((y - 1, x), (y + 1, x), (y, x - 1), (y, x + 1)):
                if 0 <= ny < h and 0 <= nx < w and mask[ny, nx] and not seen[ny, nx]:
                    seen[ny, nx] = True
                    stack.append((ny, nx))
        boxes.append((minx, miny, maxx + 1, maxy + 1))
    return boxes


def _ncc(a, b):
    import numpy as np
    a = a - a.mean()
    b = b - b.mean()
    d = float(np.sqrt((a * a).sum() * (b * b).sum()))
    return float((a * b).sum() / d) if d > 1e-6 else 0.0


class Templates:
    def __init__(self, folder: Path = ASSET_DIR):
        import numpy as np
        from PIL import Image
        self.folder = Path(folder)
        meta = json.loads((self.folder / "meta.json").read_text(encoding="utf-8"))
        self.native = tuple(meta.get("native_resolution", [2560, 1440]))
        self.t = {}
        for k in SEEKERS:
            im = Image.open(self.folder / f"{k.lower()}.png").convert("RGB")
            self.t[k] = _red_strength(np.asarray(im))


def _match_window(strength, cx, cy, scale, templates):
    """Vectorised NCC of each template over a small window around a candidate centre."""
    import numpy as np
    from numpy.lib.stride_tricks import sliding_window_view
    best = {k: -1.0 for k in SEEKERS}
    H, W = strength.shape
    rng = max(3, int(round(7 * scale)))
    for k, t in templates.t.items():
        th, tw = t.shape
        if abs(scale - 1.0) > 0.02:
            from PIL import Image
            th2, tw2 = max(6, int(round(th * scale))), max(6, int(round(tw * scale)))
        else:
            th2, tw2 = th, tw
        y0 = int(round(cy - th2 / 2.0)) - rng; x0 = int(round(cx - tw2 / 2.0)) - rng
        y1 = y0 + th2 + 2 * rng; x1 = x0 + tw2 + 2 * rng
        py0, px0 = max(0, -y0), max(0, -x0)
        reg = strength[max(0, y0):min(H, y1), max(0, x0):min(W, x1)]
        if reg.shape[0] < th2 or reg.shape[1] < tw2:
            continue
        win = sliding_window_view(reg, (th2, tw2)).astype(np.float32)
        tt = t
        if (th2, tw2) != (th, tw):
            from PIL import Image
            tt = np.asarray(Image.fromarray(np.clip(t, 0, 255).astype(np.uint8), "L").resize((tw2, th2), Image.BILINEAR)).astype(np.float32)
        tz = tt - tt.mean()
        tn = float(np.sqrt((tz * tz).sum()))
        wz = win - win.mean(axis=(2, 3), keepdims=True)
        num = (wz * tz).sum(axis=(2, 3))
        den = np.sqrt((wz * wz).sum(axis=(2, 3))) * tn
        ncc = np.where(den > 1e-6, num / np.maximum(den, 1e-6), 0.0)
        best[k] = float(ncc.max())
    return best


def classify(rgb, templates: Templates | None = None, rois=(PRIMARY, WIDE), frame_h: int | None = None) -> dict:
    """Classify one RGB frame (H x W x 3 uint8 array or PIL image).

    Returns {"seeker": "IR"|"EM"|"CS"|None, "conf": float, "scores": {...}, "roi": "primary"|"wide"|None,
             "box": (x0,y0,x1,y1)|None, "ms": elapsed}.
    """
    import numpy as np
    t0 = time.perf_counter()
    templates = templates or Templates()
    if not isinstance(rgb, np.ndarray):
        rgb = np.asarray(rgb.convert("RGB"))
    H, W = rgb.shape[:2]
    scale = (frame_h or H) / float(templates.native[1])   # frame_h = full screen height when rgb is a crop
    # Red strength once over the union of the searched ROIs (works for full frames and for a pre-cropped wide band).
    WX0 = int(min(r[0] for r in rois) * W); WY0 = int(min(r[1] for r in rois) * H)
    WX1 = int(max(r[2] for r in rois) * W); WY1 = int(max(r[3] for r in rois) * H)
    wide_strength = _red_strength(rgb[WY0:WY1, WX0:WX1])
    best = {"seeker": None, "conf": 0.0, "scores": {}, "roi": None, "box": None}
    top_seen = 0.0
    for roi_name, (rx0, ry0, rx1, ry1) in zip(("primary", "wide"), rois):
        X0, Y0, X1, Y1 = int(rx0 * W), int(ry0 * H), int(rx1 * W), int(ry1 * H)
        sub = rgb[Y0:Y1, X0:X1]
        if sub.size == 0:
            continue
        strength = wide_strength[Y0 - WY0:Y1 - WY0, X0 - WX0:X1 - WX0]
        mask = strength > 0
        if mask.sum() < 20:
            continue
        merged = _dilate(mask, max(2, int(round(4 * scale))))
        ds = 2
        small = merged[::ds, ::ds]
        cand = []
        for (sx0, sy0, sx1, sy1) in _components(small):
            # map back and tighten to the merged mask within the cell neighbourhood
            gx0, gy0 = sx0 * ds, sy0 * ds
            gx1, gy1 = min(merged.shape[1], sx1 * ds + ds - 1), min(merged.shape[0], sy1 * ds + ds - 1)
            sub_m = merged[gy0:gy1, gx0:gx1]
            yy, xx = np.nonzero(sub_m)
            if not len(xx):
                continue
            cand.append((gx0 + xx.min(), gy0 + yy.min(), gx0 + xx.max() + 1, gy0 + yy.max() + 1))
        for (bx0, by0, bx1, by1) in cand:
            bw, bh = bx1 - bx0, by1 - by0
            # icon blobs: roughly square, icon-sized (templates are ~26x27 at 1440p)
            if not (12 * scale <= bh <= 46 * scale and 10 * scale <= bw <= 46 * scale):
                continue
            if not (0.6 <= bw / float(bh) <= 1.45):
                continue
            if mask[by0:by1, bx0:bx1].sum() < 20 * scale * scale:
                continue
            cx, cy = (bx0 + bx1) / 2.0, (by0 + by1) / 2.0
            scores = _match_window(strength, cx, cy, scale, templates)
            ranked = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)
            top, second = ranked[0], ranked[1]
            top_seen = max(top_seen, top[1])
            if top[1] >= MATCH_THRESHOLD and top[1] - second[1] >= MARGIN and top[1] > best["conf"]:
                best = {"seeker": top[0], "conf": round(top[1], 3),
                        "scores": {k: round(v, 3) for k, v in scores.items()}, "roi": roi_name,
                        "box": (int(bx0 + X0), int(by0 + Y0), int(bx1 + X0), int(by1 + Y0))}
        if best["seeker"]:
            break
    best["ms"] = round((time.perf_counter() - t0) * 1000, 2)
    best["top"] = round(max(top_seen, best["conf"]), 3)   # best candidate score seen, even if rejected
    return best



def _pick_primary_monitor(monitors: list[dict]) -> dict:
    """Pick the primary Windows monitor (where Star Citizen runs), not blindly monitors[1]."""
    cands = monitors[1:] if len(monitors) > 1 else monitors
    for m in cands:
        if m.get("is_primary"):
            return m
    for m in cands:
        if m.get("left") == 0 and m.get("top") == 0:
            return m
    return cands[0]


class MissileDetector:
    """Background seeker detector gated by MISL telemetry."""

    def __init__(self, enabled: bool | None = None, hz: float = POLL_HZ):
        self.enabled = (sys.platform == "win32") if enabled is None else bool(enabled)
        self.hz = hz
        self.active = False
        self.seeker = None
        self.conf = 0.0
        self.last_ms = 0.0
        self._templates = None
        self._lock = threading.Lock()
        self._thread = None
        self._stop = threading.Event()
        self._listeners = []
        self._frames = 0
        self._best = 0.0
        self._errors = 0

    def on_latch(self, fn):
        self._listeners.append(fn)

    def update_state(self, state: dict):
        act = misl_active(state)
        with self._lock:
            if act and not self.active:
                self.active = True
                self._frames, self._best, self._errors = 0, 0.0, 0
                if self.enabled:
                    self._start()
                else:
                    log.info("MISL active; screen capture disabled on %s", sys.platform)
            elif act and self.active and self.enabled and not self.seeker and self._thread is not None \
                    and not self._thread.is_alive():
                self._start()   # capture thread died while MISL still active: restart it
            elif not act and self.active:
                self.active = False
                if self.enabled and not self.seeker:
                    log.info("MISL cleared without a seeker latch: %d frames checked, best score %.3f, %d capture errors",
                             self._frames, self._best, self._errors)
                self.seeker, self.conf = None, 0.0

    def snapshot(self) -> dict:
        with self._lock:
            return {"missile_seeker": self.seeker if self.active else None,
                    "missile_seeker_conf": round(self.conf, 3) if self.active else 0.0,
                    "missile_warning": self.active}

    def _start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="missile-detector", daemon=True)
        self._thread.start()

    def _run(self):
        try:
            import mss
            import numpy as np
        except Exception as e:
            log.warning("missile detector: mss/numpy unavailable: %s", e)
            return
        if self._templates is None:
            try:
                self._templates = Templates()
            except Exception as e:
                log.warning("missile detector: templates failed to load: %s", e)
                return
        period = 1.0 / max(1.0, self.hz)
        with mss.mss() as sct:
            mon = _pick_primary_monitor(sct.monitors)
            W, H = mon["width"], mon["height"]
            log.info("MISL active: watching monitor %dx%d at (%s, %s), %d monitors", W, H,
                     mon.get("left"), mon.get("top"), len(sct.monitors) - 1)
            while not self._stop.is_set():
                with self._lock:
                    if not self.active or self.seeker:
                        done = not self.active
                        latched = self.seeker is not None
                    else:
                        done = latched = False
                if done:
                    return
                if latched:
                    time.sleep(0.1)
                    continue
                t = time.perf_counter()
                try:
                    x0, y0, x1, y1 = WIDE
                    box = {"left": mon["left"] + int(x0 * W), "top": mon["top"] + int(y0 * H),
                           "width": int((x1 - x0) * W), "height": int((y1 - y0) * H)}
                    shot = sct.grab(box)
                    arr = np.frombuffer(shot.rgb, np.uint8).reshape(shot.height, shot.width, 3)
                    # ROIs relative to the captured wide band
                    wx0, wy0, wx1, wy1 = WIDE
                    px0, py0, px1, py1 = PRIMARY
                    prim = ((px0 - wx0) / (wx1 - wx0), (py0 - wy0) / (wy1 - wy0),
                            (px1 - wx0) / (wx1 - wx0), (py1 - wy0) / (wy1 - wy0))
                    res = classify(arr, self._templates, rois=(prim, (0.0, 0.0, 1.0, 1.0)), frame_h=H)
                except Exception as e:
                    res = {"seeker": None}
                    with self._lock:
                        self._errors += 1
                        n_err = self._errors
                    if n_err <= 3:
                        log.warning("missile detector capture/classify error: %s", e)
                with self._lock:
                    self._frames += 1
                    self._best = max(self._best, float(res.get("top") or 0.0))
                if res.get("seeker"):
                    with self._lock:
                        if self.active and not self.seeker:
                            self.seeker, self.conf = res["seeker"], res["conf"]
                            self.last_ms = res.get("ms", 0.0)
                            fire = True
                            n_frames = self._frames
                        else:
                            fire = False
                    if fire:
                        log.info("seeker latched: %s conf %.3f roi %s %.1f ms after %d frames",
                                 res["seeker"], res.get("conf", 0.0), res.get("roi"), res.get("ms", 0.0), n_frames)
                        for fn in list(self._listeners):
                            try:
                                fn(res["seeker"])
                            except Exception:
                                pass
                dt = time.perf_counter() - t
                if dt < period:
                    time.sleep(period - dt)
