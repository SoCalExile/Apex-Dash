"""Pop-out MFD overlays for the Apex Dynamics Flight Dash (PySide6, original code).

Seven small frameless, always-on-top, translucent "glass" MFD windows that float over Star Citizen
(borderless windowed) and mirror data the main dash already computed:

    flight       Flight HUD            speed, altitude, radar alt, heading, G, mode pill
    shields      Shields & Hull        4 shield faces, hull, boost, H2 / QT fuel
    annunciator  Status Lights         the 10 caution lamps (PWR WPN THR SHLD COOL QDRV RADR PROX HIT MISL)
    combat       Combat Log            recent major combat / interdiction / breach events + HOT GRID
    nav          NAV Compass & Target  heading tape, location, NAV target bearing + distance
    power        Power                 WPN / ENG / SHD power state + powerplant state
    target       Target Intel          target ship intel, distance, CLOSING / OPENING / HOLDING range delta

Everything is driven by the existing dashmodel.Model and the snapshot dict nativedash builds in render();
there is no second telemetry parser here.

Layout (which overlays are on, geometry, opacity, lock) is saved to overlay_layout.json next to
native_dash.json and can be exported / imported as a shareable .json ("apex-dash-layout-v1").
Exported layouts only ever contain overlay settings - never passphrases, webhooks or tokens.
"""
from __future__ import annotations

import copy
import json
import math
import os
import sys
import time
from pathlib import Path

from PySide6.QtCore import Qt, QObject, QPoint, QRect, QRectF, QPointF, QTimer, Signal
from PySide6.QtGui import (QColor, QFont, QFontMetrics, QGuiApplication, QPainter, QPainterPath, QPen,
                           QPolygonF)
from PySide6.QtWidgets import (QApplication, QFileDialog, QGridLayout, QHBoxLayout, QLabel, QPushButton, QScrollArea,
                               QSlider, QVBoxLayout, QWidget)

import dashmodel as dm

try:
    import i18n
except Exception:                                   # pragma: no cover
    i18n = None

HERE = Path(__file__).resolve().parent
LAYOUT_FILE = HERE / "overlay_layout.json"
SCHEMA = "apex-dash-layout-v1"
LAYOUT_VERSION = 1

OPACITY_MIN, OPACITY_MAX, OPACITY_DEFAULT = 0.25, 1.00, 0.82
KINDS = ("flight", "shields", "annunciator", "combat", "nav", "power", "target", "fpsmap")
TITLES = {
    "flight": "FLIGHT HUD",
    "shields": "SHIELDS & HULL",
    "annunciator": "STATUS LIGHTS",
    "combat": "COMBAT LOG",
    "nav": "NAV COMPASS",
    "power": "POWER",
    "target": "TARGET INTEL",
    "fpsmap": "FPS MINIMAP",
}
DESCRIPTIONS = {
    "flight": "Speed, altitude and flight status",
    "shields": "Shield faces and hull",
    "annunciator": "Warning and status lights",
    "combat": "Recent combat events",
    "nav": "Heading and navigation compass",
    "power": "Power for weapons, engines and shields",
    "target": "Details about your current target",
    "fpsmap": "Minimap while you are on foot",
}
DEFAULT_SIZE = {
    "flight": (380, 230),
    "shields": (360, 260),
    "annunciator": (380, 190),
    "combat": (420, 250),
    "nav": (440, 220),
    "power": (340, 230),
    "target": (420, 240),
    "fpsmap": (380, 400),
}
MIN_SIZE = {
    "flight": (240, 150),
    "shields": (240, 170),
    "annunciator": (240, 130),
    "combat": (260, 150),
    "nav": (280, 150),
    "power": (220, 150),
    "target": (260, 150),
    "fpsmap": (240, 260),
}
MAX_SIDE = 4000

# palette (same sci-fi HUD colours as nativedash.py)
C_BG = QColor("#04080f")
C_PANEL = QColor("#07111e")
C_BORDER = QColor("#175a7a")
C_CYAN = QColor("#28e0ff")
C_CYAN_DIM = QColor("#156d8c")
C_GREEN = QColor("#2de88a")
C_AMBER = QColor("#ffaa22")
C_RED = QColor("#ff3b4e")
C_TEXT = QColor("#dff6ff")
C_MUTED = QColor("#5d84a6")
C_DIM = QColor("#1c344a")
MONO_FONT = "Consolas"
UI_FONT = "Bahnschrift"
DASH = "—"

HEADER_H = 26
GRIP = 22


# --------------------------------------------------------------------------- translation
_REV: dict | None = None


def L(text):
    """Translate an English UI label through locales/*.json (same reverse-lookup idea as nativedash.L)."""
    global _REV
    if i18n is None or not isinstance(text, str) or not text:
        return text
    try:
        if _REV is None:
            rev = dict(i18n.en_index())
            for code in i18n.load_all():
                for k, v in i18n.load_pack(code).items():
                    if k != "_meta" and isinstance(v, str) and v:
                        rev.setdefault(v, k)
            _REV = rev
        key = _REV.get(text)
        return i18n.tr(key, text) if key else text
    except Exception:
        return text


# --------------------------------------------------------------------------- layout data (pure, testable)
def _num(v):
    if isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def clamp_opacity(v, default=OPACITY_DEFAULT) -> float:
    """Opacity as a fraction 0.25..1.00. Accepts 0.82 or 82 (percent); junk -> default."""
    f = _num(v)
    if f is None:
        return default
    if f > 1.0:
        f = f / 100.0
    return round(max(OPACITY_MIN, min(OPACITY_MAX, f)), 3)


def default_geometry(kind: str, index: int | None = None, screen: QRect | None = None) -> dict:
    idx = KINDS.index(kind) if index is None else index
    w, h = DEFAULT_SIZE[kind]
    if screen is None:
        screen = QRect(0, 0, 1920, 1080)
    if kind == "fpsmap":
        # FPS minimap: right side of the main (game) monitor, upper area, clear of the centre reticle and
        # the bottom HUD
        try:
            ps = QGuiApplication.primaryScreen()
            if ps is not None:
                screen = ps.availableGeometry()
        except Exception:
            pass
        return {"x": int(screen.x() + screen.width() - w - 28), "y": int(screen.y() + screen.height() * 0.14),
                "w": int(w), "h": int(h)}
    col, row = idx % 3, idx // 3
    x = screen.x() + 40 + col * 40
    y = screen.y() + 40 + row * 60 + (idx % 3) * 0
    # cascade: spread the six defaults so they don't stack exactly on top of each other
    x = screen.x() + 30 + col * (min(w, max(260, (screen.width() - 60) // 3)) + 12)
    y = screen.y() + 30 + row * 300
    return {"x": int(x), "y": int(y), "w": int(w), "h": int(h)}


def default_layout(screen: QRect | None = None) -> dict:
    return {
        "schema": SCHEMA,
        "version": LAYOUT_VERSION,
        "opacity": OPACITY_DEFAULT,
        "locked": False,
        "fps_map_auto_foot": False,
        "overlays": {k: {"enabled": False, "chosen": True, **default_geometry(k, i, screen)} for i, k in enumerate(KINDS)},
    }


def screen_rects(screens=None) -> list[QRect]:
    if screens is not None:
        return [QRect(s) for s in screens]
    try:
        rects = [s.availableGeometry() for s in QGuiApplication.screens()]
    except Exception:
        rects = []
    return rects or [QRect(0, 0, 1920, 1080)]


def clamp_geometry(kind: str, g: dict, screens=None) -> dict:
    """Sane size (>= minimum, <= MAX_SIDE) and a position that keeps the overlay reachable on a screen."""
    rects = screen_rects(screens)
    mw, mh = MIN_SIZE[kind]
    w = _num(g.get("w"))
    h = _num(g.get("h"))
    w = int(DEFAULT_SIZE[kind][0] if w is None else w)
    h = int(DEFAULT_SIZE[kind][1] if h is None else h)
    w = max(mw, min(MAX_SIDE, w))
    h = max(mh, min(MAX_SIDE, h))
    x, y = _num(g.get("x")), _num(g.get("y"))
    if x is None or y is None:
        d = default_geometry(kind, screen=rects[0])
        x, y = d["x"], d["y"]
    x, y = int(x), int(y)
    # pick the screen that shows most of the overlay; if none does, use the primary (first) screen
    r = QRect(x, y, w, h)
    best, best_area = None, 0
    for s in rects:
        i = r.intersected(s)
        area = max(0, i.width()) * max(0, i.height())
        if area > best_area:
            best, best_area = s, area
    if best is None or best_area < 40 * 20:
        best = rects[0]
        d = default_geometry(kind, screen=best)
        x, y = d["x"], d["y"]
    # keep size within the screen, then keep the whole window on it
    w = min(w, max(mw, best.width()))
    h = min(h, max(mh, best.height()))
    x = max(best.x(), min(x, best.x() + best.width() - w))
    y = max(best.y(), min(y, best.y() + best.height() - h))
    return {"x": int(x), "y": int(y), "w": int(w), "h": int(h)}


_SECRET_WORDS = ("secret", "passphrase", "password", "webhook", "token", "key", "auth", "cookie", "credential")


def sanitize_layout(data, screens=None, clamp_pos: bool = True) -> dict:
    """Return a clean layout from arbitrary parsed JSON: unknown keys (and anything secret-looking) dropped,
    sizes / opacity / positions clamped. Raises ValueError if it is not a layout at all."""
    if not isinstance(data, dict):
        raise ValueError("not a layout object")
    schema = data.get("schema")
    if schema is not None and schema != SCHEMA:
        raise ValueError("unknown layout schema")
    ov = data.get("overlays")
    if schema is None and not isinstance(ov, dict):
        raise ValueError("no overlays in file")
    if ov is not None and not isinstance(ov, dict):
        raise ValueError("overlays must be an object")
    rects = screen_rects(screens)
    out = default_layout(rects[0])
    if "opacity" in data:
        out["opacity"] = clamp_opacity(data.get("opacity"))
    if "locked" in data:
        out["locked"] = bool(data.get("locked")) if isinstance(data.get("locked"), (bool, int)) else False
    saved_chosen = False
    for kind in KINDS:
        src = (ov or {}).get(kind)
        if isinstance(src, dict) and isinstance(src.get("chosen"), bool):
            saved_chosen = True
            break
    any_enabled = False
    for kind in KINDS:
        src = (ov or {}).get(kind)
        if isinstance(src, dict) and src.get("enabled") is True:
            any_enabled = True
            break
    for kind in KINDS:
        src = (ov or {}).get(kind)
        if not isinstance(src, dict):
            # Older files can omit an overlay. Keep its position default and, when the
            # file never stored choices, treat a missing overlay as chosen.
            if not saved_chosen:
                out["overlays"][kind]["chosen"] = True if not any_enabled else False
            continue
        cur = out["overlays"][kind]
        if isinstance(src.get("enabled"), bool):
            cur["enabled"] = src["enabled"]
        if isinstance(src.get("chosen"), bool):
            cur["chosen"] = src["chosen"]
        elif not saved_chosen:
            # Existing files used enabled as "shown last time". If any overlay was on,
            # those are the ones the user was using. If all were off, the overlays were
            # only hidden, so keep every overlay chosen and POP-OUT can bring them back.
            cur["chosen"] = bool(cur["enabled"]) if any_enabled else True
        g = {k: src.get(k, cur[k]) for k in ("x", "y", "w", "h")}
        if clamp_pos:
            cur.update(clamp_geometry(kind, g, rects))
        else:
            # keep the saved position (it is clamped to the real screens when the layout is loaded)
            mw, mh = MIN_SIZE[kind]
            for k, dflt, lo in (("w", DEFAULT_SIZE[kind][0], mw), ("h", DEFAULT_SIZE[kind][1], mh)):
                v = _num(g.get(k))
                cur[k] = int(max(lo, min(MAX_SIDE, dflt if v is None else v)))
            for k in ("x", "y"):
                v = _num(g.get(k))
                cur[k] = int(cur[k] if v is None else v)

    af = data.get("fps_map_auto_foot")
    out["fps_map_auto_foot"] = bool(af) if isinstance(af, (bool, int)) else False
    main = data.get("main")
    if isinstance(main, dict):
        mode = main.get("mode")
        if isinstance(mode, str) and mode.upper() in ("FLIGHT", "MINING", "FPS", "NAV"):
            out["main"] = {"mode": mode.upper()}
    return out


def export_payload(layout: dict, main_mode: str | None = None) -> dict:
    """Shareable copy: only whitelisted overlay fields."""
    clean = sanitize_layout(layout, clamp_pos=False)
    out = {"schema": SCHEMA, "version": LAYOUT_VERSION, "opacity": clean["opacity"], "locked": clean["locked"],
           "fps_map_auto_foot": bool(clean.get("fps_map_auto_foot", False)),
           "overlays": {k: {f: clean["overlays"][k][f] for f in ("enabled", "chosen", "x", "y", "w", "h")} for k in KINDS}}
    mode = main_mode or (clean.get("main") or {}).get("mode")
    if isinstance(mode, str) and mode.upper() in ("FLIGHT", "MINING", "FPS", "NAV"):
        out["main"] = {"mode": mode.upper()}
    return out


def _atomic_write(path: Path, text: str):
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def load_layout(path: Path | str = LAYOUT_FILE, screens=None) -> dict:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
        return sanitize_layout(data, screens)
    except Exception:
        lay = default_layout(screen_rects(screens)[0])
        for k in KINDS:
            lay["overlays"][k].update(clamp_geometry(k, lay["overlays"][k], screens))
        return lay


def save_layout(layout: dict, path: Path | str = LAYOUT_FILE) -> bool:
    try:
        _atomic_write(Path(path), json.dumps(export_payload(layout), indent=1))
        return True
    except Exception:
        return False


def read_layout_file(path: Path | str, screens=None) -> dict:
    """Parse + validate an exported layout. Raises ValueError with a short reason."""
    p = Path(path)
    try:
        raw = p.read_text(encoding="utf-8-sig")
    except Exception:
        raise ValueError("cannot read file")
    if len(raw) > 1_000_000:
        raise ValueError("file too large")
    try:
        data = json.loads(raw)
    except Exception:
        raise ValueError("not valid JSON")
    return sanitize_layout(data, screens)


def write_layout_file(layout: dict, path: Path | str, main_mode: str | None = None) -> bool:
    p = Path(path)
    if p.suffix.lower() != ".json":
        p = p.with_suffix(".json")
    try:
        _atomic_write(p, json.dumps(export_payload(layout, main_mode), indent=1))
        return True
    except Exception:
        return False


# --------------------------------------------------------------------------- Windows click-through
GWL_EXSTYLE = -20
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_LAYERED = 0x00080000
WS_EX_NOACTIVATE = 0x08000000


def win32_set_click_through(hwnd: int, on: bool) -> bool:
    """Toggle WS_EX_TRANSPARENT (+ WS_EX_LAYERED) on a Windows window. No-op elsewhere."""
    if not sys.platform.startswith("win") or not hwnd:
        return False
    try:
        import ctypes
        u = ctypes.windll.user32
        get = getattr(u, "GetWindowLongPtrW", None) or u.GetWindowLongW
        put = getattr(u, "SetWindowLongPtrW", None) or u.SetWindowLongW
        style = int(get(int(hwnd), GWL_EXSTYLE))
        new = style | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE
        if on:
            new |= WS_EX_LAYERED | WS_EX_TRANSPARENT
        else:
            new &= ~WS_EX_TRANSPARENT
        if new != style:
            put(int(hwnd), GWL_EXSTYLE, new)
        return True
    except Exception:
        return False


# --------------------------------------------------------------------------- painting helpers
def chamfer_path(rect: QRectF, cut: float = 8.0) -> QPainterPath:
    x, y, w, h = rect.x(), rect.y(), rect.width(), rect.height()
    c = max(2.0, min(cut, w * 0.25, h * 0.25))
    path = QPainterPath()
    path.moveTo(x + c, y)
    path.lineTo(x + w - c, y)
    path.lineTo(x + w, y + c)
    path.lineTo(x + w, y + h - c)
    path.lineTo(x + w - c, y + h)
    path.lineTo(x + c, y + h)
    path.lineTo(x, y + h - c)
    path.lineTo(x, y + c)
    path.closeSubpath()
    return path


def _font(family, px, bold=True, spacing=0.0):
    f = QFont(family)
    f.setPixelSize(max(6, int(px)))
    f.setBold(bold)
    if spacing:
        f.setLetterSpacing(QFont.AbsoluteSpacing, spacing)
    return f


def _fit_px(text, family, max_w, start_px, bold=True, min_px=7):
    px = int(start_px)
    while px > min_px and QFontMetrics(_font(family, px, bold)).horizontalAdvance(text) > max_w:
        px -= 1
    return px


def _pct(frac):
    return DASH if frac is None else f"{round(max(0.0, min(1.0, frac)) * 100)}%"


def _frac_color(frac, low=0.25, mid=0.5, base=C_CYAN):
    if frac is None:
        return C_MUTED
    if frac < low:
        return C_RED
    if frac < mid:
        return C_AMBER
    return base


def _draw_bar(p: QPainter, r: QRectF, frac, color: QColor):
    p.setPen(QPen(C_DIM, 1.0))
    p.setBrush(QColor(6, 16, 28, 200))
    p.drawRect(r)
    if frac is not None and frac > 0:
        f = max(0.0, min(1.0, float(frac)))
        p.setPen(Qt.NoPen)
        p.setBrush(color)
        p.drawRect(QRectF(r.x() + 1, r.y() + 1, (r.width() - 2) * f, r.height() - 2))


def _text(p, r, text, color, px, align=Qt.AlignLeft | Qt.AlignVCenter, family=UI_FONT, bold=True, spacing=0.0,
          fit=True):
    text = str(text)
    if fit:
        px = _fit_px(text, family, r.width(), px, bold)
    p.setFont(_font(family, px, bold, spacing))
    p.setPen(color)
    p.drawText(r, align, text)


# --------------------------------------------------------------------------- overlay window
class OverlayWindow(QWidget):
    """One frameless translucent MFD overlay. Subclasses implement paint_content()."""

    kind = "flight"
    changed = Signal()          # geometry / enabled changed by the user -> manager saves
    closeRequested = Signal(str)

    def __init__(self, kind: str, manager=None):
        super().__init__(None)
        self.kind = kind
        self.manager = manager
        self.locked = False
        self.opacity = OPACITY_DEFAULT
        self.data: dict = {}
        self._drag_from: QPoint | None = None
        self._drag_origin: QPoint | None = None
        self._resize_from: QPoint | None = None
        self._resize_size = None
        self._placed = False
        flags = Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool | Qt.WindowDoesNotAcceptFocus
        self.setWindowFlags(flags)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WA_NoSystemBackground, True)
        self.setFocusPolicy(Qt.NoFocus)
        self.setWindowTitle(f"Apex Dash · {TITLES[kind]}")
        self.setMouseTracking(True)
        mw, mh = MIN_SIZE[kind]
        self.setMinimumSize(mw, mh)
        self.resize(*DEFAULT_SIZE[kind])

    # ---- state
    def set_data(self, data: dict):
        if data != self.data:
            self.data = data
            self.update()

    def set_opacity_level(self, opacity: float):
        opacity = clamp_opacity(opacity)
        if opacity != self.opacity:
            self.opacity = opacity
            self.update()

    def set_locked(self, locked: bool):
        locked = bool(locked)
        if locked == self.locked and self._placed:
            self._apply_native_click_through()
            return
        self.locked = locked
        was_visible = self.isVisible()
        self.setWindowFlag(Qt.WindowTransparentForInput, locked)
        if was_visible:
            self.show()
        self._apply_native_click_through()
        self.update()

    def _apply_native_click_through(self):
        try:
            win32_set_click_through(int(self.winId()), self.locked)
        except Exception:
            pass

    def showEvent(self, e):
        super().showEvent(e)
        self._placed = True
        self._apply_native_click_through()

    def geometry_dict(self) -> dict:
        g = self.geometry()
        return {"x": g.x(), "y": g.y(), "w": g.width(), "h": g.height()}

    # ---- interaction (only when unlocked)
    def _in_header(self, pos) -> bool:
        return pos.y() <= HEADER_H

    def _in_grip(self, pos) -> bool:
        return pos.x() >= self.width() - GRIP and pos.y() >= self.height() - GRIP

    def _in_close(self, pos) -> bool:
        return pos.y() <= HEADER_H and pos.x() >= self.width() - HEADER_H

    def mousePressEvent(self, e):
        if self.locked or e.button() != Qt.LeftButton:
            return super().mousePressEvent(e)
        pos = e.position().toPoint()
        gp = e.globalPosition().toPoint()
        if self._in_close(pos):
            self.closeRequested.emit(self.kind)
            return
        if self._in_grip(pos):
            self._resize_from = gp
            self._resize_size = self.size()
            return
        if self._in_header(pos):
            self._drag_from = gp
            self._drag_origin = self.pos()
            return
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e):
        gp = e.globalPosition().toPoint()
        if self._resize_from is not None and self._resize_size is not None:
            d = gp - self._resize_from
            mw, mh = MIN_SIZE[self.kind]
            self.resize(max(mw, self._resize_size.width() + d.x()), max(mh, self._resize_size.height() + d.y()))
            return
        if self._drag_from is not None and self._drag_origin is not None:
            self.move(self._drag_origin + (gp - self._drag_from))
            return
        pos = e.position().toPoint()
        if not self.locked:
            if self._in_grip(pos):
                self.setCursor(Qt.SizeFDiagCursor)
            elif self._in_header(pos):
                self.setCursor(Qt.SizeAllCursor)
            else:
                self.unsetCursor()
        super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e):
        if self._drag_from is not None or self._resize_from is not None:
            self._drag_from = self._drag_origin = None
            self._resize_from = self._resize_size = None
            self.changed.emit()
        super().mouseReleaseEvent(e)

    # ---- painting
    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        r = QRectF(self.rect()).adjusted(1.0, 1.0, -1.0, -1.0)
        path = chamfer_path(r, 10.0)
        bg = QColor(C_BG)
        bg.setAlphaF(self.opacity)
        p.fillPath(path, bg)
        # faint inner glass tint
        tint = QColor(C_PANEL)
        tint.setAlphaF(min(1.0, self.opacity * 0.35))
        p.fillPath(path, tint)
        border = QColor(C_BORDER)
        border.setAlpha(230 if not self.locked else 150)
        p.setPen(QPen(border, 1.4))
        p.setBrush(Qt.NoBrush)
        p.drawPath(path)
        # corner ticks
        p.setPen(QPen(QColor(40, 224, 255, 170), 1.6))
        t = 12.0
        for (cx, cy, sx, sy) in ((r.left() + 10, r.top(), 1, 0), (r.right() - 10, r.top(), -1, 0)):
            pass
        p.drawLine(QPointF(r.left() + 10, r.top()), QPointF(r.left() + 10 + t, r.top()))
        p.drawLine(QPointF(r.right() - 10 - t, r.top()), QPointF(r.right() - 10, r.top()))

        head = QRectF(r.left(), r.top(), r.width(), HEADER_H)
        if not self.locked:
            hb = QColor("#0a192b")
            hb.setAlphaF(min(1.0, self.opacity + 0.1))
            p.save()
            p.setClipPath(path)
            p.fillRect(head, hb)
            p.restore()
            p.setPen(QPen(QColor(C_CYAN_DIM), 1.0))
            p.drawLine(QPointF(r.left() + 2, r.top() + HEADER_H), QPointF(r.right() - 2, r.top() + HEADER_H))
            # drag dots
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(C_CYAN_DIM))
            for i in range(3):
                p.drawEllipse(QPointF(r.left() + 12 + i * 6, r.top() + HEADER_H / 2), 1.6, 1.6)
        title_col = C_CYAN if not self.locked else QColor(40, 224, 255, 190)
        if not self.locked:
            _text(p, head.adjusted(34, 0, -HEADER_H - 4, 0), L(TITLES[self.kind]), title_col, 12, spacing=1.6)
        if not self.locked:
            # close box
            cb = QRectF(r.right() - HEADER_H + 5, r.top() + 5, HEADER_H - 10, HEADER_H - 10)
            p.setPen(QPen(QColor("#7fb4d4"), 1.2))
            p.drawLine(cb.topLeft(), cb.bottomRight())
            p.drawLine(cb.topRight(), cb.bottomLeft())
            # resize grip
            p.setPen(QPen(QColor(C_CYAN), 1.4))
            bx, by = r.right() - 5, r.bottom() - 5
            for i in range(3):
                o = 4 + i * 5
                p.drawLine(QPointF(bx - o, by), QPointF(bx, by - o))

        top = r.top() + (HEADER_H if not self.locked else 18)
        content = QRectF(r.left() + 10, top + 4, r.width() - 20, r.bottom() - top - 12)
        if self.locked:
            _text(p, QRectF(r.left() + 12, r.top() + 3, r.width() - 24, 15), L(TITLES[self.kind]), title_col, 10,
                  spacing=1.6)
        if content.width() > 20 and content.height() > 20:
            p.save()
            p.setClipRect(content.adjusted(-4, -4, 4, 4))
            try:
                self.paint_content(p, content)
            except Exception:
                pass
            p.restore()
        p.end()

    def paint_content(self, p: QPainter, r: QRectF):
        pass


# --------------------------------------------------------------------------- the six MFDs
class FlightOverlay(OverlayWindow):
    kind = "flight"

    def paint_content(self, p, r):
        d = self.data
        mode = d.get("mode_label") or DASH
        pill_h = max(18.0, r.height() * 0.16)
        pill = QRectF(r.right() - r.width() * 0.42, r.top(), r.width() * 0.42, pill_h)
        pc = C_AMBER if "SCM" in str(mode) else C_CYAN
        p.setPen(QPen(pc, 1.2))
        p.setBrush(QColor(pc.red(), pc.green(), pc.blue(), 40))
        p.drawPath(chamfer_path(pill, 5.0))
        _text(p, pill, mode, pc, pill_h * 0.62, Qt.AlignCenter, spacing=1.2)

        spd_h = r.height() * 0.46
        spd_r = QRectF(r.left(), r.top() + pill_h * 0.2, r.width() * 0.56, spd_h)
        _text(p, QRectF(spd_r.left(), spd_r.top(), spd_r.width(), spd_h * 0.24), L("SPEED"), C_MUTED, spd_h * 0.2,
              spacing=1.4)
        _text(p, QRectF(spd_r.left(), spd_r.top() + spd_h * 0.2, spd_r.width(), spd_h * 0.8),
              d.get("speed_txt", DASH), C_TEXT, spd_h * 0.78, family=MONO_FONT)
        _text(p, QRectF(r.left() + r.width() * 0.57, r.top() + pill_h + 2, r.width() * 0.43, spd_h * 0.3), "m/s",
              C_MUTED, spd_h * 0.22, Qt.AlignLeft | Qt.AlignBottom, family=MONO_FONT)

        rows = [("ALT", d.get("alt_txt", DASH), "m"), ("RAD ALT", d.get("ralt_txt", DASH), "m"),
                ("HDG", d.get("hdg_txt", DASH), ""), ("G-FORCE", d.get("gm_txt", DASH), "G")]
        top = r.top() + spd_h + 4
        rh = (r.bottom() - top) / 2.0
        cw = r.width() / 4.0
        for i, (name, val, unit) in enumerate(rows):
            cx = r.left() + i * cw
            cell = QRectF(cx + 3, top, cw - 6, rh * 2)
            p.setPen(QPen(QColor("#0f2c42"), 1.0))
            p.setBrush(QColor(7, 20, 34, 150))
            p.drawPath(chamfer_path(cell, 4.0))
            _text(p, QRectF(cell.left() + 2, cell.top() + 2, cell.width() - 4, cell.height() * 0.34), L(name),
                  C_MUTED, cell.height() * 0.24, Qt.AlignCenter, spacing=1.0)
            txt = str(val) + (f" {unit}" if unit and val != DASH else "")
            _text(p, QRectF(cell.left() + 2, cell.top() + cell.height() * 0.34, cell.width() - 4, cell.height() * 0.62),
                  txt, C_CYAN, cell.height() * 0.46, Qt.AlignCenter, family=MONO_FONT)


class ShieldsOverlay(OverlayWindow):
    kind = "shields"

    def paint_content(self, p, r):
        d = self.data
        faces = list(d.get("shield_faces") or [])
        names = ["FRONT", "REAR", "LEFT", "RIGHT"]
        fh = r.height() * 0.52
        gap = 6.0
        fw = (r.width() - gap * 3) / 4.0
        for i in range(4):
            f = faces[i] if i < len(faces) else None
            x = r.left() + i * (fw + gap)
            col = _frac_color(f, 0.2, 0.5, QColor("#3aa0ff"))
            _text(p, QRectF(x, r.top(), fw, fh * 0.2), L(names[i]), C_MUTED, fh * 0.17, Qt.AlignCenter, spacing=1.0)
            bar = QRectF(x + fw * 0.3, r.top() + fh * 0.22, fw * 0.4, fh * 0.52)
            p.setPen(QPen(C_DIM, 1.0))
            p.setBrush(QColor(6, 16, 28, 200))
            p.drawRect(bar)
            if f is not None and f > 0:
                hh = (bar.height() - 2) * max(0.0, min(1.0, f))
                p.setPen(Qt.NoPen)
                p.setBrush(col)
                p.drawRect(QRectF(bar.x() + 1, bar.bottom() - 1 - hh, bar.width() - 2, hh))
            _text(p, QRectF(x, r.top() + fh * 0.76, fw, fh * 0.24), _pct(f), col, fh * 0.22, Qt.AlignCenter,
                  family=MONO_FONT)
        rows = [("SHIELDS", d.get("shield_level"), QColor("#3aa0ff")), ("HULL", d.get("hull"), C_GREEN),
                ("BOOST", None if d.get("boost_pct") is None else d.get("boost_pct") / 100.0,
                 QColor(d.get("boost_col") or "#2f9be0")),
                ("H2 FUEL", d.get("h2_frac"), C_CYAN), ("QT FUEL", d.get("qt_frac"), C_CYAN)]
        top = r.top() + fh + 2
        rh = (r.bottom() - top) / len(rows)
        for i, (name, frac, base) in enumerate(rows):
            y = top + i * rh
            col = _frac_color(frac, 0.15, 0.35, base) if name != "BOOST" else base
            _text(p, QRectF(r.left(), y, r.width() * 0.26, rh), L(name), C_MUTED, rh * 0.55, spacing=1.0)
            _draw_bar(p, QRectF(r.left() + r.width() * 0.27, y + rh * 0.25, r.width() * 0.55, rh * 0.5), frac, col)
            _text(p, QRectF(r.left() + r.width() * 0.84, y, r.width() * 0.16, rh), _pct(frac), col, rh * 0.62,
                  Qt.AlignRight | Qt.AlignVCenter, family=MONO_FONT)


class AnnunciatorOverlay(OverlayWindow):
    kind = "annunciator"

    def paint_content(self, p, r):
        lamps = self.data.get("lamps") or {}
        cols, rows = 5, 2
        gap = 5.0
        cw = (r.width() - gap * (cols - 1)) / cols
        ch = (r.height() - gap * (rows - 1)) / rows
        for i, (k, label) in enumerate(dm.ANN):
            st = lamps.get(k, "")
            x = r.left() + (i % cols) * (cw + gap)
            y = r.top() + (i // cols) * (ch + gap)
            cell = QRectF(x, y, cw, ch)
            if st == "major":
                bg, bd, fg, led = QColor(77, 11, 20, 235), C_RED, QColor("#ffb8bf"), C_RED
            elif st == "minor":
                bg, bd, fg, led = QColor(66, 43, 4, 235), C_AMBER, QColor("#ffe29a"), C_AMBER
            elif st == "nom":
                bg, bd, fg, led = QColor(8, 41, 29, 220), QColor("#25b874"), QColor("#7dffbe"), C_GREEN
            elif st == "dim":
                bg, bd, fg, led = QColor(7, 18, 30, 200), QColor("#153047"), QColor("#3c5d78"), QColor("#13283a")
            else:
                bg, bd, fg, led = QColor(7, 18, 30, 200), QColor("#153047"), QColor("#3c5d78"), QColor("#13283a")
            path = chamfer_path(cell, 5.0)
            p.fillPath(path, bg)
            p.setPen(QPen(bd, 1.5 if st in ("major", "minor", "nom") else 1.0))
            p.setBrush(Qt.NoBrush)
            p.drawPath(path)
            p.setPen(Qt.NoPen)
            p.setBrush(led)
            lw = cw * 0.56
            p.drawRect(QRectF(cell.center().x() - lw / 2, cell.top() + 3, lw, 3))
            _text(p, cell.adjusted(2, 5, -2, -1), lamps.get(k + "_text") or label, fg, ch * 0.36, Qt.AlignCenter,
                  spacing=1.2)


_COMBAT_KIND = {"kill": ("KILL", "#2de88a"), "death": ("DEATH", "#ff3b4e"), "ship_kill": ("SHIP", "#ffaa22"),
                "ship_loss": ("SHIP", "#ff8a3b"), "nearby": ("NEAR", "#5d84a6"),
                "missile_lock": ("LOCK", "#ffb62e"), "shield_hit": ("HIT", "#ffb62e"),
                "hull_hit": ("HIT", "#ffb62e"), "injury": ("HIT", "#ffb62e"),
                "interdicted": ("SNARE", "#ff5a3b"), "breach": ("BREACH", "#ff2a3c")}
_MAJOR = {"kill", "death", "ship_kill", "ship_loss", "nearby", "interdicted", "breach"}


def combat_lines(snap, limit=8) -> list[tuple[str, str, str, str]]:
    """[(tag, colour, text, hh:mm)] newest first, same major-event filter as the dash Combat Log card."""
    snap = snap if isinstance(snap, dict) else {}
    out = []
    me = snap.get("player") or ""
    for e in [e for e in (snap.get("events") or []) if isinstance(e, dict) and e.get("kind") in _MAJOR][:limit]:
        kind = e.get("kind")
        tag, col = _COMBAT_KIND.get(kind, ("NEAR", "#5d84a6"))
        killer = e.get("killer_display") or e.get("killer") or ""
        victim = e.get("victim_display") or e.get("victim") or ""
        ship = e.get("vehicle") or ""
        if kind == "interdicted":
            txt = L("INTERDICTED")
        elif kind == "breach":
            txt = e.get("summary") or e.get("other_display") or e.get("other") or victim or "?"
        elif kind == "ship_kill":
            txt = f"{killer or me or '?'} → {ship or '?'}"
        elif kind == "ship_loss":
            txt = f"{killer or '?'} → {ship or me or '?'}"
        elif kind == "nearby" and e.get("type") == "vehicle":
            tag, col = "HOT", "#ff6a2a"
            txt = f"{killer or '?'} → {ship or victim or '?'}"
        elif kind == "nearby":
            txt = f"{killer or '?'} → {victim or '?'}"
        elif kind == "death":
            txt = f"{killer or '?'} → {victim or me or '?'}"
        elif kind == "kill":
            txt = f"{killer or me or '?'} → {victim or '?'}"
        else:
            txt = e.get("other_display") or e.get("other") or victim or "?"
        try:
            hhmm = time.strftime("%H:%M", time.localtime(float(e.get("ts_unix") or 0)))
        except Exception:
            hhmm = ""
        out.append((tag, col, str(txt), hhmm))
    return out


class CombatOverlay(OverlayWindow):
    kind = "combat"

    def paint_content(self, p, r):
        snap = self.data.get("combat")
        snap = snap if isinstance(snap, dict) else {}
        y = r.top()
        hg = snap.get("hot_grid") or {}
        active = bool(hg.get("active"))
        ts = hg.get("last_ts")
        try:
            if active and ts and time.time() - float(ts) > 300.0:
                active = False
        except Exception:
            pass
        line_h = max(16.0, min(28.0, r.height() / 7.0))
        if active:
            box = QRectF(r.left(), y, r.width(), line_h)
            p.fillRect(box, QColor(255, 106, 42, 50))
            _text(p, box.adjusted(6, 0, -6, 0), f"HOT GRID · {int(hg.get('count') or 0)} {L('PVP')}",
                  QColor("#ff8a2a"), line_h * 0.62, spacing=1.2)
            y += line_h + 3
        s = snap.get("stats") or {}
        stats = (f"{L('PVP')} {int(s.get('kills_pvp') or 0)}   NPC {int(s.get('kills_npc') or 0)}   "
                 f"D {int(s.get('deaths') or 0)}   {L('SHIPS')} {int(s.get('ships_destroyed') or 0)}")
        _text(p, QRectF(r.left(), y, r.width(), line_h * 0.8), stats, C_MUTED, line_h * 0.5, family=MONO_FONT)
        y += line_h * 0.8 + 2
        lines = combat_lines(snap, limit=12)
        if not lines:
            msg = L("No combat events yet") if snap.get("log_found") else L("Waiting for Game.log")
            _text(p, QRectF(r.left(), y, r.width(), line_h), msg, C_MUTED, line_h * 0.55)
            return
        for tag, col, txt, hhmm in lines:
            if y + line_h > r.bottom() + 1:
                break
            row = QRectF(r.left(), y, r.width(), line_h)
            tag_w = r.width() * 0.17
            _text(p, QRectF(row.left(), y, tag_w, line_h), L(tag), QColor(col), line_h * 0.58, family=MONO_FONT)
            time_w = r.width() * 0.14
            _text(p, QRectF(row.left() + tag_w, y, row.width() - tag_w - time_w, line_h), txt, C_TEXT,
                  line_h * 0.58, family=MONO_FONT, bold=False)
            _text(p, QRectF(row.right() - time_w, y, time_w, line_h), hhmm, C_MUTED, line_h * 0.5,
                  Qt.AlignRight | Qt.AlignVCenter, family=MONO_FONT, bold=False)
            y += line_h


_CARDINALS = {0: "N", 45: "NE", 90: "E", 135: "SE", 180: "S", 225: "SW", 270: "W", 315: "NW"}


class NavOverlay(OverlayWindow):
    kind = "nav"

    def paint_content(self, p, r):
        d = self.data
        hdg = d.get("hdg_num")
        tape_h = max(26.0, r.height() * 0.30)
        tape = QRectF(r.left(), r.top(), r.width(), tape_h)
        p.fillRect(tape, QColor(4, 10, 18, 190))
        p.setPen(QPen(QColor("#153c59"), 1.0))
        p.drawRect(tape)
        if hdg is not None:
            p.save()
            p.setClipRect(tape)
            cx = tape.center().x()
            ppd = tape.width() / 120.0
            h = hdg % 360.0
            start = int(math.floor((h - 60) / 5.0) * 5)
            for deg in range(start, start + 130, 5):
                x = cx + (deg - h) * ppd
                dd = deg % 360
                major = dd % 15 == 0
                p.setPen(QPen(C_CYAN if major else C_CYAN_DIM, 1.2 if major else 1.0))
                p.drawLine(QPointF(x, tape.bottom()), QPointF(x, tape.bottom() - tape_h * (0.32 if major else 0.18)))
                if major:
                    lab_ = _CARDINALS.get(dd, f"{dd:03d}")
                    _text(p, QRectF(x - 20, tape.top() + 1, 40, tape_h * 0.5), lab_, C_TEXT, tape_h * 0.34,
                          Qt.AlignCenter, family=MONO_FONT)
            brg = d.get("target_bearing")
            if brg is not None:
                delta = ((brg - h + 540.0) % 360.0) - 180.0
                x = cx + delta * ppd
                col = QColor("#ffd23c")
                yb = tape.bottom() - 1
                p.setPen(QPen(QColor("#3a2600"), 1.0))
                p.setBrush(col)
                if x < tape.left() + 8 or x > tape.right() - 8:
                    edge = tape.left() + 8 if x < tape.left() + 8 else tape.right() - 8
                    sgn = -1.0 if x < tape.left() + 8 else 1.0
                    p.drawPolygon(QPolygonF([QPointF(edge + sgn * 7, yb - 8), QPointF(edge - sgn * 2, yb - 15),
                                             QPointF(edge - sgn * 2, yb - 1)]))
                else:
                    rr = 6.0
                    p.drawPolygon(QPolygonF([QPointF(x, yb - 2 * rr), QPointF(x + rr, yb - rr), QPointF(x, yb),
                                             QPointF(x - rr, yb - rr)]))
            p.restore()
            p.setPen(QPen(QColor("#ffffff"), 1.6))
            p.drawLine(QPointF(cx, tape.top()), QPointF(cx, tape.bottom()))
        htxt = d.get("hdg_txt") or DASH

        y = tape.bottom() + 3
        rest = r.bottom() - y
        brg = d.get("target_bearing")
        cue = d.get("cue") or ""
        qt_hint = d.get("qt_line") or d.get("qt_hint") or ""
        has_target = brg is not None or bool(d.get("target_name"))
        if has_target and cue:
            # Guide Me layout: big inline cue, target + distance/ETA, nearest QT hint
            rh = rest / 3.0
            kind = d.get("cue_kind")
            ctxt = cue
            if kind == "left":
                ctxt = "◀  " + cue
            elif kind == "right":
                ctxt = cue + "  ▶"
            elif kind == "behind":
                ctxt = "◀▶  " + cue
            px = _fit_px(ctxt, UI_FONT, r.width() - 8, rh * 0.82, min_px=9)
            _text(p, QRectF(r.left(), y, r.width(), rh), ctxt, QColor(d.get("cue_col") or "#ffb62e"), px,
                  Qt.AlignCenter, spacing=1.0)
            y += rh
            name = d.get("target_name") or L("TARGET")
            dist = d.get("target_distance") or ""
            left = (f"{dist} · " if dist else "") + name
            right = []
            if brg is not None:
                right.append(f"{L('BRG')} {int(round(brg)) % 360:03d}°")
            if d.get("target_eta"):
                right.append(f"{L('ETA')} {d.get('target_eta')}")
            rtxt = "  ·  ".join(right)
            rpx = max(8.0, rh * 0.5)
            rw = r.width() * 0.42 if rtxt else 0.0
            _text(p, QRectF(r.left(), y, r.width() - rw - 6, rh), left, QColor("#ffd23c"),
                  _fit_px(left, UI_FONT, r.width() - rw - 6, rpx, min_px=8))
            if rtxt:
                _text(p, QRectF(r.right() - rw, y, rw, rh), rtxt, C_TEXT, _fit_px(rtxt, MONO_FONT, rw, rpx, min_px=8),
                      Qt.AlignRight | Qt.AlignVCenter, family=MONO_FONT)
            y += rh
            if qt_hint:
                _text(p, QRectF(r.left(), y, r.width(), rh), qt_hint, QColor("#9fe8ff"),
                      _fit_px(qt_hint, UI_FONT, r.width() - 4, rh * 0.48, min_px=7), Qt.AlignCenter)
            else:
                loc = d.get("location_txt") or ""
                _text(p, QRectF(r.left(), y, r.width(), rh), loc, C_MUTED, rh * 0.45, Qt.AlignCenter)
            return
        rh = rest / 3.0
        _text(p, QRectF(r.left(), y, r.width() * 0.25, rh), L("HDG"), C_MUTED, rh * 0.45, spacing=1.0)
        _text(p, QRectF(r.left() + r.width() * 0.25, y, r.width() * 0.3, rh), htxt, C_CYAN, rh * 0.8,
              family=MONO_FONT)
        loc = d.get("location_txt") or DASH
        _text(p, QRectF(r.left() + r.width() * 0.55, y, r.width() * 0.45, rh), loc, C_TEXT, rh * 0.5,
              Qt.AlignRight | Qt.AlignVCenter)
        y += rh
        if brg is None:
            _text(p, QRectF(r.left(), y, r.width(), rh), L("NO TARGET"), C_MUTED, rh * 0.5, spacing=1.0)
        else:
            name = d.get("target_name") or L("TARGET")
            _text(p, QRectF(r.left(), y, r.width() * 0.55, rh), name, C_AMBER, rh * 0.55)
            bt = f"{L('BRG')} {int(round(brg)) % 360:03d}°"
            if d.get("target_distance"):
                bt += f"  ·  {d.get('target_distance')}"
            _text(p, QRectF(r.left() + r.width() * 0.55, y, r.width() * 0.45, rh), bt, C_AMBER, rh * 0.55,
                  Qt.AlignRight | Qt.AlignVCenter, family=MONO_FONT)
        y += rh
        q = d.get("quantum_txt") or ""
        _text(p, QRectF(r.left(), y, r.width(), rh), q, C_MUTED, rh * 0.5)


class PowerOverlay(OverlayWindow):
    kind = "power"

    def paint_content(self, p, r):
        d = self.data
        pp_on = d.get("powerplants")
        head_h = r.height() * 0.2
        st = L("ON") if pp_on is True else (L("OFF") if pp_on is False else DASH)
        col = C_GREEN if pp_on is True else (C_RED if pp_on is False else C_MUTED)
        _text(p, QRectF(r.left(), r.top(), r.width() * 0.6, head_h), L("POWERPLANT"), C_MUTED, head_h * 0.55,
              spacing=1.2)
        _text(p, QRectF(r.left() + r.width() * 0.6, r.top(), r.width() * 0.4, head_h), st, col, head_h * 0.7,
              Qt.AlignRight | Qt.AlignVCenter, spacing=1.2)
        rows = [("WPN", "WEAPONS", d.get("weapons"), "#ff5a5a"), ("ENG", "ENGINES", d.get("engines"), "#ffaa22"),
                ("SHD", "SHIELDS", d.get("shields"), "#3aa0ff")]
        top = r.top() + head_h + 4
        rh = (r.bottom() - top) / 3.0
        preset = d.get("preset") or {}
        for i, (short, name, on, colour) in enumerate(rows):
            y = top + i * rh
            base = QColor(colour)
            c = base if on is True else (C_DIM if on is False else C_MUTED)
            _text(p, QRectF(r.left(), y, r.width() * 0.16, rh), short, c, rh * 0.5, spacing=1.0)
            pips = preset.get(short.lower())
            n = 12
            px0 = r.left() + r.width() * 0.17
            pw = r.width() * 0.62
            gap = 2.0
            bw = (pw - gap * (n - 1)) / n
            bh = rh * 0.5
            for j in range(n):
                cell = QRectF(px0 + j * (bw + gap), y + (rh - bh) / 2, bw, bh)
                if pips is not None:
                    lit = j < pips and on is not False
                else:
                    lit = on is True
                p.setPen(Qt.NoPen)
                cc = QColor(base) if lit else QColor("#0d1f30")
                if lit and pips is None:
                    cc.setAlpha(200)
                p.fillRect(cell, cc)
            txt = (L("OFF") if on is False else (str(pips) if pips is not None else (L("ON") if on is True else DASH)))
            _text(p, QRectF(r.left() + r.width() * 0.81, y, r.width() * 0.19, rh), txt,
                  C_RED if on is False else (base if on is True else C_MUTED), rh * 0.5,
                  Qt.AlignRight | Qt.AlignVCenter, family=MONO_FONT)
        if preset.get("label"):
            _text(p, QRectF(r.left(), r.bottom() - 12, r.width(), 12), str(preset["label"]), C_MUTED, 9,
                  Qt.AlignRight | Qt.AlignVCenter)


TARGET_DATA: dict = {}      # filled by tactical_ui (target intel + range delta); read-only here


class TargetIntelOverlay(OverlayWindow):
    kind = "target"

    def paint_content(self, p, r):
        d = self.data or {}
        name = d.get("name") or ""
        info = d.get("intel") or {}
        rh = r.height() / 5.0
        y = r.top()
        title = (info.get("name") or name or L("NO TARGET")).upper()
        _text(p, QRectF(r.left(), y, r.width() * 0.62, rh), title, C_AMBER if name else C_MUTED, rh * 0.62)
        right_top = str(info.get("class") or "")
        if d.get("pilot"):
            right_top = (right_top + "  ·  " if right_top else "") + str(d.get("pilot"))
        _text(p, QRectF(r.left() + r.width() * 0.5, y, r.width() * 0.5, rh), right_top,
              C_TEXT, rh * 0.42, Qt.AlignRight | Qt.AlignVCenter)
        y += rh
        if info:
            line = f"{L('SHIELDS')} {info.get('shields', '')}   SCM {info.get('scm', '')}   NAV {info.get('nav', '')} m/s"
        else:
            line = L("no intel for this ship") if name else ""
        _text(p, QRectF(r.left(), y, r.width(), rh), line, C_TEXT, rh * 0.42, family=MONO_FONT)
        y += rh
        _text(p, QRectF(r.left(), y, r.width(), rh), str(info.get("note") or ""), C_CYAN, rh * 0.4, bold=False)
        y += rh
        dist = d.get("distance_m")
        dtxt = DASH if dist is None else (f"{dist / 1000:.1f} km" if dist >= 1000 else f"{int(round(dist))} m")
        _text(p, QRectF(r.left(), y, r.width() * 0.4, rh), L("DIST"), C_MUTED, rh * 0.4, spacing=1.0)
        _text(p, QRectF(r.left() + r.width() * 0.25, y, r.width() * 0.75, rh), dtxt, C_TEXT, rh * 0.62,
              family=MONO_FONT)
        y += rh
        # Relative velocity: positive = closing (Target OCR closure tracker), live every sample.
        if d.get("closure_mps") is not None or "closure_state" in d:
            st = d.get("closure_state") or DASH
            clo = d.get("closure_mps")
        else:
            st = d.get("state") or DASH
            clo = None if d.get("rate") is None else -float(d.get("rate"))
        col = {"CLOSING": C_AMBER, "OPENING": C_CYAN, "HOLDING": C_GREEN}.get(st, C_MUTED)
        if st == "CLOSING" and (clo or 0) > 150:
            col = C_RED
        if clo is None:
            txt = L(st) if st != DASH else "— m/s"
        else:
            txt = f"{clo:+.0f} m/s" + (f" {L(st)}" if st != DASH else "")
        if d.get("pilot"):
            pass
        box = QRectF(r.left(), y + 2, r.width(), rh - 4)
        bg = QColor(col)
        bg.setAlpha(45)
        p.fillRect(box, bg)
        _text(p, box, txt, col, rh * 0.6, Qt.AlignCenter, family=MONO_FONT, spacing=1.5)


def _fpsmap_class():
    import fps_panels
    return fps_panels.FpsMapGameOverlay


CLASSES = {"flight": FlightOverlay, "shields": ShieldsOverlay, "annunciator": AnnunciatorOverlay,
           "combat": CombatOverlay, "nav": NavOverlay, "power": PowerOverlay, "target": TargetIntelOverlay}


# --------------------------------------------------------------------------- data assembly
def _vg_values(vg) -> dict:
    return (vg or {}).get("values") or {} if isinstance(vg, dict) else {}


def _vg_num(v):
    return _num(v)


def nav_target(vg) -> dict:
    """Target bearing / distance / name / cue from the dash's VerseGuide snapshot (read-only)."""
    out = {"target_bearing": None, "target_distance": "", "target_name": "", "cue": "", "cue_col": "",
           "cue_kind": None, "target_eta": "", "qt_line": ""}
    if not isinstance(vg, dict):
        return out
    v = _vg_values(vg)
    b = _vg_num(vg.get("target_bearing_deg"))
    if b is None:
        b = _vg_num(v.get("guide.bearing_deg"))
        if b is None and v.get("route.active") is True:
            b = _vg_num(v.get("route.heading_deg"))
    out["target_bearing"] = None if b is None else b % 360.0
    out["target_distance"] = str(v.get("guide.distance_text") or v.get("route.distance_text") or "")
    dest = v.get("route.to.name")
    out["target_name"] = str(dest).upper() if dest else ""
    if (vg.get("link") or {}).get("connected"):
        if v.get("guide.arrived") is True or v.get("route.arrived") is True:
            out["cue"], out["cue_col"] = L("ARRIVED"), "#3dff9a"
        elif v.get("guide.state") == "steer" and v.get("guide.instruction"):
            ins = str(v.get("guide.instruction")).strip().upper()
            dist = out["target_distance"]
            out["cue"] = L(ins) + (f"  ·  {dist}" if dist else "")
            col = str(v.get("guide.color") or "")
            out["cue_col"] = col if (len(col) == 7 and col.startswith("#")) else (
                "#3dff9a" if v.get("guide.on_course") is True else "#ffb62e")
        # inline Guide Me cue: TURN LEFT 36° / BEHIND YOU / ON COURSE / ARRIVED
        g = vg.get("guide") if isinstance(vg.get("guide"), dict) else {}
        kind = g.get("cue") or v.get("guide.cue")
        turn = g.get("turn_deg")
        delta = _vg_num(g.get("delta_deg"))
        if delta is None:
            delta = _vg_num(v.get("guide.delta_deg"))
        if not kind and out["cue"]:
            ins0 = "ARRIVED" if (v.get("guide.arrived") is True or v.get("route.arrived") is True) else                 str(v.get("guide.instruction") or "").strip().upper()
            if ins0 == "ON COURSE":
                kind = "on_course"
            elif ins0 in ("TURN LEFT", "TURN RIGHT"):
                kind = "behind" if (delta is not None and abs(delta) >= 150.0) else                     ("left" if ins0 == "TURN LEFT" else "right")
            elif ins0 == "ARRIVED":
                kind = "arrived"
        if turn is None and delta is not None:
            turn = int(round(abs(delta)))
        if kind and (vg.get("link") or {}).get("connected"):
            out["cue_kind"] = kind
            if kind == "behind":
                out["cue"], out["cue_col"] = L("BEHIND YOU"), "#ff6a4d"
            elif kind in ("left", "right"):
                base = L("TURN LEFT" if kind == "left" else "TURN RIGHT")
                out["cue"] = base if turn is None else f"{base} {int(turn)}°"
                out["cue_col"] = "#ffb62e"
            elif kind == "on_course":
                out["cue"], out["cue_col"] = L("ON COURSE"), "#3dff9a"
            elif kind == "arrived":
                out["cue"], out["cue_col"] = L("ARRIVED"), "#3dff9a"
        out["target_eta"] = str(v.get("guide.eta_text") or "")
        nq = vg.get("nearest_qt")
        if isinstance(nq, dict) and nq.get("name"):
            bits = [f"{L('NEAREST QT')}: {nq['name']}"]
            if nq.get("distance_text"):
                bits.append(f"{nq['distance_text']} {L('FROM PIN')}")
            if nq.get("bearing_deg") is not None:
                bits.append(f"{L('HDG')} {int(round(nq['bearing_deg'])) % 360:03d}°")
            out["qt_line"] = "  ·  ".join(bits)
    return out


def build_overlay_data(M, snap: dict | None, combat=None, vg=None, flash_on=True, preset=None) -> dict:
    """Per-kind data dicts from the dash model + the snapshot nativedash already built."""
    snap = snap or {}
    lamps = {}
    for k, _ in dm.ANN:
        c = M.ann(k)
        st = c.split()[0] if c and not c.startswith(" ") else ""
        if ("flash" in c or (k == "misl" and "MAJOR" in c)) and not flash_on:
            st = "dim"
        lamps[k] = st
        if k == "misl":
            sk = str((M.APEX or {}).get("missile_seeker") or "").upper()
            if sk in ("IR", "EM", "CS") and st:
                lamps["misl_text"] = "MISL " + sk
    loc = snap.get("location") or {}
    hier = loc.get("hierarchy") or []
    loc_txt = str(hier[-1]) if hier else (loc.get("jurisdiction") or "")
    nav = {"hdg_num": snap.get("hdg_num"), "hdg_txt": snap.get("hdg_txt", DASH), "location_txt": loc_txt,
           "quantum_txt": (snap.get("quantum") or {}).get("summary", "")}
    nav.update(nav_target(vg))
    power = {"powerplants": M.power("powerplants"), "weapons": M.power("weapons"), "engines": M.power("engines"),
             "shields": M.power("shieldGenerators")}
    if preset:
        power["preset"] = preset
    return {
        "flight": {k: snap.get(k) for k in ("speed_txt", "alt_txt", "ralt_txt", "hdg_txt", "gm_txt", "mode_label")},
        "shields": {k: snap.get(k) for k in ("shield_faces", "shield_level", "hull", "boost_pct", "boost_col",
                                             "h2_frac", "qt_frac")},
        "annunciator": {"lamps": lamps},
        "combat": {"combat": combat},
        "nav": nav,
        "power": power,
        "target": dict(TARGET_DATA or {}),
    }


# --------------------------------------------------------------------------- manager
class OverlayManager(QObject):
    """Owns the six overlay windows, persists overlay_layout.json, handles export / import."""

    layoutChanged = Signal()

    def __init__(self, layout_path: Path | str = LAYOUT_FILE, parent=None, screens=None):
        super().__init__(parent)
        self.layout_path = Path(layout_path)
        self._screens = screens
        self.layout = load_layout(self.layout_path, screens)
        self.windows: dict[str, OverlayWindow] = {}
        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(400)
        self._save_timer.timeout.connect(self.save)
        self.last_status = ""
        self.update_count = 0
        self.popped_out = any(self.is_enabled(k) for k in KINDS)

    # ---- windows
    def window(self, kind: str) -> OverlayWindow:
        w = self.windows.get(kind)
        if w is None:
            if kind == "fpsmap" and "fpsmap" not in CLASSES:
                CLASSES["fpsmap"] = _fpsmap_class()
            w = CLASSES[kind](kind, self)
            g = self.layout["overlays"][kind]
            w.setGeometry(g["x"], g["y"], g["w"], g["h"])
            w.set_opacity_level(self.layout["opacity"])
            w.changed.connect(lambda k=kind: self._geometry_changed(k))
            w.closeRequested.connect(lambda k: self.set_enabled(k, False))
            self.windows[kind] = w
            if self.layout["locked"]:
                w.set_locked(True)
        return w

    def is_enabled(self, kind: str) -> bool:
        return bool(self.layout["overlays"][kind]["enabled"])

    def is_chosen(self, kind: str) -> bool:
        if kind not in KINDS:
            return False
        return bool(self.layout["overlays"][kind].get("chosen", True))

    def chosen_kinds(self) -> list[str]:
        return [k for k in KINDS if self.is_chosen(k)]

    def set_chosen(self, kind: str, on: bool):
        """Remember whether the user wants this overlay. Does not move it."""
        if kind not in KINDS:
            return
        on = bool(on)
        self.layout["overlays"][kind]["chosen"] = on
        if not on:
            if kind in self.windows and self.windows[kind].isVisible():
                self.windows[kind].hide()
            self.layout["overlays"][kind]["enabled"] = False
        elif self.popped_out:
            self.set_enabled(kind, True)
            return
        self._changed()

    def set_all_chosen(self, on: bool):
        for k in KINDS:
            self.layout["overlays"][k]["chosen"] = bool(on)
        if not on:
            self.popped_out = False
            for k in KINDS:
                self.layout["overlays"][k]["enabled"] = False
                if k in self.windows:
                    self.windows[k].hide()
        elif self.popped_out:
            for k in KINDS:
                self.set_enabled(k, True)
            return
        self._changed()

    def pop_out_chosen(self) -> bool:
        """Show only the overlays the user chose. False when none are chosen."""
        chosen = self.chosen_kinds()
        if not chosen:
            return False
        self.popped_out = True
        for k in KINDS:
            self.set_enabled(k, k in chosen)
        return True

    def hide_popouts(self):
        """Hide every pop-out overlay without forgetting which ones are chosen."""
        self.popped_out = False
        for k in KINDS:
            self.layout["overlays"][k]["enabled"] = False
            if k in self.windows:
                self.windows[k].hide()
        self._changed()

    def any_visible(self) -> bool:
        return any(self.is_enabled(k) for k in KINDS)

    def set_enabled(self, kind: str, on: bool):
        if kind not in KINDS:
            return
        if on and not self.is_chosen(kind):
            on = False
        self.layout["overlays"][kind]["enabled"] = bool(on)
        if on:
            self.popped_out = True
        if on:
            w = self.window(kind)
            g = clamp_geometry(kind, self.layout["overlays"][kind], self._screens)
            self.layout["overlays"][kind].update(g)
            w.setGeometry(g["x"], g["y"], g["w"], g["h"])
            w.set_opacity_level(self.layout["opacity"])
            w.show()
            w.raise_()
            w.set_locked(self.layout["locked"])
        elif kind in self.windows:
            self.windows[kind].hide()
        self._changed()

    def toggle(self, kind: str):
        self.set_enabled(kind, not self.is_enabled(kind))

    def restore_enabled(self):
        """Show the overlays that were on last time (called once at dash start)."""
        for k in KINDS:
            if self.is_enabled(k):
                self.set_enabled(k, True)

    def set_locked(self, locked: bool):
        self.layout["locked"] = bool(locked)
        for w in self.windows.values():
            w.set_locked(bool(locked))
        self._changed()

    def set_fps_map_auto_foot(self, on: bool):
        self.layout["fps_map_auto_foot"] = bool(on)
        self._changed()

    def set_opacity(self, opacity):
        self.layout["opacity"] = clamp_opacity(opacity)
        for w in self.windows.values():
            w.set_opacity_level(self.layout["opacity"])
        self._changed()

    def reset_positions(self):
        rects = screen_rects(self._screens)
        for i, k in enumerate(KINDS):
            g = clamp_geometry(k, default_geometry(k, i, rects[0]), rects)
            self.layout["overlays"][k].update(g)
            if k in self.windows:
                self.windows[k].setGeometry(g["x"], g["y"], g["w"], g["h"])
        self._changed()

    def _geometry_changed(self, kind: str):
        w = self.windows.get(kind)
        if w is not None:
            self.layout["overlays"][kind].update(w.geometry_dict())
            self._changed()

    def _changed(self):
        self._save_timer.start()
        self.layoutChanged.emit()

    def save(self) -> bool:
        self._save_timer.stop()
        for k, w in self.windows.items():
            if w.isVisible():
                self.layout["overlays"][k].update(w.geometry_dict())
        return save_layout(self.layout, self.layout_path)

    # ---- export / import
    def export_to(self, path, main_mode: str | None = None) -> tuple[bool, str]:
        ok = write_layout_file(self.layout, path, main_mode)
        self.last_status = L("LAYOUT EXPORTED") if ok else L("EXPORT FAILED")
        return ok, self.last_status

    def import_from(self, path) -> tuple[bool, str]:
        try:
            lay = read_layout_file(path, self._screens)
        except ValueError as ex:
            self.last_status = f"{L('IMPORT FAILED')}: {ex}"
            return False, self.last_status
        except Exception:
            self.last_status = L("IMPORT FAILED")
            return False, self.last_status
        self.apply_layout(lay)
        self.save()
        self.last_status = L("LAYOUT IMPORTED")
        return True, self.last_status

    def apply_layout(self, lay: dict):
        self.layout = sanitize_layout(lay, self._screens)
        self.popped_out = any(self.is_enabled(k) and self.is_chosen(k) for k in KINDS)
        for k in KINDS:
            g = self.layout["overlays"][k]
            if self.is_enabled(k):
                w = self.window(k)
                w.setGeometry(g["x"], g["y"], g["w"], g["h"])
                w.set_opacity_level(self.layout["opacity"])
                w.show()
                w.set_locked(self.layout["locked"])
            else:
                if k in self.windows:
                    self.windows[k].hide()
                elif False:
                    pass
        for w in self.windows.values():
            w.set_opacity_level(self.layout["opacity"])
            w.set_locked(self.layout["locked"])
        self.layoutChanged.emit()

    # ---- live updates
    def update(self, M, snap=None, combat=None, vg=None, flash_on=True, preset=None):
        """Refresh visible overlays only (no work at all when every overlay is off)."""
        vis = [k for k in KINDS if k in self.windows and self.windows[k].isVisible()]
        if not vis:
            return 0
        data = build_overlay_data(M, snap, combat, vg, flash_on, preset)
        updated = 0
        for k in vis:
            # fpsmap is fed by its own path and is not in build_overlay_data().
            if k not in data:
                continue
            try:
                self.windows[k].set_data(data[k])
            except Exception:
                continue
            updated += 1
        self.update_count += 1
        return updated

    def close_all(self):
        try:
            self.save()
        except Exception:
            pass
        for w in list(self.windows.values()):
            try:
                w.hide()
                w.close()
                w.deleteLater()
            except Exception:
                pass
        self.windows.clear()


# --------------------------------------------------------------------------- CONFIG page
class _TBtn(QPushButton):
    """Small chamfered toggle button in the dash style (self-painted, no dependency on nativedash)."""

    def __init__(self, text, parent=None):
        super().__init__(L(text), parent)
        self._src = text
        self.on = False
        self.setFocusPolicy(Qt.NoFocus)
        self.setCursor(Qt.PointingHandCursor)
        self.setMinimumHeight(44)

    def set_src(self, text):
        self._src = text
        self.setText(L(text))

    def retranslate(self):
        self.setText(L(self._src))

    def set_on(self, on: bool):
        self.on = bool(on)
        self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        r = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        path = chamfer_path(r, 6.0)
        if self.on:
            p.fillPath(path, QColor("#0b3a2a"))
            bd, fg = C_GREEN, QColor("#b8ffd9")
        else:
            p.fillPath(path, QColor("#071522"))
            bd, fg = QColor("#1d4d6b"), QColor("#9fd3ea")
        if self.isDown():
            p.fillPath(path, QColor(40, 224, 255, 60))
        p.setPen(QPen(bd, 1.4))
        p.setBrush(Qt.NoBrush)
        p.drawPath(path)
        _text(p, r.adjusted(6, 0, -6, 0), self.text(), fg, min(18, r.height() * 0.42), Qt.AlignCenter, spacing=1.0)
        p.end()


class OverlayConfigPage(QWidget):
    """CONFIG → OVERLAYS page: choose which overlays POP-OUT should open."""

    NONE_HINT = "No overlays are chosen. Turn at least one ON, then tap POP OUT."

    def __init__(self, manager: OverlayManager, dash=None, parent=None):
        super().__init__(parent)
        self.mgr = manager
        self.dash = dash
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setStyleSheet("QScrollArea{background:transparent;border:none;} QScrollArea > QWidget > QWidget{background:transparent;}")
        body = QWidget()
        body.setStyleSheet("background:transparent;")
        scroll.setWidget(body)
        outer.addWidget(scroll)
        v = QVBoxLayout(body)
        v.setContentsMargins(0, 0, 8, 0)
        v.setSpacing(6)
        self.hint = QLabel(L("Choose the overlays you want. POP OUT opens only the ones that are ON."))
        self.hint.setStyleSheet("color:#7fb4d4;font-weight:700;font-size:14px;")
        self.hint.setWordWrap(True)
        v.addWidget(self.hint)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.allOnBtn = _TBtn("ALL ON")
        self.allOffBtn = _TBtn("ALL OFF")
        self.popOutBtn = _TBtn("POP OUT")
        self.allOnBtn.clicked.connect(lambda: self._all(True))
        self.allOffBtn.clicked.connect(lambda: self._all(False))
        self.popOutBtn.clicked.connect(self._pop_out)
        for b in (self.allOnBtn, self.allOffBtn, self.popOutBtn):
            b.setMinimumHeight(44)
            actions.addWidget(b, 1)
        v.addLayout(actions)

        self.kindBtns: dict[str, _TBtn] = {}
        self.kindNames: dict[str, QLabel] = {}
        self.kindDescs: dict[str, QLabel] = {}
        for k in KINDS:
            row = QHBoxLayout()
            row.setSpacing(8)
            text = QVBoxLayout()
            text.setSpacing(1)
            text.setContentsMargins(0, 2, 0, 2)
            name = QLabel(L(TITLES[k]))
            name.setStyleSheet("color:#dff6ff;font-weight:900;font-size:15px;")
            desc = QLabel(L(DESCRIPTIONS[k]))
            desc.setStyleSheet("color:#7fb4d4;font-weight:600;font-size:12px;")
            text.addWidget(name)
            text.addWidget(desc)
            row.addLayout(text, 1)
            b = _TBtn("OFF")
            b.setMinimumHeight(40)
            b.setMinimumWidth(110)
            b.clicked.connect(lambda _=False, kk=k: self._toggle(kk))
            row.addWidget(b, 0)
            holder = QWidget()
            holder.setLayout(row)
            holder.setFixedHeight(54)
            v.addWidget(holder)
            self.kindBtns[k] = b
            self.kindNames[k] = name
            self.kindDescs[k] = desc

        h = QHBoxLayout()
        h.setSpacing(8)
        self.lockBtn = _TBtn("LOCK / CLICK-THROUGH")
        self.lockBtn.clicked.connect(self._lock)
        h.addWidget(self.lockBtn, 2)
        self.lockStat = QLabel("")
        self.lockStat.setStyleSheet("color:#dff6ff;font-weight:800;font-size:14px;")
        h.addWidget(self.lockStat, 3)
        v.addLayout(h, 1)

        h = QHBoxLayout()
        h.setSpacing(8)
        self.autoFootBtn = _TBtn("FPS MINIMAP: AUTO-SHOW ON FOOT")
        self.autoFootBtn.setMinimumHeight(44)
        self.autoFootBtn.clicked.connect(self._auto_foot)
        h.addWidget(self.autoFootBtn, 2)
        self.autoFootStat = QLabel("")
        self.autoFootStat.setStyleSheet("color:#dff6ff;font-weight:800;font-size:14px;")
        h.addWidget(self.autoFootStat, 3)
        v.addLayout(h, 1)

        h = QHBoxLayout()
        h.setSpacing(8)
        self.opLbl = QLabel(L("OPACITY"))
        self.opLbl.setStyleSheet("color:#7fb4d4;font-weight:800;font-size:14px;")
        h.addWidget(self.opLbl, 0)
        self.opSlider = QSlider(Qt.Horizontal)
        self.opSlider.setRange(int(OPACITY_MIN * 100), int(OPACITY_MAX * 100))
        self.opSlider.setSingleStep(2)
        self.opSlider.setPageStep(5)
        self.opSlider.setFocusPolicy(Qt.NoFocus)
        self.opSlider.setMinimumHeight(32)
        self.opSlider.valueChanged.connect(self._opacity)
        h.addWidget(self.opSlider, 6)
        self.opVal = QLabel("")
        self.opVal.setStyleSheet("color:#dff6ff;font-weight:800;font-size:16px;")
        self.opVal.setMinimumWidth(56)
        h.addWidget(self.opVal, 0)
        v.addLayout(h, 1)

        h = QHBoxLayout()
        h.setSpacing(8)
        self.resetBtn = _TBtn("RESET POSITIONS")
        self.resetBtn.clicked.connect(self._reset)
        self.exportBtn = _TBtn("EXPORT LAYOUT…")
        self.exportBtn.clicked.connect(self._export)
        self.importBtn = _TBtn("IMPORT LAYOUT…")
        self.importBtn.clicked.connect(self._import)
        for b in (self.resetBtn, self.exportBtn, self.importBtn):
            b.setMinimumHeight(44)
            h.addWidget(b, 1)
        v.addLayout(h, 1)
        self.status = QLabel("")
        self.status.setStyleSheet("color:#ffcf70;font-weight:700;font-size:14px;")
        self.status.setWordWrap(True)
        v.addWidget(self.status)
        v.addStretch(1)
        manager.layoutChanged.connect(self.refresh)
        self.refresh()

    def _toggle(self, k):
        self.mgr.set_chosen(k, not self.mgr.is_chosen(k))

    def _all(self, on):
        self.mgr.set_all_chosen(on)
        if not on:
            self.status.setText(L("All overlays are OFF. POP OUT will remind you to choose one."))
        else:
            self.status.setText(L("All overlays are ON."))

    def _pop_out(self):
        if self.mgr.any_visible():
            self.mgr.hide_popouts()
            self.status.setText(L("Pop-out overlays hidden."))
            return
        if not self.mgr.pop_out_chosen():
            self.status.setText(L(self.NONE_HINT))
            dash = self.dash
            if dash is not None and hasattr(dash, "toast"):
                dash.toast(L(self.NONE_HINT))
            return
        self.status.setText(L("Popped out the overlays that are ON."))

    def _lock(self):
        self.mgr.set_locked(not self.mgr.layout["locked"])

    def _auto_foot(self):
        self.mgr.set_fps_map_auto_foot(not bool(self.mgr.layout.get("fps_map_auto_foot")))

    def _opacity(self, val):
        self.mgr.set_opacity(val / 100.0)
        self.opVal.setText(f"{int(val)}%")

    def _reset(self):
        self.mgr.reset_positions()
        self.status.setText(L("OVERLAY POSITIONS RESET"))

    def _main_mode(self):
        try:
            return (getattr(self.dash, "prefs", None) or {}).get("mode")
        except Exception:
            return None

    def _export(self):
        path, _ = QFileDialog.getSaveFileName(self, L("EXPORT LAYOUT…"), "apex-dash-layout.json",
                                              "Apex Dash layout (*.json)")
        if path:
            _, msg = self.mgr.export_to(path, self._main_mode())
            self.status.setText(msg)

    def _import(self):
        path, _ = QFileDialog.getOpenFileName(self, L("IMPORT LAYOUT…"), "", "Apex Dash layout (*.json)")
        if path:
            _, msg = self.mgr.import_from(path)
            self.status.setText(msg)
            self.refresh()

    def refresh(self):
        lay = self.mgr.layout
        for k, b in self.kindBtns.items():
            on = self.mgr.is_chosen(k)
            b.set_on(on)
            b.set_src("ON" if on else "OFF")
        self.popOutBtn.set_src("HIDE OVERLAYS" if self.mgr.any_visible() else "POP OUT")
        self.popOutBtn.set_on(self.mgr.any_visible())
        locked = bool(lay["locked"])
        self.lockBtn.set_on(locked)
        af = bool(lay.get("fps_map_auto_foot"))
        self.autoFootBtn.set_on(af)
        self.autoFootStat.setText(L("ON — MINIMAP SHOWS WHILE ON FOOT") if af else L("OFF"))
        self.lockStat.setText(L("LOCKED — CLICKS PASS TO GAME") if locked else L("UNLOCKED — DRAG & RESIZE"))
        pct = int(round(lay["opacity"] * 100))
        if self.opSlider.value() != pct:
            self.opSlider.blockSignals(True)
            self.opSlider.setValue(pct)
            self.opSlider.blockSignals(False)
        self.opVal.setText(f"{pct}%")

    def retranslate(self):
        self.hint.setText(L("Choose the overlays you want. POP OUT opens only the ones that are ON."))
        self.opLbl.setText(L("OPACITY"))
        for k in KINDS:
            self.kindNames[k].setText(L(TITLES[k]))
            self.kindDescs[k].setText(L(DESCRIPTIONS[k]))
        for b in list(self.kindBtns.values()) + [self.lockBtn, self.resetBtn, self.exportBtn, self.importBtn,
                                                self.allOnBtn, self.allOffBtn, self.popOutBtn, self.autoFootBtn]:
            b.retranslate()
        self.refresh()
