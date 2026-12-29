"""Apex Dash Edge visual themes: "classic" (the original look), "neon" and "tactical".

Pick one with "theme" in native_dash.json (the CONFIG drawer theme switch writes it). APEX_DASH_THEME overrides it
for previews. Everything here is QPainter-only and cached; motion runs on one shared low-fps timer
that repaints only the small regions that actually animate, and never while the dash is hidden.
"""
from __future__ import annotations

import math
import os
import time
import weakref

from PySide6.QtCore import Qt, QObject, QTimer, QRectF, QPointF, QRect, QPoint
from PySide6.QtGui import (QColor, QPen, QPainter, QPixmap, QBrush, QLinearGradient, QRadialGradient,
                           QConicalGradient, QPainterPath, QPolygonF)
from PySide6.QtWidgets import QWidget

DEFAULT_THEME = "neon"            # used when native_dash.json has no (or an unknown) "theme"

# ------------------------------------------------------------------ theme registry
# One entry per theme. Adding a theme (e.g. a manufacturer look: Kruger, Origin, Drake, Grey's,
# Esperia/Talon, Gatac) is one new entry here; the CONFIG drawer theme switch lists whatever is
# registered, in this order. Drawing code never checks the theme name, only these fields:
#   label    button text in the CONFIG theme switch
#   styled   False = the original classic look (no frames, texture or motion)
#   texture  backdrop: "none" | "hex" | "grid"
#   frame    panel / card / button frame style: "none" | "glow" | "brackets"
#   motion   "none" | "ease" (gauge easing only) | "full" (sweep, rotating ring, breathing, easing)
#   text_fx  number treatment: "none" | "glow" | "shadow"
#   boot     start-up fade style: "none" | "sweep" | "brackets"
#   font     optional UI font-family override (None = the dash default)
#   colors   palette (see neon for every key)
#   qss      extra stylesheet appended to the dash stylesheet
_NEON_COLORS = {
    "accent": "#28e0ff", "accent2": "#ff3cdc", "edge": "#1fb6e6", "fill0": "#0b1d33",
    "fill1": "#040a15", "fillmid": "#07111f", "grid": (40, 224, 255, 22), "scan": 16, "title": "#5ff0ff",
    "card0": "#0a1828", "card1": "#050c16", "card_edge": (40, 200, 240, 120),
    "ring": (40, 224, 255), "ring_major": (255, 60, 220), "alert": (255, 59, 78),
    "sweep": (40, 224, 255), "sweep_line": (160, 245, 255, 200),
    "steel": (140, 190, 215), "inner": (120, 170, 195),
}
_TACTICAL_COLORS = {
    "accent": "#ffb02e", "accent2": "#3fd0f0", "edge": "#2f5d73", "fill0": "#0b1620",
    "fill1": "#060b12", "fillmid": "#08111a", "grid": (150, 185, 205, 16), "scan": 12, "title": "#ffbe4d",
    "card0": "#0a141d", "card1": "#060b11", "card_edge": "#24475a",
    "ring": (140, 190, 215), "ring_major": (255, 176, 46), "alert": (255, 59, 78),
    "sweep": (255, 176, 46), "sweep_line": (255, 210, 140, 200),
    "steel": (140, 190, 215), "inner": (120, 170, 195),
}
THEMES: dict = {
    "neon": {
        "label": "NEON", "styled": True, "texture": "hex", "frame": "glow", "motion": "full",
        "text_fx": "glow", "boot": "sweep", "font": None, "colors": _NEON_COLORS,
        "qss": ("#ship{color:#6ff3ff}"
                "#h3,#h3f{color:#5ff0ff}"
                "#op{background:#081a2c;border:1px solid #1f9fcf}"
                "#toast{background:#0a1c30;border:1px solid #ff3cdc}"),
    },
    "tactical": {
        "label": "TACTICAL", "styled": True, "texture": "grid", "frame": "brackets", "motion": "ease",
        "text_fx": "shadow", "boot": "brackets", "font": None, "colors": _TACTICAL_COLORS,
        "qss": ("#ship{color:#ffbe4d}"
                "#h3,#h3f{color:#ffbe4d}"
                "#op{background:#0d141a;border:1px solid #6b5426;color:#ffd28a}"
                "#toast{background:#141008;border:1px solid #ffb02e}"),
    },
    "classic": {
        "label": "CLASSIC", "styled": False, "texture": "none", "frame": "none", "motion": "none",
        "text_fx": "none", "boot": "none", "font": None, "colors": _NEON_COLORS, "qss": "",
    },
}
AUTO = "auto"                     # "theme": "auto" = follow the ship maker (AUTO (SHIP MAKER))
AUTO_LABEL = "AUTO (SHIP MAKER)"
DEFAULT_FALLBACK = "neon"         # "auto_fallback" when missing: used until a maker has its own theme

# Ship maker -> theme id. Keys are matched against the start of the ship name the header shows
# ("RSI PERSEUS", "AEGIS AVENGER TITAN", ...), case-insensitive, "_" treated as space.
# A maker whose theme id is not (yet) in THEMES falls back to "auto_fallback".
MAKER_THEMES = {
    "kruger": "kruger",
    "origin": "origin", "origin jumpworks": "origin",
    "drake": "drake", "drake interplanetary": "drake",
    "greycat": "greycat", "grey cat": "greycat", "grey's": "greycat", "greys": "greycat",
    "esperia": "esperia", "talon": "esperia",
    "gatac": "gatac", "gatac manufacture": "gatac",
    "rsi": "rsi", "roberts space industries": "rsi",
    "aegis": "aegis", "anvil": "anvil", "crusader": "crusader", "misc": "misc",
    "argo": "argo", "consolidated outland": "consolidated_outland", "cnou": "consolidated_outland",
    "aopoa": "aopoa", "banu": "banu", "mirai": "mirai", "tumbril": "tumbril", "vanduul": "vanduul",
}

PAL = {k: v["colors"] for k, v in THEMES.items()}      # kept for compatibility
NAME = DEFAULT_THEME
FREEZE_T: float | None = None      # previews / tests: pin the animation clock
FPS = 8                           # shared fx timer (neon motion, gauge easing); tactical only eases
BOOT_S = 0.9


_cache: dict = {}
_REG: list = []                    # (weakref(widget), kind)


def theme_ids() -> list:
    """Registered theme ids in registry order (drives the CONFIG theme switch)."""
    return list(THEMES)


def theme_label(tid: str) -> str:
    return str((THEMES.get(tid) or {}).get("label") or str(tid).upper())


def normalize(name) -> str:
    n = str(name or "").strip().lower()
    return n if n in THEMES else DEFAULT_THEME


def set_theme(name) -> str:
    global NAME
    NAME = normalize(name)
    _cache.clear()
    return NAME


def init_from_prefs(prefs) -> str:
    env = os.environ.get("APEX_DASH_THEME")
    global FPS
    try:
        val = env or (prefs or {}).get("theme") or DEFAULT_THEME
        if not env and str(val).strip().lower() == AUTO:      # AUTO: start on the fallback until the ship is known
            val = normalize_fallback((prefs or {}).get("auto_fallback"))
    except Exception:
        val = DEFAULT_THEME
    try:
        FPS = max(2, min(15, int((prefs or {}).get("fx_fps", 8))))      # optional motion-rate knob
    except Exception:
        FPS = 8
    return set_theme(val)


def choice_ids() -> list:
    """Buttons for the CONFIG theme switch: every registered theme, then AUTO (SHIP MAKER)."""
    return list(THEMES) + [AUTO]


def choice_label(cid: str) -> str:
    return AUTO_LABEL if cid == AUTO else theme_label(cid)


def normalize_choice(name) -> str:
    """A saved "theme" value: a registered theme id, "auto", or the default."""
    n = str(name or "").strip().lower()
    return AUTO if n == AUTO else normalize(n)


def normalize_fallback(name) -> str:
    n = str(name or "").strip().lower()
    return n if n in THEMES else DEFAULT_FALLBACK


def maker_of(ship_name) -> str | None:
    """Maker key for a ship name as shown in the header, or None."""
    s = " ".join(str(ship_name or "").replace("_", " ").lower().split())
    if not s:
        return None
    for key in sorted(MAKER_THEMES, key=len, reverse=True):
        if s == key or s.startswith(key + " ") or s.startswith(key + "-"):
            return MAKER_THEMES[key]
    return None


def theme_for_ship(ship_name, fallback=None) -> str:
    """Theme id for AUTO: the maker's theme if it is registered, else the fallback (default neon)."""
    fb = normalize_fallback(fallback)
    mk = maker_of(ship_name)
    if mk and mk in THEMES:
        return mk
    return fb


def T(key: str, default=None):
    """Field of the active theme's registry entry."""
    return (THEMES.get(NAME) or THEMES[DEFAULT_THEME]).get(key, default)


def on() -> bool:
    return bool(T("styled", False))


def frame_style() -> str:
    return T("frame", "none") if on() else "none"


def full_motion() -> bool:
    return on() and T("motion") == "full"


def is_neon() -> bool:          # compatibility: glow-framed themes
    return frame_style() == "glow"


def is_tactical() -> bool:      # compatibility: bracket-framed themes
    return frame_style() == "brackets"


def now() -> float:
    return FREEZE_T if FREEZE_T is not None else time.monotonic()


def _qc(v) -> QColor:
    if isinstance(v, (tuple, list)):
        return QColor(*v)
    return QColor(v)


def rgba(key: str, alpha: int | None = None) -> QColor:
    """Palette colour given as an (r, g, b) tuple; alpha overrides."""
    v = PAL.get(NAME, PAL[DEFAULT_THEME]).get(key, (40, 224, 255))
    c = _qc(v)
    if alpha is not None:
        c.setAlpha(alpha)
    return c


def col(key: str, alpha: int | None = None) -> QColor:
    c = _qc(PAL.get(NAME, PAL[DEFAULT_THEME]).get(key, "#28e0ff"))
    if alpha is not None:
        c.setAlpha(alpha)
    return c


def breath(period: float = 3.2) -> float:
    """0..1 slow sine for breathing glows."""
    return 0.5 + 0.5 * math.sin(now() * 2.0 * math.pi / period)


def register(widget, kind: str):
    _REG.append((weakref.ref(widget), kind))


# ------------------------------------------------------------------ geometry
def chamfer(rect: QRectF, cut: float) -> QPainterPath:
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


# ------------------------------------------------------------------ backdrop texture
def _tile() -> QPixmap:
    key = ("tile", NAME)
    pm = _cache.get(key)
    if pm is not None:
        return pm
    if T("texture") == "hex":
        s = 15.0                       # flat-top hex side; tile = 2 columns x 2 rows, exactly periodic
        tw, th = 45, 52
        pm = QPixmap(tw, th)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setPen(QPen(rgba("grid", PAL[NAME]["grid"][3] if len(PAL[NAME]["grid"]) > 3 else None), 1.0))
        rh = th / 2.0                  # row pitch (~sqrt3 * s)
        for i in range(-1, 4):
            for j in range(-1, 4):
                cx = i * 22.5
                cy = j * rh + (rh / 2.0 if i % 2 else 0.0)
                pts = [QPointF(cx + s * math.cos(math.radians(a)), cy + rh / 2.0 * math.sin(math.radians(a)) / 0.866)
                       for a in range(0, 360, 60)]
                p.drawPolygon(QPolygonF(pts))
        p.setPen(QPen(QColor(0, 0, 0, PAL[NAME]["scan"]), 1.0))
        for y in range(0, th, 4):
            p.drawLine(0, y, tw, y)
        p.end()
    elif T("texture") == "grid":
        tw = th = 40
        pm = QPixmap(tw, th)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        g = PAL[NAME]["grid"]
        p.setPen(QPen(QColor(*g), 1.0))
        p.drawLine(0, 0, tw, 0)
        p.drawLine(0, 0, 0, th)
        p.setPen(QPen(QColor(g[0], g[1], g[2], g[3] * 3), 1.0))
        p.drawLine(QPointF(20 - 3, 20), QPointF(20 + 3, 20))
        p.drawLine(QPointF(20, 20 - 3), QPointF(20, 20 + 3))
        p.setPen(QPen(QColor(0, 0, 0, PAL[NAME]["scan"]), 1.0))
        for y in range(0, th, 4):
            p.drawLine(0, y, tw, y)
        p.end()
    _cache[key] = pm
    return pm


def _origin(widget) -> QPoint:
    try:
        return -widget.mapTo(widget.window(), QPoint(0, 0))
    except Exception:
        return QPoint(0, 0)


def texture(p: QPainter, area, widget=None, path: QPainterPath | None = None):
    """Overlay the theme's grid/hex + scanline texture (aligned across widgets)."""
    if not on() or T("texture") == "none":
        return
    br = QBrush(_tile())
    p.save()
    p.setBrushOrigin(_origin(widget) if widget is not None else QPoint(0, 0))
    if path is not None:
        p.fillPath(path, br)
    else:
        p.fillRect(area, br)
    p.restore()


def fill_bg(p: QPainter, rect, widget=None, base: QColor | None = None):
    """Drop-in for p.fillRect(self.rect(), base): same fill in classic, + texture otherwise."""
    p.fillRect(rect, base if base is not None else QColor("#040a12"))
    if on():
        texture(p, rect, widget)


# ------------------------------------------------------------------ frames
def _corner_brackets(p, r: QRectF, c: float, tk: float, pen: QPen):
    p.setPen(pen)
    p.drawLine(QPointF(r.left() + c, r.top()), QPointF(r.left() + c + tk, r.top()))
    p.drawLine(QPointF(r.left(), r.top() + c), QPointF(r.left() + c, r.top()))
    p.drawLine(QPointF(r.right() - c - tk, r.top()), QPointF(r.right() - c, r.top()))
    p.drawLine(QPointF(r.right() - c, r.top()), QPointF(r.right(), r.top() + c))
    p.drawLine(QPointF(r.left(), r.bottom() - c), QPointF(r.left() + c, r.bottom()))
    p.drawLine(QPointF(r.left() + c, r.bottom()), QPointF(r.left() + c + tk, r.bottom()))
    p.drawLine(QPointF(r.right() - c - tk, r.bottom()), QPointF(r.right() - c, r.bottom()))
    p.drawLine(QPointF(r.right() - c, r.bottom()), QPointF(r.right(), r.bottom() - c))


def _ticks(p, x0: float, y: float, n: int, step: float, ln: float, pen: QPen, down: bool = True):
    p.setPen(pen)
    for i in range(n):
        x = x0 + i * step
        p.drawLine(QPointF(x, y), QPointF(x, y + (ln if down else -ln)))


def header_sweep_x(width: float) -> float | None:
    """Neon header light sweep: runs 1.4 s every 7 s. None when idle."""
    if not full_motion():
        return None
    ph = now() % 7.0
    if ph > 1.4:
        return None
    return -200.0 + (width + 400.0) * (ph / 1.4)


def paint_panel(p: QPainter, widget, cut: float, header: bool = False):
    p.setRenderHint(QPainter.Antialiasing, True)
    r = QRectF(widget.rect()).adjusted(1.0, 1.0, -1.0, -1.0)
    path = chamfer(r, cut)
    g = QLinearGradient(r.topLeft(), r.bottomLeft())
    g.setColorAt(0.0, col("fill0"))
    g.setColorAt(0.55, col("fillmid"))
    g.setColorAt(1.0, col("fill1"))
    p.fillPath(path, g)
    texture(p, r, widget, path)
    tk = 12.0
    if frame_style() == "glow":
        acc = col("accent")
        a2 = col("accent2")
        if header:
            wedge = QPolygonF([QPointF(r.left() + 2, r.top() + 2), QPointF(r.left() + 300, r.top() + 2),
                               QPointF(r.left() + 270, r.bottom() - 2), QPointF(r.left() + 2, r.bottom() - 2)])
            wg = QLinearGradient(r.left(), 0, r.left() + 300, 0)
            wg.setColorAt(0.0, QColor(a2.red(), a2.green(), a2.blue(), 70))
            wg.setColorAt(0.35, QColor(acc.red(), acc.green(), acc.blue(), 40))
            wg.setColorAt(1.0, QColor(acc.red(), acc.green(), acc.blue(), 0))
            p.setPen(Qt.NoPen)
            p.setBrush(wg)
            p.drawPolygon(wedge)
        hg = QLinearGradient(r.left(), 0, r.right(), 0)
        hg.setColorAt(0.0, QColor(a2.red(), a2.green(), a2.blue(), 150))
        hg.setColorAt(0.25, QColor(acc.red(), acc.green(), acc.blue(), 170))
        hg.setColorAt(0.75, QColor(acc.red(), acc.green(), acc.blue(), 90))
        hg.setColorAt(1.0, QColor(acc.red(), acc.green(), acc.blue(), 0))
        p.fillRect(QRectF(r.left() + cut, r.top() + 1.5, r.width() - 2 * cut, 2.0), hg)
        tg = QLinearGradient(r.topLeft(), QPointF(r.left(), r.top() + min(40.0, r.height() * 0.3)))
        tg.setColorAt(0.0, QColor(acc.red(), acc.green(), acc.blue(), 26))
        tg.setColorAt(1.0, QColor(acc.red(), acc.green(), acc.blue(), 0))
        p.fillPath(path, tg)
        p.save()
        p.setClipPath(path)
        p.setBrush(Qt.NoBrush)
        for wdt, a in ((12.0, 16), (5.0, 36)):
            p.setPen(QPen(QColor(acc.red(), acc.green(), acc.blue(), a), wdt))
            p.drawPath(path)
        p.restore()
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor(acc.red(), acc.green(), acc.blue(), 205), 1.3))
        p.drawPath(path)
        m = col("accent2")
        _corner_brackets(p, r, cut, tk, QPen(QColor(m.red(), m.green(), m.blue(), 90), 5.0))
        _corner_brackets(p, r, cut, tk, QPen(m, 2.0))
        if r.width() > 160:
            _ticks(p, r.right() - cut - tk - 46, r.bottom() - 1, 6, 6.0, 4.0,
                   QPen(QColor(acc.red(), acc.green(), acc.blue(), 120), 1.0), down=False)
        if header:
            sx = header_sweep_x(r.width())
            if sx is not None:
                sg = QLinearGradient(sx - 160, 0, sx + 160, 0)
                sg.setColorAt(0.0, QColor(255, 255, 255, 0))
                sg.setColorAt(0.5, QColor(200, 250, 255, 230))
                sg.setColorAt(1.0, QColor(255, 255, 255, 0))
                p.fillRect(QRectF(r.left() + cut, r.bottom() - 2.5, r.width() - 2 * cut, 2.5), sg)
                sg2 = QLinearGradient(sx - 220, 0, sx + 220, 0)
                sg2.setColorAt(0.0, QColor(acc.red(), acc.green(), acc.blue(), 0))
                sg2.setColorAt(0.5, QColor(acc.red(), acc.green(), acc.blue(), 60))
                sg2.setColorAt(1.0, QColor(acc.red(), acc.green(), acc.blue(), 0))
                p.fillRect(QRectF(r.left() + cut, r.bottom() - 9, r.width() - 2 * cut, 7), sg2)
    else:
        amb = col("accent")
        if header:
            slab = QPolygonF([QPointF(r.left() + 2, r.top() + 2), QPointF(r.left() + 250, r.top() + 2),
                              QPointF(r.left() + 228, r.bottom() - 2), QPointF(r.left() + 2, r.bottom() - 2)])
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(amb.red(), amb.green(), amb.blue(), 26))
            p.drawPolygon(slab)
            p.setPen(QPen(QColor(amb.red(), amb.green(), amb.blue(), 150), 1.2))
            p.drawLine(QPointF(r.left() + 250, r.top() + 2), QPointF(r.left() + 228, r.bottom() - 2))
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(col("edge"), 1.3))
        p.drawPath(path)
        _in = rgba("inner"); p.setPen(QPen(QColor(_in.red(), _in.green(), _in.blue(), 30), 1.0))
        p.drawPath(chamfer(r.adjusted(3, 3, -3, -3), max(4.0, cut - 2.0)))
        # amber chamfer bevels top-left / bottom-right, steel on the other two
        c = max(2.0, min(cut, r.width() * 0.25, r.height() * 0.25))
        p.setPen(QPen(amb, 3.0, Qt.SolidLine, Qt.FlatCap))
        p.drawLine(QPointF(r.left(), r.top() + c), QPointF(r.left() + c, r.top()))
        p.drawLine(QPointF(r.right() - c, r.bottom()), QPointF(r.right(), r.bottom() - c))
        _st = rgba("steel"); p.setPen(QPen(QColor(_st.red(), _st.green(), _st.blue(), 170), 2.0))
        p.drawLine(QPointF(r.right() - c, r.top()), QPointF(r.right(), r.top() + c))
        p.drawLine(QPointF(r.left(), r.bottom() - c), QPointF(r.left() + c, r.bottom()))
        if r.width() > 120:
            _ticks(p, r.left() + c + 6, r.top() + 1, 4, 6.0, 5.0, QPen(QColor(amb.red(), amb.green(), amb.blue(), 170), 1.2))
            _ticks(p, r.right() - c - 24, r.bottom() - 1, 4, 6.0, 5.0, QPen(QColor(amb.red(), amb.green(), amb.blue(), 120), 1.2),
                   down=False)


def card(p: QPainter, r: QRectF, widget=None, cut: float = 7.0,
         fill: QColor | None = None, edge: QColor | None = None):
    """Inner instrument card (classic: flat navy fill + thin edge)."""
    path = chamfer(r, cut)
    if not on():
        p.fillPath(path, fill if fill is not None else QColor("#06111e"))
        p.setPen(QPen(edge if edge is not None else QColor("#153a54"), 1.1))
        p.setBrush(Qt.NoBrush)
        p.drawPath(path)
        return
    g = QLinearGradient(r.topLeft(), r.bottomLeft())
    g.setColorAt(0.0, col("card0"))
    g.setColorAt(1.0, col("card1"))
    p.fillPath(path, g)
    texture(p, r, widget, path)
    p.setBrush(Qt.NoBrush)
    if frame_style() == "glow":
        _a = col("accent")
        p.setPen(QPen(QColor(_a.red(), _a.green(), _a.blue(), 26), 4.0))
        p.save()
        p.setClipPath(path)
        p.drawPath(path)
        p.restore()
        p.setPen(QPen(col("card_edge"), 1.1))
        p.drawPath(path)
        c = max(2.0, min(cut, r.width() * 0.25, r.height() * 0.25))
        _a2 = col("accent2"); p.setPen(QPen(QColor(_a2.red(), _a2.green(), _a2.blue(), 170), 1.6))
        p.drawLine(QPointF(r.left(), r.top() + c), QPointF(r.left() + c, r.top()))
        p.drawLine(QPointF(r.right() - c, r.bottom()), QPointF(r.right(), r.bottom() - c))
    else:
        p.setPen(QPen(col("card_edge"), 1.1))
        p.drawPath(path)
        c = max(2.0, min(cut, r.width() * 0.25, r.height() * 0.25))
        _ca = col("accent"); p.setPen(QPen(QColor(_ca.red(), _ca.green(), _ca.blue(), 200), 2.2, Qt.SolidLine, Qt.FlatCap))
        p.drawLine(QPointF(r.left(), r.top() + c), QPointF(r.left() + c, r.top()))


def btn_fx(p: QPainter, path: QPainterPath, r: QRectF, border: QColor, st: str):
    """Extra button styling drawn after the border (touch target and colors unchanged)."""
    if not on():
        return
    if frame_style() == "glow":
        p.save()
        p.setClipPath(path)
        p.setBrush(Qt.NoBrush)
        a = 70 if st else 34
        p.setPen(QPen(QColor(border.red(), border.green(), border.blue(), a), 6.0))
        p.drawPath(path)
        sg = QLinearGradient(r.topLeft(), r.bottomLeft())
        sg.setColorAt(0.0, QColor(255, 255, 255, 22))
        sg.setColorAt(0.4, QColor(255, 255, 255, 0))
        p.fillRect(r, sg)
        p.restore()
    else:
        c = max(2.0, min(6.0, r.width() * 0.25, r.height() * 0.25))
        p.setPen(QPen(QColor(border.red(), border.green(), border.blue(), 255), 2.6, Qt.SolidLine, Qt.FlatCap))
        p.drawLine(QPointF(r.left(), r.top() + c + 1), QPointF(r.left() + c + 1, r.top()))
        p.drawLine(QPointF(r.right() - c - 1, r.bottom()), QPointF(r.right(), r.bottom() - c - 1))


def glow_text(p: QPainter, rect, flags, text: str, color: QColor | None = None, strength: float = 1.0):
    c = QColor(color) if color is not None else QColor(p.pen().color())
    if T("text_fx") == "glow" and on() and text:
        for rad, a in ((2.6, 22), (1.3, 48)):
            g = QColor(c.red(), c.green(), c.blue(), int(a * strength))
            p.setPen(g)
            for dx, dy in ((rad, 0), (-rad, 0), (0, rad), (0, -rad), (rad * .7, rad * .7), (-rad * .7, -rad * .7),
                           (rad * .7, -rad * .7), (-rad * .7, rad * .7)):
                p.drawText(QRectF(rect).translated(dx, dy), flags, text)
    elif T("text_fx") == "shadow" and on() and text:
        p.setPen(QColor(0, 0, 0, 200))
        p.drawText(QRectF(rect).translated(1.2, 1.2), flags, text)
    p.setPen(c)
    p.drawText(QRectF(rect), flags, text)


# ------------------------------------------------------------------ instruments
def ring_fx(p: QPainter, cx: float, cy: float, R: float, ring_w: float, alert: bool = False):
    """Hull/shield ring dressing: neon = slow rotating tick ring + breathing halo; tactical = static bezel."""
    if not on():
        return
    p.save()
    p.setBrush(Qt.NoBrush)
    r_in = R + ring_w / 2.0 + 2.5
    if frame_style() == "glow":
        b = breath() if full_motion() else 0.5
        base = rgba("alert") if alert else rgba("ring")
        rmaj = rgba("ring_major")
        halo = QRadialGradient(QPointF(cx, cy), R + ring_w)
        halo.setColorAt(0.55, QColor(base.red(), base.green(), base.blue(), 0))
        halo.setColorAt(0.86, QColor(base.red(), base.green(), base.blue(), int(18 + 34 * b)))
        halo.setColorAt(1.0, QColor(base.red(), base.green(), base.blue(), 0))
        p.setPen(Qt.NoPen)
        p.setBrush(halo)
        p.drawEllipse(QPointF(cx, cy), R + ring_w, R + ring_w)
        p.setBrush(Qt.NoBrush)
        rot = (now() * 9.0) % 360.0 if full_motion() else 0.0
        for i in range(60):
            a = math.radians(rot + i * 6.0)
            major = i % 5 == 0
            ln = 4.5 if major else 2.5
            al = 200 if major else 110
            p.setPen(QPen(QColor(rmaj.red(), rmaj.green(), rmaj.blue(), al) if (major and i % 15 == 0) else QColor(base.red(), base.green(), base.blue(), al), 1.3 if major else 1.0))
            p.drawLine(QPointF(cx + math.cos(a) * r_in, cy - math.sin(a) * r_in),
                       QPointF(cx + math.cos(a) * (r_in + ln), cy - math.sin(a) * (r_in + ln)))
    else:
        _e = col("edge")
        p.setPen(QPen(QColor(_e.red(), _e.green(), _e.blue(), 200), 1.0))
        p.drawEllipse(QPointF(cx, cy), r_in, r_in)
        _rm, _rg = rgba("ring_major"), rgba("ring")
        for i in range(36):
            a = math.radians(i * 10.0)
            major = i % 9 == 0
            ln = 5.0 if major else 2.5
            p.setPen(QPen(QColor(_rm.red(), _rm.green(), _rm.blue(), 220) if major else QColor(_rg.red(), _rg.green(), _rg.blue(), 120), 1.6 if major else 1.0))
            p.drawLine(QPointF(cx + math.cos(a) * r_in, cy - math.sin(a) * r_in),
                       QPointF(cx + math.cos(a) * (r_in + ln), cy - math.sin(a) * (r_in + ln)))
    p.restore()


def halo_alpha(base: int) -> int:
    """Breathing alpha for the hull arc glow (neon only)."""
    if full_motion():
        return int(base * (0.6 + 0.9 * breath()))
    return base


def radar_sweep(p: QPainter, cx: float, cy: float, R: float):
    if not full_motion():
        return
    sw = rgba("sweep")
    ang = (now() * 60.0) % 360.0               # 6 s per revolution
    p.save()
    g = QConicalGradient(QPointF(cx, cy), -ang)
    g.setColorAt(0.0, QColor(sw.red(), sw.green(), sw.blue(), 120))
    g.setColorAt(0.16, QColor(sw.red(), sw.green(), sw.blue(), 0))
    g.setColorAt(1.0, QColor(sw.red(), sw.green(), sw.blue(), 0))
    p.setPen(Qt.NoPen)
    p.setBrush(g)
    p.drawEllipse(QPointF(cx, cy), R, R)
    a = math.radians(-ang)
    p.setPen(QPen(col("sweep_line"), 1.6))
    p.drawLine(QPointF(cx, cy), QPointF(cx + math.cos(a) * R, cy - math.sin(a) * R))
    p.restore()


def posfix_fx(p: QPainter, path: QPainterPath):
    if not on():
        return
    p.save()
    p.setBrush(Qt.NoBrush)
    acc, a2 = col("accent"), col("accent2")
    if frame_style() == "glow":
        b = breath(2.4) if full_motion() else 0.5
        p.setPen(QPen(QColor(acc.red(), acc.green(), acc.blue(), int(30 + 60 * b)), 7.0))
        p.drawPath(path)
        p.setPen(QPen(QColor(a2.red(), a2.green(), a2.blue(), int(60 + 100 * b)), 1.2, Qt.DashLine))
        p.drawPath(path)
    else:
        p.setPen(QPen(QColor(acc.red(), acc.green(), acc.blue(), 200), 2.4, Qt.SolidLine, Qt.FlatCap))
        r = path.boundingRect()
        _ticks(p, r.left() + 14, r.top() + 1, 4, 6.0, 6.0, QPen(QColor(acc.red(), acc.green(), acc.blue(), 200), 1.4))
    p.restore()


def ease(widget, key: str, target: float, tau: float = 0.22) -> float:
    """Animated gauge fill: displayed value glides to target (fills up from 0 on start)."""
    if not on() or T("motion") == "none" or target is None or FREEZE_T is not None:
        return target
    st = widget.__dict__.setdefault("_fx_ease", {})
    t = time.monotonic()
    v, t0 = st.get(key, (0.0, t))
    dt = max(0.0, min(0.5, t - t0))
    v = v + (target - v) * (1.0 - math.exp(-dt / tau)) if dt > 0 else v
    if abs(v - target) < 0.004:
        v = target
    st[key] = (v, t)
    if v != target:
        widget._fx_busy = True
    return v


# ------------------------------------------------------------------ emblem / qss
def emblem_pixmap(h: int) -> QPixmap:
    h = max(16, int(h))
    key = ("emb", NAME, h)
    if key in _cache:
        return _cache[key]
    pm = QPixmap(h, h)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing, True)
    c = h / 2.0
    rr = h / 2.0 - 2.0
    hexp = QPolygonF([QPointF(c + rr * math.cos(math.radians(a)), c + rr * math.sin(math.radians(a)))
                      for a in range(-90, 270, 60)])
    acc = col("accent")
    acc2 = col("accent2")
    g = QRadialGradient(QPointF(c, c), rr)
    g.setColorAt(0.0, QColor(acc.red(), acc.green(), acc.blue(), 60))
    g.setColorAt(1.0, QColor(4, 10, 18, 235))
    p.setBrush(g)
    p.setPen(QPen(QColor(acc.red(), acc.green(), acc.blue(), 80), 3.0))
    p.drawPolygon(hexp)
    p.setPen(QPen(acc, 1.4))
    p.drawPolygon(hexp)
    # stylized "A": delta with a gap at the apex crossbar chevron
    top, base, half = c - rr * 0.62, c + rr * 0.52, rr * 0.56
    a_main = QColor("#ffffff") if is_neon() else acc
    p.setPen(QPen(acc2 if is_neon() else acc, max(1.6, h * 0.085), Qt.SolidLine, Qt.FlatCap, Qt.MiterJoin))
    p.setBrush(Qt.NoBrush)
    leg = QPainterPath()
    leg.moveTo(c - half, base)
    leg.lineTo(c, top)
    leg.lineTo(c + half, base)
    p.drawPath(leg)
    p.setPen(QPen(a_main, max(1.4, h * 0.07), Qt.SolidLine, Qt.FlatCap, Qt.MiterJoin))
    ch = QPainterPath()
    cy = c + rr * 0.18
    ch.moveTo(c - half * 0.55, cy + rr * 0.12)
    ch.lineTo(c, cy - rr * 0.08)
    ch.lineTo(c + half * 0.55, cy + rr * 0.12)
    p.drawPath(ch)
    p.end()
    _cache[key] = pm
    return pm


def qss_extra(P) -> str:
    if not on():
        return ""
    out = str(T("qss", "") or "")
    font = T("font")
    if font:
        out += "QWidget{font-family:" + str(font) + "}"
    return out


# ------------------------------------------------------------------ motion
class FxTicker(QObject):
    """One shared timer. Each tick repaints only what animates, and nothing while the dash is hidden."""

    def __init__(self, dash):
        super().__init__(dash)
        self.dash = dash
        self.ticks = 0
        self._hdr_was = False
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.sync()

    def sync(self):
        """Start / stop the shared timer for the active theme (live theme switches)."""
        want = on() and T("motion") != "none"
        if want and not self.timer.isActive():
            self.timer.start(int(1000 / FPS))
        elif not want and self.timer.isActive():
            self.timer.stop()

    def tick(self):
        d = self.dash
        if not d.isVisible() or d.isMinimized():
            return
        self.ticks += 1
        neon = full_motion()
        for ref, kind in list(_REG):
            w = ref()
            if w is None:
                try:
                    _REG.remove((ref, kind))
                except ValueError:
                    pass
                continue
            try:
                if not w.isVisible():
                    continue
            except RuntimeError:                 # C++ side already deleted
                try:
                    _REG.remove((ref, kind))
                except ValueError:
                    pass
                continue
            if getattr(w, "_fx_busy", False):
                w._fx_busy = False
                w.update()
                continue
            if not neon:
                continue
            if kind == "header":
                act = header_sweep_x(w.width()) is not None
                if act or self._hdr_was:
                    w.update(QRect(0, w.height() - 12, w.width(), 12))
                self._hdr_was = act
            elif kind == "ring":
                r = getattr(w, "_fx_rect", None)
                if r is not None and self.ticks % 3 == 0:      # slow rotation/breath: ~2.7 fps is plenty
                    w.update(r.toAlignedRect())
            elif kind == "radar":
                r = getattr(w, "_fx_rect", None)
                if r is not None:
                    w.update(r.toAlignedRect())


class BootFx(QWidget):
    """Staggered panel fade-in on start (< 1 s), then hides itself for good."""

    def __init__(self, dash, panels):
        super().__init__(dash)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WA_NoSystemBackground, True)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setFocusPolicy(Qt.NoFocus)
        rects = []
        for w in panels:
            try:
                if not w.isVisible() or w.width() < 100 or w.height() < 36:
                    continue
                rects.append(QRectF(w.mapTo(dash, QPoint(0, 0)), QRectF(w.rect()).size()))
            except Exception:
                pass
        rects = [r for r in rects if not any(o is not r and o.contains(r) for o in rects)]
        rects.sort(key=lambda r: (r.top() > 60, r.left()))
        n = max(1, len(rects))
        self.items = [(r, 0.04 + 0.45 * i / n) for i, r in enumerate(rects)]
        self.t0 = time.monotonic()
        self.t_override: float | None = None
        self.setGeometry(dash.rect())
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._step)

    def start(self):
        self.t0 = time.monotonic()
        self.raise_()
        self.show()
        self.timer.start(40)

    def _el(self):
        return self.t_override if self.t_override is not None else time.monotonic() - self.t0

    def _step(self):
        if self._el() > BOOT_S:
            self.timer.stop()
            self.hide()
            self.deleteLater()
            return
        self.update()

    def paintEvent(self, _e):
        el = self._el()
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        neon = T("boot") == "sweep"
        acc = col("accent")
        a2 = col("accent2")
        a2 = col("accent2")
        for r, delay in self.items:
            pr = (el - delay) / 0.38
            if pr >= 1.0:
                continue
            pr = max(0.0, pr)
            p.fillRect(r, QColor(2, 5, 10, int(255 * (1.0 - pr) ** 1.4)))
            if pr <= 0.0:
                continue
            if neon:
                y = r.top() + r.height() * pr
                p.fillRect(QRectF(r.left(), y - 1, r.width(), 2), QColor(160, 245, 255, 220))
                p.fillRect(QRectF(r.left(), y - 8, r.width(), 7), QColor(acc.red(), acc.green(), acc.blue(), 50))
            else:
                ins = 10.0 * (1.0 - pr)
                rr = r.adjusted(ins, ins, -ins, -ins)
                _corner_brackets(p, rr, 6.0, 16.0, QPen(QColor(acc.red(), acc.green(), acc.blue(), 230), 2.0))
        p.end()


def boot(dash, panels):
    if not on() or T("boot") == "none":
        return None
    b = BootFx(dash, panels)
    b.start()
    return b
