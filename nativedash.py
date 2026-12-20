"""Apex Dynamics Flight Dash - native Xeneon Edge MFD window (PySide6 + QPainter, no browser engine).

Military holographic Star Citizen ship MFD for 2560x720 touchscreen:
  * Never activated by Windows (Qt.Tool | FramelessWindowHint | WindowDoesNotAcceptFocus, WA_ShowWithoutActivating,
    WS_EX_NOACTIVATE, WM_MOUSEACTIVATE/WM_POINTERACTIVATE -> NOACTIVATE) so Star Citizen keeps focus.
  * Left: tall, narrow chamfered Power Distribution columns (WPN / ENG / SHLD + ALL / RESET).
  * Center: QPainter holographic Ship MFD (top-down wireframe ship, 4-quadrant shield ring, animated power conduits,
    big HUD Speed/Master Mode, segmented Hull/Boost/H2/QT gauges, Quantum Travel ETA, Location/Contract), or
    Holographic Ping Signature scanner in Mining mode.
  * Right: organized Cockpit Button & Indicator-Light Bank (2x5 Annunciator Caution Lamps, 3x3 Ship Utility buttons
    with integrated LED strips, Countermeasures bank; swaps cleanly to Mining controls + Ore Advisor in Mining mode).

Usage:  pythonw nativedash.py [--port 8765] [--x 0 --y 1440 --w 2560 --h 720] [--no-topmost]
        python  nativedash.py --snapshot out.png [--after 4] [--mode MINING]     (offscreen screenshot)
"""
import argparse, asyncio, json, math, os, sys, threading, time
from pathlib import Path

from PySide6.QtCore import Qt, QObject, Signal, QTimer, QRect, QRectF, QPointF, QEvent, QSize
from PySide6.QtGui import (QPixmap, QIcon, QGuiApplication, QPainter, QPainterPath,
                           QColor, QPen, QBrush, QFont, QFontMetrics, QLinearGradient, QRadialGradient, QPolygonF)
from PySide6.QtWidgets import (QApplication, QWidget, QLabel, QPushButton, QSlider, QHBoxLayout, QVBoxLayout,
                               QGridLayout, QFrame, QScrollArea, QScroller, QSizePolicy, QStackedWidget)

import dashmodel as dm
import power_presets as pp

HERE = Path(__file__).resolve().parent
TITLE = "Apex Dynamics Flight Dash"
PREFS = HERE / "native_dash.json"          # MODE toggle memory (the page uses localStorage)
LOG = HERE / "nativedash.log"

WM_MOUSEACTIVATE, MA_NOACTIVATE = 0x0021, 3
WM_POINTERACTIVATE, PA_NOACTIVATE = 0x024B, 3
GWL_EXSTYLE, WS_EX_NOACTIVATE, WS_EX_TOPMOST, WS_EX_TOOLWINDOW = -20, 0x08000000, 0x00000008, 0x00000080

# MFD palette
C_BG = QColor("#04080f")
C_PANEL = QColor("#07111e")
C_PANEL2 = QColor("#0a192b")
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


def activate_reply(msg_id: int):
    """(handled, result) for the window-activation messages: never activate on mouse, touch or pen."""
    if msg_id == WM_MOUSEACTIVATE:
        return True, MA_NOACTIVATE
    if msg_id == WM_POINTERACTIVATE:
        return True, PA_NOACTIVATE
    return False, 0


def log(msg):
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(time.strftime("%H:%M:%S ") + msg + "\n")
    except Exception:
        pass


def load_prefs() -> dict:
    try:
        return json.loads(PREFS.read_text())
    except Exception:
        return {}


def save_prefs(p: dict):
    try:
        PREFS.write_text(json.dumps(p))
    except Exception:
        pass


def chamfer_path(rect: QRectF, cut: float = 8.0) -> QPainterPath:
    """45-degree chamfered octagon path for military MFD panels and buttons."""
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


# --------------------------------------------------------------------------- bridge client (thread + asyncio)
class BridgeClient(QObject):
    message = Signal(object)
    link = Signal(str)

    def __init__(self, url: str):
        super().__init__()
        self.url = url
        self.loop = asyncio.new_event_loop()
        self.q: asyncio.Queue | None = None
        self.up = False
        threading.Thread(target=self._run, name="bridge-ws", daemon=True).start()

    def send(self, obj: dict) -> bool:
        if not self.up or self.q is None:
            return False
        self.loop.call_soon_threadsafe(self.q.put_nowait, obj)
        return True

    def _run(self):
        asyncio.set_event_loop(self.loop)
        self.loop.run_until_complete(self._main())

    async def _main(self):
        import aiohttp
        self.q = asyncio.Queue()
        while True:
            try:
                async with aiohttp.ClientSession() as s:
                    async with s.ws_connect(self.url, heartbeat=20, max_msg_size=0) as ws:
                        self.up = True
                        self.link.emit("connected")
                        await ws.send_str(json.dumps({"type": "client", "native": True}))
                        sender = asyncio.create_task(self._pump(ws))
                        metat = asyncio.create_task(self._meta(s))
                        try:
                            async for msg in ws:
                                if msg.type == aiohttp.WSMsgType.TEXT:
                                    try:
                                        self.message.emit(json.loads(msg.data))
                                    except ValueError:
                                        pass
                                elif msg.type in (aiohttp.WSMsgType.ERROR, aiohttp.WSMsgType.CLOSED):
                                    break
                        finally:
                            sender.cancel()
                            metat.cancel()
            except Exception:
                pass
            if self.up:
                self.up = False
                self.link.emit("reconnecting…")
            while not self.q.empty():
                self.q.get_nowait()
            await asyncio.sleep(2.0)

    async def _meta(self, session):
        """Re-read bridge meta occasionally so late-starting OCR / schema info updates."""
        import aiohttp
        base = self.url.replace("ws://", "http://").replace("wss://", "https://").rsplit("/ws", 1)[0]
        while True:
            try:
                async with session.get(base + "/api/state", timeout=aiohttp.ClientTimeout(total=4)) as r:
                    meta = (await r.json()).get("meta")
                    if isinstance(meta, dict):
                        self.message.emit({"type": "meta", "meta": meta})
            except Exception:
                pass
            await asyncio.sleep(8.0)

    async def _pump(self, ws):
        while True:
            obj = await self.q.get()
            await ws.send_str(json.dumps(obj))


# --------------------------------------------------------------------------- MFD custom widgets
class MfdPanel(QFrame):
    """Deep-navy chamfered MFD panel with glowing cyan border and tactical corner brackets."""

    def __init__(self, title: str = "", cut: float = 11.0, parent=None):
        super().__init__(parent)
        self.title = title
        self.cut = cut
        self.setFocusPolicy(Qt.NoFocus)
        self.setAttribute(Qt.WA_TranslucentBackground, True)

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        r = QRectF(self.rect()).adjusted(1.0, 1.0, -1.0, -1.0)
        path = chamfer_path(r, self.cut)

        # Panel fill with subtle vertical depth gradient
        grad = QLinearGradient(r.topLeft(), r.bottomLeft())
        grad.setColorAt(0.0, QColor("#091727"))
        grad.setColorAt(0.5, QColor("#06101c"))
        grad.setColorAt(1.0, QColor("#050c16"))
        p.fillPath(path, grad)

        # Primary border
        p.setPen(QPen(QColor(28, 128, 168, 180), 1.3))
        p.drawPath(path)

        # Inner subtle frame
        inner = r.adjusted(3.0, 3.0, -3.0, -3.0)
        p.setPen(QPen(QColor(40, 224, 255, 32), 1.0))
        p.drawPath(chamfer_path(inner, max(4.0, self.cut - 2.0)))

        # Bright neon cyan corner ticks
        p.setPen(QPen(C_CYAN, 2.0))
        c = self.cut
        tk = 12.0
        # top-left
        p.drawLine(QPointF(r.left() + c, r.top()), QPointF(r.left() + c + tk, r.top()))
        p.drawLine(QPointF(r.left(), r.top() + c), QPointF(r.left() + c, r.top()))
        # top-right
        p.drawLine(QPointF(r.right() - c - tk, r.top()), QPointF(r.right() - c, r.top()))
        p.drawLine(QPointF(r.right() - c, r.top()), QPointF(r.right(), r.top() + c))
        # bottom-left
        p.drawLine(QPointF(r.left(), r.bottom() - c), QPointF(r.left() + c, r.bottom()))
        p.drawLine(QPointF(r.left() + c, r.bottom()), QPointF(r.left() + c + tk, r.bottom()))
        # bottom-right
        p.drawLine(QPointF(r.right() - c - tk, r.bottom()), QPointF(r.right() - c, r.bottom()))
        p.drawLine(QPointF(r.right() - c, r.bottom()), QPointF(r.right(), r.bottom() - c))
        p.end()


class Btn(QPushButton):
    """45-degree chamfered military MFD touch button with integrated LED indicator strip.
    'st' drives state: '' (wireframe), 'on' (green/cyan active), 'off' (red), 'warn' (amber),
    'mining' (amber/gold), 'cyan' (active cyan), 'hit' (tap flash)."""

    def __init__(self, text, st="", parent=None, led: bool = False, cut: float = 7.0):
        super().__init__(text, parent)
        self.setFocusPolicy(Qt.NoFocus)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.base = st
        self._led = led
        self._led_state = ""   # "", "on", "warn", "off", "cyan"
        self._cut = cut
        self.set_st(st)
        self.pressed.connect(self._hit)

    def set_st(self, st):
        if self.property("st") != st:
            self.setProperty("st", st)
            self.update()

    def set_base(self, st):
        self.base = st
        if self.property("st") != "hit":
            self.set_st(st)

    def set_led(self, state: str):
        if self._led_state != state:
            self._led_state = state
            self.update()

    def _hit(self):
        self.set_st("hit")
        QTimer.singleShot(140, lambda: self.set_st(self.base))

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        r = QRectF(self.rect()).adjusted(1.0, 1.0, -1.0, -1.0)
        if r.width() < 4 or r.height() < 4:
            p.end()
            return
        st = str(self.property("st") or "")
        path = chamfer_path(r, self._cut)

        # Colors per state (inverted bright fill for hit/on/cyan; tactical dark navy wireframe for idle)
        if st == "hit":
            bg = QColor("#28e0ff")
            border = QColor("#a8f4ff")
            fg = QColor("#04080f")
        elif st == "on":
            bg = QColor("#0b3a28")
            border = C_GREEN
            fg = QColor("#98ffca")
        elif st == "cyan":
            bg = QColor("#0a3448")
            border = C_CYAN
            fg = QColor("#b8f6ff")
        elif st == "off":
            bg = QColor("#300d15")
            border = C_RED
            fg = QColor("#ff9aa4")
        elif st in ("warn", "mining"):
            bg = QColor("#3a2606")
            border = C_AMBER
            fg = QColor("#ffe19a")
        elif st == "misl_minor":          # missile lock: vivid red
            bg = QColor("#c8102e")
            border = QColor("#ff5a6e")
            fg = QColor("#ffffff")
        elif st == "misl_major":          # incoming missile: bright emergency red
            bg = QColor("#ff1f3d")
            border = QColor("#ffffff")
            fg = QColor("#ffffff")
        elif st == "misl_dim":            # flash-off phase of a missile alert
            bg = QColor("#3a0710")
            border = QColor("#a3132a")
            fg = QColor("#ff8a97")
        else:
            bg = QColor("#0a1929")
            border = QColor("#1d5f80")
            fg = QColor("#c6e8ff")

        p.fillPath(path, bg)
        # Subtle top sheen for active states
        if st in ("on", "cyan", "warn", "mining"):
            sheen = QLinearGradient(r.topLeft(), r.bottomLeft())
            sheen.setColorAt(0.0, QColor(border.red(), border.green(), border.blue(), 48))
            sheen.setColorAt(0.45, QColor(border.red(), border.green(), border.blue(), 0))
            p.fillPath(path, sheen)

        p.setPen(QPen(border, 1.6 if st else 1.2))
        p.drawPath(path)

        # Integrated top LED status bar
        if self._led:
            led_w = min(r.width() * 0.44, 42.0)
            led_r = QRectF(r.center().x() - led_w / 2.0, r.top() + 4.0, led_w, 3.2)
            ls = self._led_state or st
            if ls == "on":
                lcol = C_GREEN
            elif ls == "cyan":
                lcol = C_CYAN
            elif ls in ("warn", "mining"):
                lcol = C_AMBER
            elif ls == "off":
                lcol = C_RED
            else:
                lcol = QColor("#16334a")
            p.setPen(Qt.NoPen)
            p.setBrush(lcol)
            p.drawRect(led_r)

        # Text
        f = QFont(self.font())
        f.setBold(True)
        p.setFont(f)
        p.setPen(fg)
        tr = r.adjusted(4.0, 6.0 if self._led else 2.0, -4.0, -2.0)
        p.drawText(tr, Qt.AlignCenter | Qt.TextWordWrap, self.text())
        p.end()


class AnnLamp(QWidget):
    """Fighter-style illuminated chamfered cockpit caution/status lamp."""

    def __init__(self, label: str, parent=None, compact: bool = False):
        super().__init__(parent)
        self.label = label
        self.text = label
        self.compact = compact
        self._state = ""  # "", "nom", "minor", "major", "dim"
        self.setFocusPolicy(Qt.NoFocus)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setMinimumHeight(34)

    def set_state(self, st: str):
        if self._state != st:
            self._state = st
            self.update()

    def set_text(self, txt: str):
        if self.text != txt:
            self.text = txt
            self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        r = QRectF(self.rect()).adjusted(1.0, 1.0, -1.0, -1.0)
        path = chamfer_path(r, 6.0)
        st = self._state
        if st == "major":
            bg, bd, fg, led = QColor("#4d0b14"), C_RED, QColor("#ffb8bf"), C_RED
        elif st == "minor":
            bg, bd, fg, led = QColor("#422b04"), C_AMBER, QColor("#ffe29a"), C_AMBER
        elif st == "nom":
            bg, bd, fg, led = QColor("#08291d"), QColor("#25b874"), QColor("#7dffbe"), C_GREEN
        else:
            bg, bd, fg, led = QColor("#07121e"), QColor("#153047"), QColor("#3c5d78"), QColor("#13283a")

        p.fillPath(path, bg)
        p.setPen(QPen(bd, 1.5 if st in ("major", "minor", "nom") else 1.0))
        p.drawPath(path)

        p.setPen(Qt.NoPen)
        p.setBrush(led)
        if self.compact:
            # Slim strip: short LED dash on the left, label beside it
            lh = max(3.0, r.height() * 0.36)
            p.drawRect(QRectF(r.left() + 7.0, r.center().y() - lh / 2.0, 3.0, lh))
            f = QFont(UI_FONT, max(8, int(r.height() * 0.44)), QFont.Bold)
            f.setLetterSpacing(QFont.AbsoluteSpacing, 1.2)
            p.setFont(f)
            p.setPen(fg)
            p.drawText(r.adjusted(10, 0, -2, 0), Qt.AlignCenter, self.text)
            p.end()
            return
        # Illuminated indicator bar at top
        lw = r.width() * 0.56
        p.drawRect(QRectF(r.center().x() - lw / 2.0, r.top() + 3.5, lw, 3.0))

        f = QFont(UI_FONT, max(8, int(r.height() * 0.34)), QFont.Bold)
        f.setLetterSpacing(QFont.AbsoluteSpacing, 1.4)
        p.setFont(f)
        p.setPen(fg)
        p.drawText(r.adjusted(2, 5, -2, -1), Qt.AlignCenter, self.text)
        p.end()


class ShipMfdWidget(QWidget):
    """Fighter-jet Primary Flight Display (PFD) / Artificial Horizon + Cockpit Instrument Bars (QPainter).
    100% driven by real Star Citizen 5.0 telemetry (never fakes pitch/roll bank angles):
      - Top: Live scrolling Heading Compass Tape (heading 0-359 deg)
      - Center: Artificial Horizon / VSI-driven Climb-Descent Pitch Ladder + Atmo tint + Boresight + G-Meter
      - Left: Vertical Speed Tape + Master Mode badge + Boost/Wall markers
      - Right: Vertical Altitude Tape + live VSI climb/descent bar & arrow
      - Bottom: 3 cockpit sub-cards (4-Quadrant Shields & Hull, Boost/H2/QT/Wall Bars, Quantum Travel & Nav)."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFocusPolicy(Qt.NoFocus)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.phase = 0.0
        self.snap: dict = {}

    def set_snapshot(self, snap: dict):
        self.snap = snap
        self.update()

    def tick_anim(self):
        self.phase = (self.phase + 0.08) % 1.0
        if self.isVisible():
            self.update()

    @staticmethod
    def _level_color(val: float | None, hi: float = 0.65, mid: float = 0.30, hi_col: QColor = C_CYAN) -> QColor:
        if val is None:
            return QColor("#18364d")
        if val >= hi:
            return hi_col
        if val >= mid:
            return C_AMBER
        return C_RED

    def _draw_seg_bar(self, p: QPainter, rect: QRectF, label: str, frac: float | None,
                      val_txt: str, col: QColor, segments: int = 14, warn_frac: float | None = None,
                      compact: bool = False):
        hdr_h = 13.0 if compact else 15.0
        f_lbl = QFont(UI_FONT, 8 if compact else 9, QFont.Bold)
        f_lbl.setLetterSpacing(QFont.AbsoluteSpacing, 1.0)
        p.setFont(f_lbl)
        p.setPen(C_MUTED)
        p.drawText(QRectF(rect.left(), rect.top(), rect.width() * 0.58, hdr_h),
                   Qt.AlignLeft | Qt.AlignVCenter, label)
        f_val = QFont(MONO_FONT, 9 if compact else 10, QFont.Bold)
        p.setFont(f_val)
        p.setPen(col if frac is not None else C_MUTED)
        p.drawText(QRectF(rect.left() + rect.width() * 0.42, rect.top(), rect.width() * 0.58, hdr_h),
                   Qt.AlignRight | Qt.AlignVCenter, val_txt)

        bar = QRectF(rect.left(), rect.top() + hdr_h + 2.0, rect.width(), max(8.0, rect.height() - hdr_h - 2.0))
        p.setPen(QPen(QColor("#153852"), 1.0))
        p.setBrush(QColor("#040b14"))
        p.drawRect(bar)

        gap = 2.0
        seg_w = (bar.width() - gap * (segments + 1)) / segments
        lit = 0 if frac is None else int(round(max(0.0, min(1.0, frac)) * segments))
        p.setPen(Qt.NoPen)
        for i in range(segments):
            sx = bar.left() + gap + i * (seg_w + gap)
            sr = QRectF(sx, bar.top() + 2.0, max(2.0, seg_w), bar.height() - 4.0)
            p.setBrush(col if i < lit else QColor("#0d2236"))
            p.drawRect(sr)

        if warn_frac is not None:
            mx = bar.left() + bar.width() * max(0.0, min(1.0, warn_frac))
            p.setPen(QPen(C_AMBER, 2.0))
            p.drawLine(QPointF(mx, bar.top() - 1), QPointF(mx, bar.bottom() + 1))

    # ---- PFD: Top Scrolling Heading Compass Tape
    def _draw_heading_tape(self, p: QPainter, rect: QRectF, hdg: float | None):
        p.save()
        p.setClipRect(rect)
        p.fillRect(rect, QColor("#050d18"))
        p.setPen(QPen(QColor("#153c59"), 1.1))
        p.drawLine(QPointF(rect.left(), rect.bottom() - 0.5), QPointF(rect.right(), rect.bottom() - 0.5))

        cx = rect.center().x()
        cur = 0.0 if hdg is None else (hdg % 360.0)
        px_per_deg = rect.width() / 110.0
        cardinals = {0: "N", 45: "NE", 90: "E", 135: "SE", 180: "S", 225: "SW", 270: "W", 315: "NW"}

        base_deg = int(math.floor(cur / 5.0) * 5)
        f_card = QFont(UI_FONT, 10, QFont.Bold)
        f_deg = QFont(MONO_FONT, 8, QFont.Bold)

        for d_off in range(-65, 70, 5):
            deg_val = (base_deg + d_off) % 360
            delta = ((deg_val - cur + 540.0) % 360.0) - 180.0
            x = cx + delta * px_per_deg
            if x < rect.left() + 6 or x > rect.right() - 6:
                continue
            is_card = deg_val in cardinals
            is_major = (deg_val % 15 == 0)
            tick_h = 11.0 if is_card else (8.0 if is_major else 4.5)
            col = C_CYAN if is_card else (QColor("#7fb4d4") if is_major else QColor("#2a5573"))
            p.setPen(QPen(col, 1.4 if is_card else 1.0))
            p.drawLine(QPointF(x, rect.bottom() - 1.0), QPointF(x, rect.bottom() - 1.0 - tick_h))
            if is_card:
                p.setFont(f_card)
                p.setPen(C_CYAN)
                p.drawText(QRectF(x - 18, rect.top() + 3, 36, 18), Qt.AlignCenter, cardinals[deg_val])
            elif is_major:
                p.setFont(f_deg)
                p.setPen(QColor("#8cb3cc"))
                p.drawText(QRectF(x - 18, rect.top() + 4, 36, 16), Qt.AlignCenter, f"{deg_val:03d}")

        bw, bh = 68.0, 24.0
        box = QRectF(cx - bw / 2.0, rect.top() + 3.0, bw, bh)
        p.fillPath(chamfer_path(box, 5.0), QColor("#040b14"))
        p.setPen(QPen(C_CYAN, 1.8))
        p.drawPath(chamfer_path(box, 5.0))
        p.setFont(QFont(MONO_FONT, 12, QFont.Bold))
        p.setPen(C_CYAN if hdg is not None else C_MUTED)
        htxt = f"{int(round(cur)) % 360:03d}°" if hdg is not None else "---°"
        p.drawText(box, Qt.AlignCenter, htxt)

        tri = QPolygonF([
            QPointF(cx, rect.bottom() - 1.0),
            QPointF(cx - 5.5, rect.bottom() - 8.0),
            QPointF(cx + 5.5, rect.bottom() - 8.0),
        ])
        p.setBrush(C_CYAN)
        p.setPen(Qt.NoPen)
        p.drawPolygon(tri)
        p.restore()

    # ---- PFD: Left Vertical Speed Tape
    def _draw_speed_tape(self, p: QPainter, rect: QRectF, s: dict):
        p.save()
        p.setClipRect(rect)
        p.fillRect(rect, QColor("#050d18"))
        p.setPen(QPen(QColor("#153c59"), 1.1))
        p.drawRect(rect.adjusted(0.5, 0.5, -0.5, -0.5))

        mm = s.get("master_mode") or "—"
        mm_col = C_AMBER if "NAV" in mm else (C_CYAN if "SCM" in mm else C_GREEN)
        mm_r = QRectF(rect.left() + 6, rect.top() + 5, rect.width() - 12, 22)
        p.fillPath(chamfer_path(mm_r, 4.0), QColor(mm_col.red(), mm_col.green(), mm_col.blue(), 34))
        p.setPen(QPen(mm_col, 1.3))
        p.drawPath(chamfer_path(mm_r, 4.0))
        p.setFont(QFont(MONO_FONT, 10, QFont.Bold))
        p.setPen(mm_col)
        p.drawText(mm_r, Qt.AlignCenter, f"MODE · {mm}")

        tape = QRectF(rect.left() + 4, mm_r.bottom() + 6, rect.width() - 8, rect.height() - 62)
        cy = tape.center().y()
        spd = s.get("speed_num")
        cur = 0.0 if spd is None else max(0.0, float(spd))
        px_per_ms = tape.height() / 220.0

        p.save()
        p.setClipRect(tape)
        rx = tape.right() - 4.0
        base = int(math.floor(cur / 10.0) * 10)
        f_tk = QFont(MONO_FONT, 8, QFont.Bold)
        for off in range(-130, 140, 10):
            val = base + off
            if val < 0:
                continue
            y = cy - (val - cur) * px_per_ms
            if y < tape.top() + 2 or y > tape.bottom() - 2:
                continue
            is_maj = (val % 50 == 0)
            tlen = 13.0 if is_maj else 6.5
            p.setPen(QPen(C_CYAN if is_maj else QColor("#2c5a78"), 1.3 if is_maj else 1.0))
            p.drawLine(QPointF(rx, y), QPointF(rx - tlen, y))
            if is_maj:
                p.setFont(f_tk)
                p.setPen(QColor("#92b8d1"))
                p.drawText(QRectF(tape.left() + 4, y - 8, tape.width() - 24, 16),
                           Qt.AlignRight | Qt.AlignVCenter, str(val))

        wall = s.get("wall") or {}
        w_max = wall.get("max_num")
        if w_max and w_max > 0:
            wy = cy - (w_max - cur) * px_per_ms
            if tape.top() <= wy <= tape.bottom():
                p.setPen(QPen(C_AMBER, 2.0, Qt.DashLine))
                p.drawLine(QPointF(tape.left() + 2, wy), QPointF(rx, wy))
                p.setFont(QFont(MONO_FONT, 7, QFont.Bold))
                p.setPen(C_AMBER)
                p.drawText(QRectF(tape.left() + 4, wy - 12, 54, 12), Qt.AlignLeft, "WALL")
        p.restore()

        bh = 36.0
        box = QRectF(rect.left() + 5, cy - bh / 2.0, rect.width() - 18, bh)
        w_col = C_RED if wall.get("warn") else (C_AMBER if s.get("boost_engaged") else C_CYAN)
        poly = QPolygonF([
            QPointF(box.left(), box.top()),
            QPointF(box.right(), box.top()),
            QPointF(box.right() + 9, cy),
            QPointF(box.right(), box.bottom()),
            QPointF(box.left(), box.bottom()),
        ])
        p.setBrush(QColor("#040b14"))
        p.setPen(QPen(w_col, 2.0))
        p.drawPolygon(poly)
        p.setFont(QFont(MONO_FONT, 15, QFont.Bold))
        p.setPen(w_col if spd is not None else C_MUTED)
        stxt = s.get("speed_txt", "—")
        p.drawText(QRectF(box.left() + 4, box.top(), box.width() - 8, box.height()),
                   Qt.AlignCenter, stxt)

        bot = QRectF(rect.left() + 6, rect.bottom() - 26, rect.width() - 12, 22)
        p.setFont(QFont(MONO_FONT, 8, QFont.Bold))
        if s.get("boost_engaged"):
            p.setPen(C_AMBER)
            p.drawText(bot, Qt.AlignCenter, "BOOST ENGAGED")
        else:
            p.setPen(C_MUTED)
            p.drawText(bot, Qt.AlignCenter, "IAS · m/s")
        p.restore()

    # ---- PFD: Right Vertical Altitude & VSI Tape
    def _draw_alt_vsi_tape(self, p: QPainter, rect: QRectF, s: dict):
        p.save()
        p.setClipRect(rect)
        p.fillRect(rect, QColor("#050d18"))
        p.setPen(QPen(QColor("#153c59"), 1.1))
        p.drawRect(rect.adjusted(0.5, 0.5, -0.5, -0.5))

        vsi_w = 38.0
        alt_r = QRectF(rect.left(), rect.top(), rect.width() - vsi_w, rect.height())
        vsi_r = QRectF(alt_r.right(), rect.top(), vsi_w, rect.height())

        p.setFont(QFont(UI_FONT, 8, QFont.Bold))
        p.setPen(C_MUTED)
        p.drawText(QRectF(alt_r.left() + 6, alt_r.top() + 5, alt_r.width() - 10, 16),
                   Qt.AlignLeft | Qt.AlignVCenter, "ALT · m")
        p.drawText(QRectF(vsi_r.left(), vsi_r.top() + 5, vsi_r.width(), 16),
                   Qt.AlignCenter, "VSI")

        tape = QRectF(alt_r.left() + 4, alt_r.top() + 24, alt_r.width() - 8, alt_r.height() - 52)
        cy = tape.center().y()
        alt = s.get("alt_num")
        cur = 0.0 if alt is None else float(alt)
        span = 1200.0 if abs(cur) < 5000 else 10000.0
        step = 100 if span <= 1200 else 1000
        maj_step = 500 if span <= 1200 else 5000
        px_per_m = tape.height() / span

        p.save()
        p.setClipRect(tape)
        lx = tape.left() + 4.0
        base = int(math.floor(cur / step) * step)
        f_tk = QFont(MONO_FONT, 8, QFont.Bold)
        for idx in range(-8, 9):
            val = base + idx * step
            y = cy - (val - cur) * px_per_m
            if y < tape.top() + 2 or y > tape.bottom() - 2:
                continue
            is_maj = (val % maj_step == 0)
            tlen = 12.0 if is_maj else 6.0
            p.setPen(QPen(C_CYAN if is_maj else QColor("#2c5a78"), 1.3 if is_maj else 1.0))
            p.drawLine(QPointF(lx, y), QPointF(lx + tlen, y))
            if is_maj:
                p.setFont(f_tk)
                p.setPen(QColor("#92b8d1"))
                lbl = f"{val // 1000}k" if abs(val) >= 10000 else str(val)
                p.drawText(QRectF(lx + 15, y - 8, tape.width() - 20, 16),
                           Qt.AlignLeft | Qt.AlignVCenter, lbl)
        p.restore()

        bh = 36.0
        box = QRectF(alt_r.left() + 14, cy - bh / 2.0, alt_r.width() - 18, bh)
        poly = QPolygonF([
            QPointF(box.left() - 9, cy),
            QPointF(box.left(), box.top()),
            QPointF(box.right(), box.top()),
            QPointF(box.right(), box.bottom()),
            QPointF(box.left(), box.bottom()),
        ])
        p.setBrush(QColor("#040b14"))
        p.setPen(QPen(C_CYAN, 2.0))
        p.drawPolygon(poly)
        p.setFont(QFont(MONO_FONT, 13, QFont.Bold))
        p.setPen(C_CYAN if alt is not None else C_MUTED)
        p.drawText(box, Qt.AlignCenter, s.get("alt_txt", "—"))

        ralt = s.get("ralt_num")
        ralt_col = C_RED if (ralt is not None and ralt < 50) else (C_AMBER if (ralt is not None and ralt < 150) else C_CYAN)
        p.setFont(QFont(MONO_FONT, 8, QFont.Bold))
        p.setPen(ralt_col if ralt is not None else C_MUTED)
        rtxt = f"RAD {s.get('ralt_txt', '—')}m" if ralt is not None else "RAD —"
        p.drawText(QRectF(alt_r.left() + 4, alt_r.bottom() - 24, alt_r.width() - 8, 20),
                   Qt.AlignCenter, rtxt)

        p.setPen(QPen(QColor("#113149"), 1.0))
        p.drawLine(QPointF(vsi_r.left(), vsi_r.top() + 20), QPointF(vsi_r.left(), vsi_r.bottom() - 6))
        vtrack = QRectF(vsi_r.center().x() - 4, tape.top() + 10, 8, tape.height() - 20)
        vcy = vtrack.center().y()
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#0a2033"))
        p.drawRect(vtrack)
        p.setPen(QPen(C_CYAN, 1.4))
        p.drawLine(QPointF(vtrack.left() - 4, vcy), QPointF(vtrack.right() + 4, vcy))

        vsi = s.get("vsi_num")
        if vsi is not None:
            norm = max(-1.0, min(1.0, math.atan(vsi / 20.0) / (math.pi / 2.0)))
            bar_h = abs(norm) * (vtrack.height() / 2.0)
            vcol = C_GREEN if vsi > 0.4 else (C_AMBER if vsi < -0.4 else C_CYAN)
            p.setPen(Qt.NoPen)
            p.setBrush(vcol)
            if norm >= 0:
                p.drawRect(QRectF(vtrack.left(), vcy - bar_h, vtrack.width(), bar_h))
            else:
                p.drawRect(QRectF(vtrack.left(), vcy, vtrack.width(), bar_h))
            arrow = "▲" if vsi > 0.4 else ("▼" if vsi < -0.4 else "·")
            p.setFont(QFont(MONO_FONT, 8, QFont.Bold))
            p.setPen(vcol)
            p.drawText(QRectF(vsi_r.left(), vsi_r.bottom() - 24, vsi_r.width(), 20),
                       Qt.AlignCenter, f"{arrow}{abs(vsi):.0f}")
        else:
            p.setFont(QFont(MONO_FONT, 8, QFont.Bold))
            p.setPen(C_MUTED)
            p.drawText(QRectF(vsi_r.left(), vsi_r.bottom() - 24, vsi_r.width(), 20),
                       Qt.AlignCenter, "—")
        p.restore()

    # ---- PFD: Center Artificial Horizon / Climb-Descent Pitch Ladder
    def _draw_artificial_horizon(self, p: QPainter, rect: QRectF, s: dict):
        p.save()
        clip_path = chamfer_path(rect, 8.0)
        p.setClipPath(clip_path)

        vsi = s.get("vsi_num")
        den = s.get("den_num")
        gm = s.get("gm_num")
        atmo = 0.0 if den is None else max(0.0, min(1.0, float(den)))

        cx, cy = rect.center().x(), rect.center().y()
        vsi_val = 0.0 if vsi is None else float(vsi)
        px_per_vsi = rect.height() / 72.0
        horiz_y = cy + max(-rect.height() * 0.42, min(rect.height() * 0.42, vsi_val * px_per_vsi))

        sky_top = QColor(6, int(18 + 30 * atmo), int(34 + 54 * atmo))
        sky_bot = QColor(9, int(26 + 38 * atmo), int(48 + 64 * atmo))
        gnd_top = QColor(int(12 + 34 * atmo), int(18 + 20 * atmo), int(26 + 6 * atmo))
        gnd_bot = QColor(int(6 + 14 * atmo), int(10 + 8 * atmo), int(16 + 2 * atmo))

        sky_r = QRectF(rect.left(), rect.top(), rect.width(), max(0.0, horiz_y - rect.top()))
        if sky_r.height() > 0:
            sg = QLinearGradient(sky_r.topLeft(), sky_r.bottomLeft())
            sg.setColorAt(0.0, sky_top)
            sg.setColorAt(1.0, sky_bot)
            p.fillRect(sky_r, sg)

        gnd_r = QRectF(rect.left(), horiz_y, rect.width(), max(0.0, rect.bottom() - horiz_y))
        if gnd_r.height() > 0:
            gg = QLinearGradient(gnd_r.topLeft(), gnd_r.bottomLeft())
            gg.setColorAt(0.0, gnd_top)
            gg.setColorAt(1.0, gnd_bot)
            p.fillRect(gnd_r, gg)

        p.setPen(QPen(QColor(40, 224, 255, 16), 1.0))
        for dx in (-180, -90, 90, 180):
            p.drawLine(QPointF(cx + dx, rect.top()), QPointF(cx + dx, rect.bottom()))

        f_lad = QFont(MONO_FONT, 8, QFont.Bold)
        p.setFont(f_lad)
        for rung in (-40, -30, -20, -10, -5, 5, 10, 20, 30, 40):
            ry = horiz_y - rung * px_per_vsi
            if ry < rect.top() + 14 or ry > rect.bottom() - 28:
                continue
            is_maj = (abs(rung) % 10 == 0)
            half_w = (76.0 if is_maj else 38.0)
            gap = 28.0
            if rung > 0:
                col = QColor(40, 224, 255, 205 if is_maj else 120)
                pen = QPen(col, 1.5 if is_maj else 1.0, Qt.SolidLine)
                tick_dir = 6.0
            else:
                col = QColor(255, 170, 34, 195 if is_maj else 115)
                pen = QPen(col, 1.5 if is_maj else 1.0, Qt.DashLine)
                tick_dir = -6.0
            p.setPen(pen)
            p.drawLine(QPointF(cx - half_w, ry), QPointF(cx - gap, ry))
            p.drawLine(QPointF(cx + gap, ry), QPointF(cx + half_w, ry))
            if is_maj:
                p.setPen(QPen(col, 1.5, Qt.SolidLine))
                p.drawLine(QPointF(cx - half_w, ry), QPointF(cx - half_w, ry + tick_dir))
                p.drawLine(QPointF(cx + half_w, ry), QPointF(cx + half_w, ry + tick_dir))
                lbl = f"{rung:+d}"
                p.drawText(QRectF(cx - half_w - 34, ry - 8, 30, 16), Qt.AlignRight | Qt.AlignVCenter, lbl)
                p.drawText(QRectF(cx + half_w + 4, ry - 8, 30, 16), Qt.AlignLeft | Qt.AlignVCenter, lbl)

        p.setPen(QPen(QColor(40, 224, 255, 70), 5.0))
        p.drawLine(QPointF(rect.left() + 14, horiz_y), QPointF(cx - 34, horiz_y))
        p.drawLine(QPointF(cx + 34, horiz_y), QPointF(rect.right() - 14, horiz_y))
        p.setPen(QPen(C_CYAN, 2.0))
        p.drawLine(QPointF(rect.left() + 14, horiz_y), QPointF(cx - 34, horiz_y))
        p.drawLine(QPointF(cx + 34, horiz_y), QPointF(rect.right() - 14, horiz_y))

        p.setPen(QPen(QColor("#04080f"), 5.0, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        bore_l = QPolygonF([QPointF(cx - 46, cy), QPointF(cx - 16, cy), QPointF(cx - 16, cy + 8)])
        bore_r = QPolygonF([QPointF(cx + 46, cy), QPointF(cx + 16, cy), QPointF(cx + 16, cy + 8)])
        p.drawPolyline(bore_l)
        p.drawPolyline(bore_r)
        p.setPen(QPen(QColor("#dff6ff"), 2.4, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.drawPolyline(bore_l)
        p.drawPolyline(bore_r)
        p.setBrush(C_CYAN)
        p.setPen(QPen(QColor("#dff6ff"), 1.2))
        p.drawEllipse(QPointF(cx, cy), 3.2, 3.2)

        g_col = C_RED if (gm is not None and abs(gm) >= 6.0) else (C_AMBER if (gm is not None and abs(gm) >= 3.5) else C_CYAN)
        gr = QRectF(rect.left() + 12, rect.top() + 10, 62, 62)
        p.setPen(QPen(QColor("#133249"), 4.5, Qt.SolidLine, Qt.FlatCap))
        p.drawArc(gr, 210 * 16, -240 * 16)
        if gm is not None:
            gfrac = max(0.0, min(1.0, abs(gm) / 8.0))
            p.setPen(QPen(g_col, 4.5, Qt.SolidLine, Qt.FlatCap))
            p.drawArc(gr, 210 * 16, -int(round(240 * gfrac * 16)))
        p.setFont(QFont(MONO_FONT, 11, QFont.Bold))
        p.setPen(g_col if gm is not None else C_MUTED)
        p.drawText(QRectF(gr.left(), gr.top() + 14, gr.width(), 20), Qt.AlignCenter, s.get("gm_txt", "—"))
        p.setFont(QFont(UI_FONT, 7, QFont.Bold))
        p.setPen(C_MUTED)
        p.drawText(QRectF(gr.left(), gr.top() + 34, gr.width(), 14), Qt.AlignCenter, "G-LOAD")

        atmo_txt = f"ATMO {atmo:.2f}" if (den is not None and atmo > 0.005) else ("VACUUM" if den is not None else "ATMO —")
        p.setFont(QFont(MONO_FONT, 9, QFont.Bold))
        p.setPen(C_CYAN if atmo > 0.005 else C_MUTED)
        p.drawText(QRectF(rect.right() - 122, rect.top() + 10, 110, 16), Qt.AlignRight | Qt.AlignVCenter, atmo_txt)
        vsi_col = C_GREEN if (vsi is not None and vsi > 0.4) else (C_AMBER if (vsi is not None and vsi < -0.4) else C_CYAN)
        vsi_sign = "+" if (vsi is not None and vsi > 0.05) else ""
        vsi_lbl = f"VSI {vsi_sign}{s.get('vsi_txt', '—')} m/s" if vsi is not None else "VSI —"
        p.setPen(vsi_col if vsi is not None else C_MUTED)
        p.drawText(QRectF(rect.right() - 150, rect.top() + 28, 138, 16), Qt.AlignRight | Qt.AlignVCenter, vsi_lbl)

        chips = s.get("chips") or []
        if chips:
            strip_y = rect.bottom() - 24.0
            p.fillRect(QRectF(rect.left(), strip_y - 2, rect.width(), 26), QColor(4, 10, 18, 200))
            cw = min(82.0, (rect.width() - 16.0) / max(1, len(chips)) - 4.0)
            total_w = len(chips) * (cw + 4.0) - 4.0
            sx = cx - total_w / 2.0
            f_ch = QFont(MONO_FONT, 8, QFont.Bold)
            p.setFont(f_ch)
            p.setBrush(Qt.NoBrush)
            for label, cls in chips:
                cr = QRectF(sx, strip_y, cw, 19.0)
                if cls is True or cls == "on":
                    bc, tc, bg = C_GREEN, C_GREEN, QColor("#0a2e22")
                elif cls == "warn":
                    bc, tc, bg = C_AMBER, C_AMBER, QColor("#2f2108")
                else:
                    bc, tc, bg = QColor("#17364c"), C_MUTED, QColor("#06101b")
                p.fillPath(chamfer_path(cr, 3.0), bg)
                p.setPen(QPen(bc, 1.0))
                p.setBrush(Qt.NoBrush)
                p.drawPath(chamfer_path(cr, 3.0))
                p.setPen(tc)
                p.drawText(cr, Qt.AlignCenter, label)
                sx += cw + 4.0

        p.restore()
        p.setPen(QPen(QColor("#1a4d6e"), 1.3))
        p.drawPath(clip_path)
        t = 12.0
        p.setPen(QPen(C_CYAN, 2.0))
        p.drawLine(QPointF(rect.left() + 8, rect.top()), QPointF(rect.left() + 8 + t, rect.top()))
        p.drawLine(QPointF(rect.right() - 8 - t, rect.top()), QPointF(rect.right() - 8, rect.top()))
        p.drawLine(QPointF(rect.left() + 8, rect.bottom()), QPointF(rect.left() + 8 + t, rect.bottom()))
        p.drawLine(QPointF(rect.right() - 8 - t, rect.bottom()), QPointF(rect.right() - 8, rect.bottom()))

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        w, h = self.width(), self.height()
        if w < 120 or h < 120:
            p.end()
            return
        s = self.snap

        p.fillRect(self.rect(), QColor("#040a12"))

        pad = 6.0
        pfd_h = max(230.0, h * 0.61)
        bot_y = pad + pfd_h + 7.0
        bot_h = max(130.0, h - bot_y - pad)

        hdg_h = 42.0
        spd_w = max(120.0, min(148.0, w * 0.135))
        alt_w = max(138.0, min(168.0, w * 0.155))

        hdg_rect = QRectF(pad + spd_w + 6.0, pad, w - 2 * pad - spd_w - alt_w - 12.0, hdg_h)
        spd_rect = QRectF(pad, pad, spd_w, pfd_h)
        alt_rect = QRectF(w - pad - alt_w, pad, alt_w, pfd_h)
        ah_rect = QRectF(hdg_rect.left(), hdg_rect.bottom() + 4.0, hdg_rect.width(), pfd_h - hdg_h - 4.0)

        self._draw_heading_tape(p, hdg_rect, s.get("hdg_num"))
        self._draw_speed_tape(p, spd_rect, s)
        self._draw_alt_vsi_tape(p, alt_rect, s)
        self._draw_artificial_horizon(p, ah_rect, s)

        gap = 8.0
        usable_w = w - 2 * pad - 2 * gap
        c1_w = usable_w * 0.35
        c2_w = usable_w * 0.30
        c3_w = usable_w - c1_w - c2_w

        c1 = QRectF(pad, bot_y, c1_w, bot_h)
        c2 = QRectF(c1.right() + gap, bot_y, c2_w, bot_h)
        c3 = QRectF(c2.right() + gap, bot_y, c3_w, bot_h)

        for cr in (c1, c2, c3):
            p.fillPath(chamfer_path(cr, 7.0), QColor("#06111e"))
            p.setPen(QPen(QColor("#153a54"), 1.1))
            p.drawPath(chamfer_path(cr, 7.0))

        f_hdr = QFont(UI_FONT, 9, QFont.Bold)
        f_hdr.setLetterSpacing(QFont.AbsoluteSpacing, 1.5)

        # -- Card 1: 4-Quadrant Shields + Hull
        sh_lvl = s.get("shield_level")
        sh_faces = s.get("shield_faces") or []
        sh_on = s.get("pwr_shields")
        eff_lvl = None if sh_on is False else sh_lvl
        p.setFont(f_hdr)
        p.setPen(C_MUTED)
        p.drawText(QRectF(c1.left() + 10, c1.top() + 6, c1.width() * 0.6, 16), Qt.AlignLeft | Qt.AlignVCenter, "SHIELD FACES")
        p.setFont(QFont(MONO_FONT, 10, QFont.Bold))
        p.setPen(self._level_color(eff_lvl))
        sh_hdr_txt = "OFF" if sh_on is False else (f"{round(sh_lvl * 100)}%" if sh_lvl is not None else "—")
        p.drawText(QRectF(c1.left() + 10, c1.top() + 6, c1.width() - 20, 16), Qt.AlignRight | Qt.AlignVCenter, sh_hdr_txt)

        qw = (c1.width() - 28.0) / 2.0
        avail_h = c1.height() - 34.0
        qh = max(26.0, (avail_h - 14.0) / 3.0)
        q_specs = [
            ("FORE", 0, 0, 0),
            ("AFT", 1, 1, 0),
            ("PORT", 2, 0, 1),
            ("STBD", 3, 1, 1),
        ]
        for qname, idx, gx, gy in q_specs:
            val = sh_faces[idx] if len(sh_faces) > idx else sh_lvl
            eval_v = None if sh_on is False else val
            qcol = self._level_color(eval_v)
            qtxt = "OFF" if sh_on is False else (f"{round(eval_v * 100)}%" if eval_v is not None else "—")
            qr = QRectF(c1.left() + 10 + gx * (qw + 8), c1.top() + 26 + gy * (qh + 5), qw, qh)
            self._draw_seg_bar(p, qr, qname, eval_v, qtxt, qcol, segments=10, compact=True)

        hull = s.get("hull")
        h_col = self._level_color(hull, hi=0.60, mid=0.30, hi_col=C_GREEN)
        h_txt = f"{round(hull * 100)}%" if hull is not None else "—"
        self._draw_seg_bar(p, QRectF(c1.left() + 10, c1.top() + 26 + 2 * (qh + 5), c1.width() - 20, qh),
                           "HULL INTEGRITY", hull, h_txt, h_col, segments=18, compact=True)

        # -- Card 2: Propulsion & Fuel (Boost, H2, QT, Speed Wall)
        bh_row = (c2.height() - 22.0) / 4.0
        bpct = s.get("boost_pct")
        bcol = QColor(s.get("boost_col", "#28e0ff"))
        self._draw_seg_bar(p, QRectF(c2.left() + 10, c2.top() + 7, c2.width() - 20, bh_row - 4),
                           "BOOST", None if bpct is None else bpct / 100.0,
                           f"{bpct}%" if bpct is not None else "—", bcol, segments=14, compact=True)

        h2 = s.get("h2_frac")
        self._draw_seg_bar(p, QRectF(c2.left() + 10, c2.top() + 7 + bh_row, c2.width() - 20, bh_row - 4),
                           "H2 FUEL", h2, f"{round(h2 * 100)}%" if h2 is not None else "—",
                           self._level_color(h2, hi=0.35, mid=0.15, hi_col=C_CYAN), segments=14, compact=True)

        qtf = s.get("qt_frac")
        self._draw_seg_bar(p, QRectF(c2.left() + 10, c2.top() + 7 + bh_row * 2, c2.width() - 20, bh_row - 4),
                           "QT FUEL", qtf, f"{round(qtf * 100)}%" if qtf is not None else "—",
                           self._level_color(qtf, hi=0.35, mid=0.15, hi_col=C_CYAN), segments=14, compact=True)

        wall = s.get("wall") or {}
        w_pct = wall.get("pct", 0)
        w_col = C_RED if wall.get("warn") else C_CYAN
        self._draw_seg_bar(p, QRectF(c2.left() + 10, c2.top() + 7 + bh_row * 3, c2.width() - 20, bh_row - 4),
                           "SPEED WALL", w_pct / 100.0 if w_pct else 0.0,
                           wall.get("text", "(boost to learn)"), w_col, segments=14,
                           warn_frac=(wall.get("thr", 90) / 100.0), compact=True)

        # -- Card 3: Quantum Travel + Nav / Contract
        qt = s.get("quantum") or {}
        qst = qt.get("state") or "STANDBY"
        qactive = qst not in ("OFF", "STANDBY", "—", "")
        qcol = C_CYAN if qst == "TRAVELING" else (C_AMBER if qactive else C_MUTED)

        p.setFont(f_hdr)
        p.setPen(qcol)
        p.drawText(QRectF(c3.left() + 10, c3.top() + 6, c3.width() - 20, 16),
                   Qt.AlignLeft | Qt.AlignVCenter, f"QUANTUM  ·  {qst}")

        dest = qt.get("destination") or ("STANDBY" if not qactive else "LOCKED")
        p.setFont(QFont(UI_FONT, 12, QFont.Bold))
        p.setPen(C_TEXT if qactive else C_MUTED)
        p.drawText(QRectF(c3.left() + 10, c3.top() + 23, c3.width() - 20, 20),
                   Qt.AlignLeft | Qt.AlignVCenter, f"→ {dest}" if qt.get("destination") else dest)

        eta = qt.get("eta_text") or "—"
        dist = qt.get("distance_text") or "—"
        p.setFont(QFont(MONO_FONT, 9, QFont.Bold))
        p.setPen(C_CYAN if qactive else C_MUTED)
        p.drawText(QRectF(c3.left() + 10, c3.top() + 44, c3.width() - 20, 16),
                   Qt.AlignLeft | Qt.AlignVCenter, f"ETA {eta}   ·   DIST {dist}")

        sp = qt.get("spool")
        cal = qt.get("calibration")
        qprog = cal if (qst == "ALIGNING" and cal is not None) else (sp if sp is not None else (1.0 if qst == "TRAVELING" else 0.0))
        qbar = QRectF(c3.left() + 10, c3.top() + 64, c3.width() - 20, 8)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#0a2033"))
        p.drawRect(qbar)
        if qprog and qprog > 0:
            p.setBrush(C_CYAN if qst == "TRAVELING" else C_AMBER)
            p.drawRect(QRectF(qbar.left(), qbar.top(), qbar.width() * min(1.0, qprog), qbar.height()))

        div_y = c3.top() + 80.0
        p.setPen(QPen(QColor("#13334b"), 1.0))
        p.drawLine(QPointF(c3.left() + 10, div_y), QPointF(c3.right() - 10, div_y))

        loc = s.get("location") or {}
        ct = s.get("contract") or {}
        p.setFont(QFont(UI_FONT, 10, QFont.Bold))
        p.setPen(C_TEXT if loc.get("breadcrumb") else C_MUTED)
        p.drawText(QRectF(c3.left() + 10, div_y + 5, c3.width() - (96 if loc.get("armistice") else 20), 18),
                   Qt.AlignLeft | Qt.AlignVCenter, loc.get("breadcrumb") or "NO QUANTUM MARKER")

        if loc.get("armistice"):
            ar = QRectF(c3.right() - 84, div_y + 5, 74, 17)
            p.fillPath(chamfer_path(ar, 3.0), QColor("#0b3a28"))
            p.setPen(QPen(C_GREEN, 1.0))
            p.setBrush(Qt.NoBrush)
            p.drawPath(chamfer_path(ar, 3.0))
            p.setFont(QFont(MONO_FONT, 7, QFont.Bold))
            p.setPen(C_GREEN)
            p.drawText(ar, Qt.AlignCenter, "ARMISTICE")

        if ct.get("title"):
            p.setFont(QFont(UI_FONT, 9, QFont.Bold))
            p.setPen(C_AMBER)
            ct_head = f"{ct['title']} [{ct['progress']}]" if ct.get("progress") else ct["title"]
            p.drawText(QRectF(c3.left() + 10, div_y + 26, c3.width() - 20, 16),
                       Qt.AlignLeft | Qt.AlignVCenter, ct_head)
            if ct.get("objective"):
                p.setFont(QFont(UI_FONT, 8))
                p.setPen(C_TEXT)
                p.drawText(QRectF(c3.left() + 10, div_y + 42, c3.width() - 20, 16),
                           Qt.AlignLeft | Qt.AlignVCenter, ct["objective"])
        else:
            jur = loc.get("jurisdiction") or "—"
            cs = s.get("crimestat")
            cs_txt = f"  ·  CS {cs}" if cs not in (None, "—") else ""
            p.setFont(QFont(MONO_FONT, 8))
            p.setPen(C_RED if (isinstance(cs, (int, float)) and cs > 0) else C_MUTED)
            p.drawText(QRectF(c3.left() + 10, div_y + 28, c3.width() - 20, 16),
                       Qt.AlignLeft | Qt.AlignVCenter, f"{jur}{cs_txt}")

        p.end()



def set_text(w, text):
    """setText only when the text changed: an identical rewrite still repaints the label (visible flicker)."""
    if w.text() != text:
        w.setText(text)


def lab(text="", cls="", parent=None):
    l = QLabel(text, parent)
    if cls:
        l.setObjectName(cls)
    l.setFocusPolicy(Qt.NoFocus)
    return l


class Bar(QFrame):
    """Progress bar with an optional threshold marker (kept for compatibility)."""

    def __init__(self, marker=False):
        super().__init__()
        self.setObjectName("bar")
        self.fill = QFrame(self)
        self.fill.setObjectName("fill")
        self.mark = QFrame(self) if marker else None
        if self.mark:
            self.mark.setStyleSheet("background:#ffaa22")
        self.pct, self.thr, self.col = 0, 90, "#28e0ff"

    def set(self, pct, col, thr=None):
        self.pct, self.col = pct, col
        if thr is not None:
            self.thr = thr
        self.fill.setStyleSheet(f"background:{col};border-radius:2px")
        self._lay()

    def _lay(self):
        w, h = self.width(), self.height()
        self.fill.setGeometry(0, 0, int(w * self.pct / 100), h)
        if self.mark:
            self.mark.setGeometry(int(w * self.thr / 100), 0, 2, h)

    def resizeEvent(self, e):
        self._lay()


class Keypad(QFrame):
    """In-window number pad for SET MAX (a dialog would be a new window that takes focus)."""

    def __init__(self, parent, done):
        super().__init__(parent)
        self.setObjectName("keypad")
        self.done, self.val = done, ""
        v = QVBoxLayout(self)
        self.title = lab("MAX SPEED FOR THIS SHIP (m/s)", "h3")
        self.disp = lab("", "kpdisp")
        self.disp.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        v.addWidget(self.title)
        v.addWidget(self.disp)
        g = QGridLayout()
        keys = ["7", "8", "9", "4", "5", "6", "1", "2", "3", "⌫", "0", "."]
        for i, k in enumerate(keys):
            b = Btn(k)
            b.clicked.connect(lambda _=False, k=k: self._key(k))
            g.addWidget(b, i // 3, i % 3)
        v.addLayout(g, 1)
        r = QHBoxLayout()
        for t, fn, st in (("CANCEL", lambda: self.close_pad(None, False), "off"),
                          ("LEARNED", lambda: self.close_pad(None, True), ""),
                          ("SET", lambda: self.close_pad(self.val, True), "on")):
            b = Btn(t, st)
            b.clicked.connect(fn)
            r.addWidget(b)
        v.addLayout(r)
        self.hide()

    def open(self):
        self.val = ""
        self.disp.setText("learned")
        p = self.parentWidget()
        w, h = int(p.width() * 0.26), int(p.height() * 0.92)
        self.setGeometry((p.width() - w) // 2, (p.height() - h) // 2, w, h)
        self.raise_()
        self.show()

    def _key(self, k):
        if k == "⌫":
            self.val = self.val[:-1]
        elif len(self.val) < 6 and not (k == "." and "." in self.val):
            self.val += k
        self.disp.setText(self.val or "learned")

    def close_pad(self, val, send):
        self.hide()
        if send:
            try:
                self.done(float(val) if val else None)
            except ValueError:
                self.done(None)


class ConfigPanel(QFrame):
    """In-window settings overlay (BETTY voice/preset/volume/callouts)."""

    def __init__(self, dash):
        super().__init__(dash)
        self.d = dash
        self.setObjectName("cfg")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setAutoFillBackground(True)
        self.setFocusPolicy(Qt.NoFocus)
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 8, 12, 8)
        root.setSpacing(6)
        top = QHBoxLayout()
        top.addWidget(lab("DASH CONFIG", "cfgtitle"))
        top.addStretch(1)
        self.closeBtn = Btn("✕  CLOSE", "off")
        self.closeBtn.setObjectName("cfgclose")
        self.closeBtn.clicked.connect(self.close_panel)
        top.addWidget(self.closeBtn, 0)
        root.addLayout(top, 0)
        body = QHBoxLayout()
        body.setSpacing(10)
        nav = QVBoxLayout()
        nav.setSpacing(6)
        self.stack = QStackedWidget()
        self.navBtns = {}
        self.nav = nav
        nav.addStretch(1)
        self.add_section("betty", "BETTY", self._betty_page())
        self.add_section("ship", "SHIP TOGGLES", self._ship_page())
        self.add_section("controls", "CONTROLS / KEYBINDS", self._controls_page())
        body.addLayout(nav, 0)
        body.addWidget(self.stack, 1)
        root.addLayout(body, 1)
        self.hide()

    def add_section(self, key, title, page):
        b = Btn(title, "on" if not self.navBtns else "")
        b.setObjectName("cfgnav")
        b.setMinimumWidth(self.d.px(24))
        b.clicked.connect(lambda _=False, k=key: self.show_section(k))
        self.nav.insertWidget(len(self.navBtns), b)
        self.navBtns[key] = (b, self.stack.addWidget(page))

    def show_section(self, key):
        for k, (b, i) in self.navBtns.items():
            b.set_base("on" if k == key else "")
            if k == key:
                self.stack.setCurrentIndex(i)

    def _betty_page(self):
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(6)
        r1 = QHBoxLayout()
        r1.setSpacing(8)
        self.muteBtn = Btn("BETTY ON", "on")
        self.muteBtn.setObjectName("cfgmute")
        self.muteBtn.clicked.connect(lambda: self.d.send({"type": "apex", "cmd": "mute", "on": not dm.betty_state(self.d.m.APEX)["muted"]}))
        r1.addWidget(self.muteBtn, 2)
        vbox = QVBoxLayout()
        vbox.setSpacing(0)
        vh = QHBoxLayout()
        vh.addWidget(lab("VOLUME", "h3f"))
        self.volV = lab("100%", "cfgvol")
        vh.addWidget(self.volV)
        vh.addStretch(1)
        vh.addWidget(lab("release to hear a test", "cfghint"))
        vbox.addLayout(vh)
        self.vol = QSlider(Qt.Horizontal)
        self.vol.setObjectName("mp")
        self.vol.setRange(0, 100)
        self.vol.setSingleStep(5)
        self.vol.setPageStep(10)
        self.vol.setFocusPolicy(Qt.NoFocus)
        self.vol.setValue(100)
        self.vol.valueChanged.connect(self._vol_moved)
        self.vol.sliderReleased.connect(self._vol_send)
        vbox.addWidget(self.vol)
        r1.addLayout(vbox, 5)
        self.volTimer = QTimer(self)
        self.volTimer.setSingleShot(True)
        self.volTimer.timeout.connect(self._vol_send)
        v.addLayout(r1, 3)
        r2 = QHBoxLayout()
        r2.setSpacing(8)
        r2.addWidget(lab("PRESET", "h3f"))
        self.presetBtns = {}
        for name, text in dm.BETTY_PRESETS:
            b = Btn(text)
            b.setObjectName("cfgpreset")
            b.clicked.connect(lambda _=False, n=name: self.d.send({"type": "apex", "cmd": "betty_preset", "name": n}))
            r2.addWidget(b, 3)
            self.presetBtns[name] = b
        self.custom = lab("", "cfghint")
        r2.addWidget(self.custom, 2)
        v.addLayout(r2, 3)
        r3 = QHBoxLayout()
        r3.setSpacing(8)
        r3.addWidget(lab("LINE PACK", "h3f"))
        self.packBtns = {}
        for name, text in dm.BETTY_PACKS:
            b = Btn(text)
            b.setObjectName("cfgpreset")
            b.clicked.connect(lambda _=False, n=name: self.d.send({"type": "apex", "cmd": "betty_pack", "name": n}))
            r3.addWidget(b, 2)
            self.packBtns[name] = b
        r3.addSpacing(16)
        r3.addWidget(lab("VOICE", "h3f"))
        self.voiceBtns = {}
        for name, text in dm.BETTY_VOICES:
            b = Btn(text)
            b.setObjectName("cfgvoice")
            b.clicked.connect(lambda _=False, n=name: self.d.send({"type": "apex", "cmd": "betty_voice", "name": n}))
            r3.addWidget(b, 2)
            self.voiceBtns[name] = b
        v.addLayout(r3, 3)
        v.addWidget(lab("CALLOUTS  (tap to switch on / off)", "h3f"))
        g = QGridLayout()
        g.setSpacing(6)
        self.callBtns = {}
        for ri, row in enumerate(dm.BETTY_ROWS):
            for ci, (aid, text) in enumerate(row):
                b = Btn(text, "on")
                b.setObjectName("cfgcall")
                b.clicked.connect(lambda _=False, a=aid: self.toggle(a))
                g.addWidget(b, ri, ci)
                self.callBtns[aid] = b
        v.addLayout(g, 12)
        return w

    def _ship_page(self):
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(8)
        v.addWidget(lab("SECONDARY FLIGHT TOGGLES", "h3"))
        g = QGridLayout()
        g.setSpacing(10)
        self.shipToggles = {}
        specs = [
            ("grav", "GRAV COMP", "v_ifcs_gravity_compensation_toggle"),
            ("prox", "PROX ASSIST", "v_ifcs_proximity_assist_toggle"),
            ("stability", "STABILITY", "v_ifcs_stability_toggle"),
            ("wind", "WIND COMP", "v_ifcs_wind_compensation_toggle"),
            ("lightamp", "LIGHT AMP", "v_light_amplification_toggle"),
            ("advhud", "ADV HUD", "v_flight_advanced_hud_toggle"),
        ]
        for i, (k, label, act) in enumerate(specs):
            b = Btn(label, led=True, cut=8.0)
            b.setMinimumHeight(72)
            b.clicked.connect(lambda _=False, a=act: self.d.action(a))
            self.shipToggles[k] = b
            g.addWidget(b, i // 3, i % 3)
        v.addLayout(g, 1)
        v.addWidget(lab("Lit = active in live telemetry. Rare toggles live here to keep the right panel clean.", "cfghint"))
        return w

    def _controls_page(self):
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(12)
        v.addWidget(lab("STAR CITIZEN CONTROLS", "h3"))
        row = QHBoxLayout()
        row.setSpacing(10)
        row.addWidget(lab("CHANNEL", "h3f"))
        self.syncChannel = "auto"
        self.chanBtns = {}
        for ch, txt in (("auto", "AUTO"), ("PTU", "PTU"), ("LIVE", "LIVE"), ("EPTU", "EPTU")):
            b = Btn(txt, "cyan" if ch == "auto" else "")
            b.setMinimumSize(150, 64)
            b.clicked.connect(lambda _=False, c=ch: self.set_sync_channel(c))
            self.chanBtns[ch] = b
            row.addWidget(b, 0)
        row.addStretch(1)
        v.addLayout(row)
        self.syncBtn = Btn("⟳  SYNC SC CONTROLS", "on")
        self.syncBtn.setMinimumHeight(110)
        self.syncBtn.setStyleSheet("font-size:30px;")
        self.syncBtn.clicked.connect(self.sync_controls)
        v.addWidget(self.syncBtn, 0)
        self.syncStatus = lab("Not synced yet — tap SYNC SC CONTROLS to pull your current Star Citizen binds.", "cfghint")
        self.syncStatus.setWordWrap(True)
        self.syncStatus.setStyleSheet("font-size:22px;color:#bfe9ff;")
        v.addWidget(self.syncStatus, 0)
        v.addWidget(lab("Reads your Star Citizen actionmaps.xml (AUTO = most recently saved channel) and updates the "
                        "dash keypress binds live — no restart. Keys you set by hand are kept when the game has no "
                        "keyboard bind for that button.", "cfghint"))
        v.addStretch(1)
        self._sync_pending = False
        return w

    def set_sync_channel(self, ch):
        self.syncChannel = ch
        for c, b in self.chanBtns.items():
            b.set_base("cyan" if c == ch else "")

    def sync_controls(self):
        self._sync_pending = True
        self.syncStatus.setText("Syncing controls…")
        self.syncStatus.setStyleSheet("font-size:22px;color:#ffe19a;")
        if not self.d.send({"type": "sync_controls", "channel": self.syncChannel}):
            self._sync_pending = False
            self.syncStatus.setText("Not connected to the bridge — start the dash bridge and try again.")
            self.syncStatus.setStyleSheet("font-size:22px;color:#ff9aa4;")

    def on_sync_result(self, m):
        self._sync_pending = False
        msg = str(m.get("message") or "")
        if m.get("ok"):
            n = len(m.get("conflicts") or [])
            if n:
                msg += f" · {n} conflict note{'s' if n != 1 else ''}"
            self.syncStatus.setStyleSheet("font-size:22px;color:#98ffca;")
        else:
            self.syncStatus.setStyleSheet("font-size:22px;color:#ff9aa4;")
        self.syncStatus.setText(msg or ("Sync finished" if m.get("ok") else "Sync failed"))

    def refresh_ship(self):
        M = self.d.m
        F = dm.V + "flight.settings."
        states = {
            "grav": M.avail(F + "ifcsGravityCompensation"),
            "prox": M.avail(F + "ifcsProximityAssist"),
            "stability": M.avail(F + "ifcsStability"),
            "wind": M.avail(F + "ifcsWindCompensation"),
            "lightamp": bool(M.g(F + "flightLightAmplification")),
            "advhud": bool(M.g(F + "advancedHudEnabledScm") or M.g(F + "advancedHudEnabledNav")),
        }
        for k, b in getattr(self, "shipToggles", {}).items():
            on = states.get(k)
            b.set_base("cyan" if on else "")
            b.set_led("cyan" if on else "")

    def toggle(self, aid):
        st = dm.betty_state(self.d.m.APEX)
        self.d.send({"type": "apex", "cmd": "betty_toggle", "id": aid, "on": aid in st["disabled"]})

    def _vol_moved(self, x):
        self.volV.setText(f"{x}%")
        if not self.vol.isSliderDown():
            self.volTimer.start(300)

    def _vol_send(self):
        self.volTimer.stop()
        self.d.send({"type": "apex", "cmd": "betty_volume", "value": self.vol.value(), "test": True})

    def refresh(self):
        st = dm.betty_state(self.d.m.APEX)
        self.muteBtn.set_base("off" if st["muted"] else "on")
        self.muteBtn.setText("BETTY MUTED  (tap to turn on)" if st["muted"] else "BETTY ON  (tap to mute)")
        if not self.vol.isSliderDown() and not self.volTimer.isActive() and self.vol.value() != st["volume"]:
            self.vol.blockSignals(True)
            self.vol.setValue(st["volume"])
            self.vol.blockSignals(False)
            self.volV.setText(f"{st['volume']}%")
        for n, b in self.presetBtns.items():
            b.set_base("on" if st["preset"] == n else "")
        self.custom.setText("CUSTOM (edited by hand)" if st["preset"] == "custom" else "")
        for aid, b in self.callBtns.items():
            off = aid in st["disabled"]
            b.set_base("off" if off else "on")
        for n, b in self.packBtns.items():
            b.set_base("on" if st["pack"] == n else "")
        for n, b in self.voiceBtns.items():
            b.set_base("on" if st["voice"] == n else "")

    def open(self):
        self.reposition(True)
        self.refresh()
        self.raise_()
        self.show()

    def close_panel(self):
        self.hide()

    def reposition(self, force=False):
        if force or not self.isHidden():
            p = self.d
            self.setGeometry(int(p.width() * 0.01), 2, int(p.width() * 0.98), p.height() - 4)


class PresetSlotBtn(Btn):
    """Preset slot button: just the slot number (1 / 2 / 3), crisp and centered."""

    def __init__(self, n, parent=None):
        super().__init__(str(n), cut=7.0, parent=parent)
        self.n = str(n)


class TwoLineBtn(Btn):
    """Power button with a primary line (MAX / ON / OFF) and a crisp system tag (WPN / ENG / SHLD) underneath.
    setText() from telemetry updates only changes the primary line; the tag is always kept."""

    def __init__(self, primary, sub, st="", parent=None, led: bool = False, cut: float = 8.0):
        self._primary = str(primary)
        self.sub = str(sub)
        super().__init__(self._primary, st, parent=parent, led=led, cut=cut)

    def setText(self, text):
        self._primary = str(text)
        super().setText(self._primary)
        self.update()

    def primary(self):
        return self._primary

    def paintEvent(self, e):
        saved = self.text()
        QPushButton.setText(self, "")          # draw frame/LED only; both lines are drawn below
        try:
            super().paintEvent(e)
        finally:
            QPushButton.setText(self, saved)
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        r = QRectF(self.rect()).adjusted(1.0, 1.0, -1.0, -1.0)
        if r.width() < 4 or r.height() < 4:
            p.end()
            return
        st = str(self.property("st") or "")
        fg = {"hit": "#04080f", "on": "#98ffca", "cyan": "#b8f6ff", "off": "#ff9aa4",
              "warn": "#ffe19a", "mining": "#ffe19a"}.get(st, "#c6e8ff")
        subc = {"hit": "#06202c", "on": "#c9ffe2", "cyan": "#d6faff", "off": "#ffc4ca",
                "warn": "#fff0c8", "mining": "#fff0c8"}.get(st, "#8fd3ff")
        top = 7.0 if self._led else 2.0
        area = r.adjusted(4.0, top, -4.0, -3.0)
        h = area.height()
        pf = QFont(self.font())
        pf.setBold(True)
        pf.setPixelSize(max(11, int(min(h * 0.42, r.width() * 0.30))))
        sf = QFont(self.font())
        sf.setBold(True)
        sf.setPixelSize(max(9, int(min(h * 0.27, r.width() * 0.20))))
        sf.setLetterSpacing(QFont.AbsoluteSpacing, 1.5)
        gap = max(1.0, h * 0.03)
        ph, sh = QFontMetrics(pf).height(), QFontMetrics(sf).height()
        y0 = area.top() + max(0.0, (h - (ph + gap + sh)) / 2.0)
        p.setFont(pf)
        p.setPen(QColor(fg))
        p.drawText(QRectF(area.left(), y0, area.width(), ph), Qt.AlignCenter, self._primary)
        p.setFont(sf)
        p.setPen(QColor(subc))
        p.drawText(QRectF(area.left(), y0 + ph + gap, area.width(), sh), Qt.AlignCenter, self.sub)
        p.end()


class PowerRecallRunner(QObject):
    """QTimer-driven, non-blocking dispatcher for a preset recall sequence.
    Starting a new recall cancels whatever is still queued from the previous one."""
    finished = Signal(object)      # slot number (or None) when a sequence completes
    cancelled = Signal(object)

    def __init__(self, send, parent=None):
        super().__init__(parent)
        self._send = send
        self.queue: list[dict] = []
        self.tag = None
        self.delay_ms = pp.DEFAULT_STEP_DELAY_MS
        self.sent: list[dict] = []
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self._step)

    @property
    def running(self) -> bool:
        return bool(self.queue) or self.timer.isActive()

    def cancel(self):
        was = self.running
        self.timer.stop()
        self.queue = []
        if was:
            self.cancelled.emit(self.tag)
        self.tag = None
        return was

    def start(self, seq, delay_ms=pp.DEFAULT_STEP_DELAY_MS, tag=None):
        self.cancel()
        self.queue = [dict(m) for m in seq]
        self.delay_ms = pp.clean_step_delay(delay_ms)
        self.tag = tag
        self.sent = []
        if self.queue:
            QTimer.singleShot(0, self._step)     # first step right away, still off the click handler
        else:
            self.finished.emit(self.tag)

    def _step(self):
        if not self.queue:
            return
        msg = self.queue.pop(0)
        try:
            self._send(msg)
        except Exception:
            pass
        self.sent.append(msg)
        if self.queue:
            self.timer.start(self.delay_ms)
        else:
            tag, self.tag = self.tag, None
            self.finished.emit(tag)


class PowerPresetPanel(QFrame):
    """Touch-friendly SET popup for per-ship power presets (cockpit styled like CONFIG / BETTY)."""

    def __init__(self, dash):
        super().__init__(dash)
        self.d = dash
        self.setObjectName("cfg")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setAutoFillBackground(True)
        self.setFocusPolicy(Qt.NoFocus)
        self.scope = "ship"
        self.slot_n = "1"
        self.edit: dict = {}
        root = QVBoxLayout(self)
        root.setContentsMargins(18, 10, 18, 12)
        root.setSpacing(8)

        top = QHBoxLayout()
        top.setSpacing(10)
        self.title = lab("POWER PRESETS", "cfgtitle")
        self.title.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        top.addWidget(self.title, 1)
        self.scopeShip = Btn("CURRENT SHIP")
        self.scopeDef = Btn("DEFAULT")
        for b, sc in ((self.scopeShip, "ship"), (self.scopeDef, "DEFAULT")):
            b.setMinimumSize(190, 48)
            b.clicked.connect(lambda _=False, sc=sc: self.set_scope(sc))
            top.addWidget(b, 0)
        root.addLayout(top, 0)

        mid = QHBoxLayout()
        mid.setSpacing(10)
        self.slotBtns = {}
        for n in pp.SLOTS:
            b = PresetSlotBtn(n)
            b.setMinimumSize(150, 54)
            b.clicked.connect(lambda _=False, n=n: self.select_slot(n))
            self.slotBtns[n] = b
            mid.addWidget(b, 0)
        mid.addStretch(1)
        root.addLayout(mid, 0)

        cards = QHBoxLayout()
        cards.setSpacing(14)
        self.cards = {}
        for s, title in (("wpn", "WPN"), ("eng", "ENG"), ("shld", "SHLD")):
            f = QFrame()
            f.setObjectName("pcard")
            f.setStyleSheet("QFrame#pcard{background:#061422;border:1px solid #1d5f80;border-radius:6px;}")
            v = QVBoxLayout(f)
            v.setContentsMargins(12, 6, 12, 10)
            v.setSpacing(6)
            t = lab(title, "pt")
            t.setAlignment(Qt.AlignCenter)
            v.addWidget(t, 0)
            row = QHBoxLayout()
            row.setSpacing(10)
            minus = Btn("−")
            plus = Btn("+")
            for b in (minus, plus):
                b.setMinimumSize(110, 110)
                b.setStyleSheet("font-size:44px;")
            val = lab("0", "")
            val.setAlignment(Qt.AlignCenter)
            val.setStyleSheet("color:#e8fbff;font-size:64px;font-weight:bold;background:transparent;border:none;")
            minus.clicked.connect(lambda _=False, s=s: self.bump(s, -1))
            plus.clicked.connect(lambda _=False, s=s: self.bump(s, +1))
            row.addWidget(minus, 0)
            row.addWidget(val, 1)
            row.addWidget(plus, 0)
            v.addLayout(row, 1)
            mrow = QHBoxLayout()
            mrow.setSpacing(10)
            off = Btn("OFF", led=True)
            mx = Btn("MAX", led=True)
            for b in (off, mx):
                b.setMinimumHeight(64)
            off.clicked.connect(lambda _=False, s=s: self.set_mode(s, "off"))
            mx.clicked.connect(lambda _=False, s=s: self.set_mode(s, "max"))
            mrow.addWidget(off, 1)
            mrow.addWidget(mx, 1)
            v.addLayout(mrow, 0)
            self.cards[s] = {"minus": minus, "plus": plus, "val": val, "off": off, "max": mx}
            cards.addWidget(f, 1)
        root.addLayout(cards, 1)

        bot = QHBoxLayout()
        bot.setSpacing(14)
        self.status = lab("", "cfghint")
        bot.addWidget(self.status, 1)
        self.testBtn = Btn("TEST LIVE", "warn")
        self.saveBtn = Btn("SAVE", "on")
        self.closeBtn = Btn("✕  CLOSE", "off")
        self.testBtn.clicked.connect(self.test_live)
        self.saveBtn.clicked.connect(self.save)
        self.closeBtn.clicked.connect(self.close_panel)
        for b in (self.testBtn, self.saveBtn, self.closeBtn):
            b.setMinimumSize(230, 66)
            bot.addWidget(b, 0)
        root.addLayout(bot, 0)
        self.hide()

    # ---- state helpers
    def ship_name(self):
        return self.d.current_ship_name()

    def effective_scope(self):
        return "DEFAULT" if (self.scope == "DEFAULT" or not self.ship_name()) else "ship"

    def open(self):
        self.scope = "ship" if self.ship_name() else "DEFAULT"
        self.reposition()
        self.load_edit()
        self.status.setText("")
        self.raise_()
        self.show()
        self.refresh()

    def close_panel(self):
        self.hide()

    def reposition(self):
        p = self.d
        self.setGeometry(int(p.width() * 0.06), int(p.height() * 0.02), int(p.width() * 0.88), int(p.height() * 0.96))

    def load_edit(self):
        self.edit = self.d.presets.slots_for(self.ship_name(), self.effective_scope())
        self.refresh()

    def set_scope(self, sc):
        if sc == "ship" and not self.ship_name():
            return
        self.scope = sc
        self.load_edit()
        self.status.setText("")

    def select_slot(self, n):
        self.slot_n = str(n)
        self.refresh()

    def cur(self):
        return self.edit[self.slot_n]

    def bump(self, s, d):
        c = self.cur()[s]
        base = 0 if c["mode"] == "off" else (pp.MAX_PIPS if c["mode"] == "max" else c["pips"])
        c["mode"] = "pips"
        c["pips"] = max(0, min(pp.MAX_PIPS, base + d))
        self.refresh()

    def set_mode(self, s, mode):
        c = self.cur()[s]
        c["mode"] = "pips" if c["mode"] == mode else mode      # tapping the active mode returns to pips
        self.refresh()

    def refresh(self):
        ship = self.ship_name()
        sc = self.effective_scope()
        who = "DEFAULT" if sc == "DEFAULT" else ship
        note = ("   · NO CUSTOM ENTRY YET, USING DEFAULT"
                if sc == "ship" and not self.d.presets.has_ship(ship) else "")
        full = f"POWER PRESETS  //  {who}"
        f = QFont(self.title.font())
        f.setPixelSize(max(12, int(self.d.height() * 0.04)))
        f.setBold(True)
        f.setLetterSpacing(QFont.AbsoluteSpacing, 3)
        tw = self.title.width()
        if tw < 400:      # not laid out yet: estimate from the panel width minus the two scope buttons
            tw = self.width() - 36 - 2 * 190 - 2 * 10
        avail = max(50, tw - 12)
        fm = QFontMetrics(f)
        if fm.horizontalAdvance(full + note) > avail:
            note = ""
        set_text(self.title, fm.elidedText(full, Qt.ElideRight, avail) + note)
        self.scopeShip.set_base("cyan" if sc == "ship" else "")
        self.scopeDef.set_base("cyan" if sc == "DEFAULT" else "")
        for n, b in self.slotBtns.items():
            b.set_base("cyan" if n == self.slot_n else "")
        for s, c in self.cards.items():
            cfg = self.cur()[s]
            txt = "OFF" if cfg["mode"] == "off" else "MAX" if cfg["mode"] == "max" else str(cfg["pips"])
            set_text(c["val"], txt)
            c["val"].setStyleSheet("font-size:64px;font-weight:bold;background:transparent;border:none;color:"
                                   + ("#ff9aa4" if cfg["mode"] == "off" else "#ffe19a" if cfg["mode"] == "max" else "#e8fbff") + ";")
            c["off"].set_base("off" if cfg["mode"] == "off" else "")
            c["max"].set_base("warn" if cfg["mode"] == "max" else "")

    def test_live(self):
        self.d.run_preset_slot(self.cur(), tag=None, why=f"TEST {self.slot_n}")
        self.status.setText(f"Testing slot {self.slot_n}: {pp.slot_summary(self.cur())}")

    def save(self):
        sc = self.effective_scope()
        for n in pp.SLOTS:
            self.d.presets.set_slot(self.ship_name(), n, self.edit[n], scope=sc, save=False)
        ok = self.d.presets.save()
        self.d.refresh_preset_bar()
        self.status.setText(("Saved" if ok else "Save failed") + f" to {'DEFAULT' if sc == 'DEFAULT' else self.ship_name()}")
        self.refresh()


# --------------------------------------------------------------------------- Main NativeDash MFD Window
class BeamDial(QWidget):
    """Cockpit rotary touch dial for mining laser BEAM POWER (QPainter).
    270 deg sweep: 0% at bottom-left, clockwise over the top to 100% at bottom-right.
    Tap/drag anywhere on the dial tracks the angle (snapped to 5%, same as the old slider);
    the value is emitted on release (pressed) and after wheel nudges settle (committed),
    so the bridge only gets one mining_power command per gesture."""

    pressed = Signal(int)
    committed = Signal(int)
    START = 225.0   # Qt angle of 0% (bottom-left)
    SWEEP = 270.0

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFocusPolicy(Qt.NoFocus)
        self.setAttribute(Qt.WA_AcceptTouchEvents, True)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setMinimumSize(150, 150)
        self._value = 0
        self._down = False
        self._touch = False
        self._wheel_acc = 0
        self._wheel_timer = QTimer(self)
        self._wheel_timer.setSingleShot(True)
        self._wheel_timer.timeout.connect(self._wheel_commit)

    # ---- state
    def value(self) -> int:
        return self._value

    def is_down(self) -> bool:
        return self._down

    def set_value(self, v):
        v = int(max(0, min(100, round(float(v) / 5.0) * 5)))
        if v != self._value:
            self._value = v
            self.update()

    # ---- geometry -> value
    def _value_at(self, pos: QPointF) -> int | None:
        cx, cy = self.width() / 2.0, self.height() / 2.0
        dx, dy = pos.x() - cx, cy - pos.y()
        if math.hypot(dx, dy) < min(self.width(), self.height()) * 0.12:
            return None  # dead zone in the very middle: ignore
        ang = math.degrees(math.atan2(dy, dx)) % 360.0
        t = (self.START - ang) % 360.0
        if t > self.SWEEP:
            # bottom gap (90 deg): pick the nearer end
            t = 0.0 if t > self.SWEEP + (360.0 - self.SWEEP) / 2.0 else self.SWEEP
        return int(round(t / self.SWEEP * 100.0 / 5.0) * 5)

    def _track(self, pos):
        v = self._value_at(QPointF(pos))
        if v is not None and v != self._value:
            self._value = v
            self.update()

    # ---- mouse (Windows touch usually arrives synthesized as mouse)
    def mousePressEvent(self, e):
        if e.button() != Qt.LeftButton:
            return
        if self._touch:
            return
        self._down = True
        self._track(e.position())
        e.accept()

    def mouseMoveEvent(self, e):
        if self._down and not self._touch:
            self._track(e.position())
            e.accept()

    def mouseReleaseEvent(self, e):
        if e.button() != Qt.LeftButton or self._touch:
            return
        if self._down:
            self._track(e.position())
            self._down = False
            self.pressed.emit(self._value)
        e.accept()

    # ---- raw touch
    def event(self, e):
        t = e.type()
        if t in (QEvent.Type.TouchBegin, QEvent.Type.TouchUpdate, QEvent.Type.TouchEnd, QEvent.Type.TouchCancel):
            pts = e.points()
            if t == QEvent.Type.TouchBegin:
                self._touch = True
                self._down = True
            if pts and t != QEvent.Type.TouchCancel:
                self._track(pts[0].position())
            if t in (QEvent.Type.TouchEnd, QEvent.Type.TouchCancel):
                was = self._down
                self._down = False
                if was and t == QEvent.Type.TouchEnd:
                    self.pressed.emit(self._value)
                QTimer.singleShot(120, self._clear_touch)
            e.accept()
            return True
        return super().event(e)

    def _clear_touch(self):
        self._touch = False

    # ---- mouse wheel: +-5% per notch, committed shortly after the last notch
    def wheelEvent(self, e):
        d = e.angleDelta().y()
        if d == 0:
            return
        self._wheel_acc += d
        while abs(self._wheel_acc) >= 120:
            step = 5 if self._wheel_acc > 0 else -5
            self._wheel_acc -= 120 if self._wheel_acc > 0 else -120
            self.set_value(self._value + step)
        self._wheel_timer.start(250)
        e.accept()

    def _wheel_commit(self):
        self._wheel_acc = 0
        self.pressed.emit(self._value)

    def nudge(self, delta: int):
        self.set_value(self._value + delta)
        self.pressed.emit(self._value)

    # ---- paint
    @staticmethod
    def _power_color(frac: float) -> QColor:
        if frac < 0.6:
            a, b, t = C_CYAN, C_AMBER, frac / 0.6
        else:
            a, b, t = C_AMBER, C_RED, (frac - 0.6) / 0.4
        return QColor(int(a.red() + (b.red() - a.red()) * t),
                      int(a.green() + (b.green() - a.green()) * t),
                      int(a.blue() + (b.blue() - a.blue()) * t))

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        w, h = self.width(), self.height()
        side = min(w, h)
        if side < 60:
            p.end()
            return
        cx, cy = w / 2.0, h / 2.0
        R = side / 2.0 - 4.0
        frac = self._value / 100.0
        col = self._power_color(frac)

        # metallic dark-navy bezel
        bez = QRadialGradient(QPointF(cx, cy - R * 0.35), R * 1.3)
        bez.setColorAt(0.0, QColor("#16304a"))
        bez.setColorAt(0.7, QColor("#0a1a2c"))
        bez.setColorAt(1.0, QColor("#040a13"))
        p.setBrush(bez)
        p.setPen(QPen(QColor("#1d5a7c"), 1.6))
        p.drawEllipse(QPointF(cx, cy), R, R)
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor("#0e2a40"), 1.0))
        p.drawEllipse(QPointF(cx, cy), R * 0.90, R * 0.90)

        # arc track + segmented glowing fill
        arc_r = R * 0.76
        arc_rect = QRectF(cx - arc_r, cy - arc_r, arc_r * 2, arc_r * 2)
        p.setPen(QPen(QColor("#0c2336"), max(6.0, R * 0.10), Qt.SolidLine, Qt.FlatCap))
        p.drawArc(arc_rect, int(self.START * 16), int(-self.SWEEP * 16))
        segs = 27
        lit = int(round(frac * segs))
        step = self.SWEEP / segs
        width = max(5.0, R * 0.085)
        for i in range(lit):
            a0 = self.START - i * step - 0.8
            c = self._power_color((i + 0.5) / segs)
            g = QColor(c.red(), c.green(), c.blue(), 55)
            p.setPen(QPen(g, width + 6.0, Qt.SolidLine, Qt.FlatCap))
            p.drawArc(arc_rect, int(a0 * 16), int(-(step - 1.6) * 16))
            p.setPen(QPen(c, width, Qt.SolidLine, Qt.FlatCap))
            p.drawArc(arc_rect, int(a0 * 16), int(-(step - 1.6) * 16))

        # tick marks + labels at 0/25/50/75/100
        f_t = QFont(MONO_FONT, max(7, int(R * 0.10)), QFont.Bold)
        p.setFont(f_t)
        for pct in (0, 25, 50, 75, 100):
            a = math.radians(self.START - self.SWEEP * pct / 100.0)
            ca, sa = math.cos(a), math.sin(a)
            major = pct in (0, 50, 100)
            p.setPen(QPen(C_CYAN if major else QColor("#5d84a6"), 1.8 if major else 1.2))
            p.drawLine(QPointF(cx + ca * R * 0.92, cy - sa * R * 0.92),
                       QPointF(cx + ca * R * (0.99 if major else 0.965), cy - sa * R * (0.99 if major else 0.965)))
        for pct in (0, 100):
            a = math.radians(self.START - self.SWEEP * pct / 100.0)
            lx, ly = cx + math.cos(a) * R * 0.60, cy - math.sin(a) * R * 0.60
            p.setPen(C_MUTED)
            p.drawText(QRectF(lx - 22, ly - 9, 44, 18), Qt.AlignCenter, f"{pct}")

        # inner face
        face_r = R * 0.60
        face = QRadialGradient(QPointF(cx, cy - face_r * 0.3), face_r * 1.4)
        face.setColorAt(0.0, QColor("#0d2236"))
        face.setColorAt(1.0, QColor("#040a12"))
        p.setBrush(face)
        p.setPen(QPen(QColor("#1a4d6e"), 1.4))
        p.drawEllipse(QPointF(cx, cy), face_r, face_r)

        # glowing indicator notch / pip on the rim
        a = math.radians(self.START - self.SWEEP * frac)
        px_, py_ = cx + math.cos(a) * R * 0.76, cy - math.sin(a) * R * 0.76
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(col.red(), col.green(), col.blue(), 70))
        p.drawEllipse(QPointF(px_, py_), R * 0.11, R * 0.11)
        p.setBrush(QColor("#eafaff"))
        p.setPen(QPen(col, 2.4))
        p.drawEllipse(QPointF(px_, py_), R * 0.055, R * 0.055)
        # pointer line from face edge to the pip
        p.setPen(QPen(col, 2.6, Qt.SolidLine, Qt.RoundCap))
        p.drawLine(QPointF(cx + math.cos(a) * face_r * 0.98, cy - math.sin(a) * face_r * 0.98),
                   QPointF(cx + math.cos(a) * R * 0.69, cy - math.sin(a) * R * 0.69))

        # center readout
        p.setPen(col)
        f_v = QFont(MONO_FONT, max(14, int(face_r * 0.62)), QFont.Black)
        p.setFont(f_v)
        p.drawText(QRectF(cx - face_r, cy - face_r * 0.62, face_r * 2, face_r * 0.95),
                   Qt.AlignCenter, f"{self._value}%")
        f_l = QFont(UI_FONT, max(7, int(face_r * 0.19)), QFont.Bold)
        f_l.setLetterSpacing(QFont.AbsoluteSpacing, 1.6)
        p.setFont(f_l)
        p.setPen(C_MUTED)
        p.drawText(QRectF(cx - face_r, cy + face_r * 0.30, face_r * 2, face_r * 0.36),
                   Qt.AlignCenter, "BEAM POWER")
        p.end()



class CompassStrip(ShipMfdWidget):
    """Standalone live scrolling heading compass tape (reuses the PFD heading tape drawing)."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumHeight(40)
        self.setMaximumHeight(48)

    def set_heading(self, hdg):
        self.snap = {"hdg_num": hdg}
        self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        p.fillRect(self.rect(), QColor("#040a12"))
        self._draw_heading_tape(p, rect, self.snap.get("hdg_num"))
        p.setPen(QPen(QColor("#153c59"), 1.0))
        p.setBrush(Qt.NoBrush)
        p.drawRect(rect)
        p.end()


class FlightReadyOverlay(QWidget):
    """Central FLIGHT READY startup button shown over the Flight panel while ship power is off / unknown."""

    def __init__(self, on_click, parent=None):
        super().__init__(parent)
        self.setFocusPolicy(Qt.NoFocus)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self._on_click = on_click
        self._hover = False
        self.setCursor(Qt.PointingHandCursor)
        self.phase = 0.0
        self._timer = QTimer(self)
        self._timer.setInterval(60)
        self._timer.timeout.connect(self._tick)

    def _tick(self):
        self.phase = (self.phase + 0.06) % 1.0
        self.update()

    def showEvent(self, e):
        self._timer.start()
        super().showEvent(e)

    def hideEvent(self, e):
        self._timer.stop()
        super().hideEvent(e)

    def button_rect(self) -> QRectF:
        w, h = self.width(), self.height()
        bw, bh = min(560.0, w * 0.62), min(210.0, h * 0.62)
        return QRectF((w - bw) / 2.0, (h - bh) / 2.0, bw, bh)

    def mousePressEvent(self, e):
        if self.button_rect().contains(e.position()):
            self._on_click()
        e.accept()

    def paintEvent(self, e):
        import math
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.fillRect(self.rect(), QColor(2, 6, 12, 205))
        r = self.button_rect()
        pulse = 0.5 + 0.5 * math.sin(self.phase * 2 * math.pi)
        for i, grow in enumerate((26.0, 16.0, 8.0)):
            a = int((18 + 26 * pulse) / (i + 1))
            p.setPen(QPen(QColor(40, 224, 255, a), 3.0))
            p.setBrush(Qt.NoBrush)
            p.drawPath(chamfer_path(r.adjusted(-grow, -grow, grow, grow), 18.0))
        p.setPen(QPen(QColor("#7ff0ff"), 3.0))
        p.setBrush(QColor("#06263a"))
        p.drawPath(chamfer_path(r, 16.0))
        f = QFont(UI_FONT, 34, QFont.Black)
        f.setLetterSpacing(QFont.AbsoluteSpacing, 5.0)
        p.setFont(f)
        p.setPen(QColor("#eafaff"))
        p.drawText(QRectF(r.left(), r.top() + r.height() * 0.16, r.width(), r.height() * 0.42),
                   Qt.AlignCenter, "FLIGHT READY")
        f2 = QFont(UI_FONT, 13, QFont.Bold)
        f2.setLetterSpacing(QFont.AbsoluteSpacing, 2.4)
        p.setFont(f2)
        p.setPen(QColor("#ffc24a"))
        p.drawText(QRectF(r.left(), r.top() + r.height() * 0.58, r.width(), r.height() * 0.26),
                   Qt.AlignCenter, "SHIP POWER OFFLINE — TAP TO INITIALIZE")
        p.end()


def ribbon_warning_colors(s: dict) -> dict:
    """Warning colour state per telemetry ribbon readout.

    Returns {key: state} with state in {'normal','climb','amber','red'} for
    speed / alt / ralt / g / vsi. Pure function so the thresholds are unit-testable.
    """
    landed = s.get("is_landed") is True
    ralt = s.get("ralt_num")
    out = {"speed": "normal", "alt": "normal", "ralt": "normal", "g": "normal", "vsi": "normal"}
    # SPEED vs speed wall: warn flag = at/over threshold (red); within 10 points of it = amber
    wall = s.get("wall") or {}
    wpct = wall.get("pct") or 0
    thr = wall.get("thr", 90) or 90
    if wall.get("warn") or (wpct and wpct >= thr):
        out["speed"] = "red"
    elif wpct and wpct >= thr - 10:
        out["speed"] = "amber"
    # ALT / RAD ALT: low only matters when airborne and radar altitude is known
    if not landed and ralt is not None:
        lvl = "red" if ralt < 50 else ("amber" if ralt < 150 else "normal")
        out["ralt"] = lvl
        out["alt"] = lvl
    # G-LOAD (absolute value so negative-G pulls warn too)
    gm = s.get("gm_num")
    if gm is not None:
        ag = abs(gm)
        out["g"] = "red" if ag >= 6.5 else ("amber" if ag >= 4.5 else "normal")
    # VSI
    vsi = s.get("vsi_num")
    if vsi is not None:
        if not landed and ralt is not None and ralt < 300 and vsi < -25:
            out["vsi"] = "red" if vsi < -50 else "amber"
        elif vsi > 0.4:
            out["vsi"] = "climb"
    return out


RIBBON_STATE_COL = {"amber": "#ffb020", "red": "#ff3b30", "climb": "#3dff8a"}


class IfcsPill(QWidget):
    """Compact flight status pill: ATMO density, GRAV COMP, WIND COMP (flat status readout, not a button)."""

    def __init__(self, key, parent=None):
        super().__init__(parent)
        self.key = key
        self.value = None
        self.setFocusPolicy(Qt.NoFocus)
        self.setFixedHeight(22)
        self.setFixedWidth(118 if key == "atmo" else 124)

    def set_value(self, v):
        if v != self.value:
            self.value = v
            self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        r = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        v = self.value
        if self.key == "atmo":
            label = "ATMO"
            if v is None:
                txt, col = "—", C_MUTED
            elif v > 0.005:
                txt, col = f"{v:.2f}", C_CYAN
            else:
                txt, col = "VACUUM", C_MUTED
            on = v is not None and v > 0.005
        else:
            label = "GRAV COMP" if self.key == "grav" else "WIND COMP"
            txt = "—" if v is None else ("ON" if v else "OFF")
            col = C_GREEN if v is True else (QColor("#7fa8c6") if v is False else C_MUTED)
            on = v is True
        p.fillPath(chamfer_path(r, 4.0), QColor("#06121f"))
        p.setPen(QPen(QColor("#1d4d6e") if on else QColor("#14354d"), 1.0))
        p.setBrush(Qt.NoBrush)
        p.drawPath(chamfer_path(r, 4.0))
        dot = 6.0
        cx, cy = r.left() + 9.0, r.center().y()
        p.setPen(Qt.NoPen)
        if on:
            p.setBrush(QColor(col.red(), col.green(), col.blue(), 60))
            p.drawEllipse(QPointF(cx, cy), dot * 0.9, dot * 0.9)
            p.setBrush(col)
        else:
            p.setBrush(QColor("#0e2336"))
            p.setPen(QPen(QColor("#2a4a64"), 1.0))
        p.drawEllipse(QPointF(cx, cy), dot / 2.0, dot / 2.0)
        p.setFont(QFont(UI_FONT, 8, QFont.Bold))
        p.setPen(QColor("#8fb6d2"))
        p.drawText(QRectF(cx + 8, r.top(), r.width() * 0.62, r.height()), Qt.AlignLeft | Qt.AlignVCenter, label)
        p.setFont(QFont(MONO_FONT, 9, QFont.Bold))
        p.setPen(col)
        p.drawText(r.adjusted(0, 0, -7, 0), Qt.AlignRight | Qt.AlignVCenter, txt)
        p.end()


class FlightRibbon(QWidget):
    """Large bright telemetry ribbon: MODE | G-LOAD | SPEED | ALT | RAD ALT | VSI with warning colours."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFocusPolicy(Qt.NoFocus)
        self.setFixedHeight(76)
        self.snap: dict = {}

    def set_snapshot(self, snap: dict):
        self.snap = snap
        self.update()

    def _cell(self, p, rect, label, value, col, big=False, sub="", alert=None):
        p.fillPath(chamfer_path(rect, 6.0), QColor("#2a0a0a") if alert == "red" else QColor("#06111e"))
        if alert == "red":
            glow = QColor(255, 59, 48, 70)
            p.setPen(QPen(glow, 6.0))
            p.setBrush(Qt.NoBrush)
            p.drawPath(chamfer_path(rect.adjusted(3, 3, -3, -3), 6.0))
            p.setPen(QPen(QColor("#ff3b30"), 2.2))
        elif alert == "amber":
            p.setPen(QPen(QColor("#ffb020"), 1.8))
        else:
            p.setPen(QPen(QColor("#1d4d6e"), 1.1))
        p.setBrush(Qt.NoBrush)
        p.drawPath(chamfer_path(rect, 6.0))
        f_l = QFont(UI_FONT, 9, QFont.Bold)
        f_l.setLetterSpacing(QFont.AbsoluteSpacing, 1.6)
        p.setFont(f_l)
        p.setPen(QColor("#9fc3dc"))
        p.drawText(rect.adjusted(12, 5, -8, 0), Qt.AlignLeft | Qt.AlignTop, label)
        p.setFont(QFont(MONO_FONT, 30 if big else 26, QFont.Bold))
        p.setPen(col)
        p.drawText(rect.adjusted(12, 16, -8, -2), Qt.AlignLeft | Qt.AlignVCenter, value)
        if sub:
            p.setFont(QFont(MONO_FONT, 10, QFont.Bold))
            p.setPen(C_AMBER)
            p.drawText(rect.adjusted(12, 5, -10, -3), Qt.AlignRight | Qt.AlignTop, sub)

    def _mode_cell(self, p, rect, value, col):
        """MODE cell: same look as the other ribbon cells, value font shrinks so 'SCM GUN' / 'NAV FLT' fit."""
        p.fillPath(chamfer_path(rect, 6.0), QColor("#06111e"))
        p.setPen(QPen(QColor("#1d4d6e"), 1.1))
        p.setBrush(Qt.NoBrush)
        p.drawPath(chamfer_path(rect, 6.0))
        f_l = QFont(UI_FONT, 9, QFont.Bold)
        f_l.setLetterSpacing(QFont.AbsoluteSpacing, 1.6)
        p.setFont(f_l)
        p.setPen(QColor("#9fc3dc"))
        p.drawText(rect.adjusted(12, 5, -8, 0), Qt.AlignLeft | Qt.AlignTop, "MODE")
        size, avail = 30, rect.width() - 22
        while size > 14 and QFontMetrics(QFont(MONO_FONT, size, QFont.Bold)).horizontalAdvance(value) > avail:
            size -= 1
        p.setFont(QFont(MONO_FONT, size, QFont.Bold))
        p.setPen(col)
        p.drawText(rect.adjusted(12, 16, -8, -2), Qt.AlignLeft | Qt.AlignVCenter, value)

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        s = self.snap
        w, h = self.width(), self.height()
        p.fillRect(self.rect(), QColor("#040a12"))
        gap = 6.0
        st = ribbon_warning_colors(s)
        bright = QColor("#eafaff")

        def col_for(key, base):
            return QColor(RIBBON_STATE_COL[st[key]]) if st[key] in ("amber", "red") else base

        # order: MODE | G-LOAD | SPEED (dead centre) | ALT | RAD ALT | VSI
        cw = (w - 5 * gap) / 6.0
        mm_base = s.get("master_mode") or "—"
        mm = s.get("mode_label") or mm_base
        mm_col = C_AMBER if "NAV" in mm_base else (QColor("#35e6ff") if "SCM" in mm_base else C_GREEN)
        self._mode_cell(p, QRectF(0, 0, cw, h), mm, mm_col)
        spd_col = col_for("speed", bright)
        vsi = s.get("vsi_num")
        vsi_txt = s.get("vsi_txt", "—")
        if vsi is not None and vsi > 0.05:
            vsi_txt = "+" + vsi_txt
        vsi_base = QColor("#3dff8a") if st["vsi"] == "climb" else bright
        gm_txt = s.get("gm_txt", "—")
        cells = [
            (1, "g", "G-LOAD", gm_txt, QColor("#35e6ff")),
            (3, "alt", "ALT  m", s.get("alt_txt", "—"), bright),
            (4, "ralt", "RAD ALT  m", s.get("ralt_txt", "—"), bright),
            (5, "vsi", "VSI  m/s", vsi_txt, vsi_base),
        ]
        self._cell(p, QRectF(2 * (cw + gap), 0, cw, h), "SPEED  m/s", s.get("speed_txt", "—"), spd_col, big=True,
                   sub=("BOOST" if s.get("boost_engaged") else ""),
                   alert=st["speed"] if st["speed"] in ("amber", "red") else None)
        for i, key, lb, val, base in cells:
            c = col_for(key, base) if val != "—" else C_MUTED
            alert = st[key] if st[key] in ("amber", "red") else None
            self._cell(p, QRectF(i * (cw + gap), 0, cw, h), lb, val, c, alert=alert)
        p.end()


class BottomCards(ShipMfdWidget):
    """Flight U-layout cards. part='all' draws the 3 cards side by side; 'shields' / 'nav' / 'fuel'
    draw only that card filling the whole widget (left leg / center bottom / right leg of the U)."""

    def __init__(self, parent=None, part: str = "all"):
        super().__init__(parent)
        self.part = part

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        w, h = self.width(), self.height()
        if w < 120 or h < 80:
            p.end()
            return
        s = self.snap
        p.fillRect(self.rect(), QColor("#040a12"))
        pad = 0.0
        gap = 8.0
        usable_w = w - 2 * gap
        c1_w = usable_w * 0.35
        c2_w = usable_w * 0.33
        c3_w = usable_w - c1_w - c2_w
        c1 = QRectF(pad, 0, c1_w, h)
        c2 = QRectF(c1.right() + gap, 0, c2_w, h)      # middle: quantum + nav
        c3 = QRectF(c2.right() + gap, 0, c3_w, h)      # right: boost/fuel/wall
        part = getattr(self, "part", "all")
        if part == "shields":
            c1 = QRectF(0, 0, w, h)
        elif part == "nav":
            c2 = QRectF(0, 0, w, h)
        elif part == "fuel":
            c3 = QRectF(0, 0, w, h)
        cards = {"all": (c1, c2, c3), "shields": (c1,), "nav": (c2,), "fuel": (c3,)}[part]
        for cr in cards:
            p.fillPath(chamfer_path(cr, 7.0), QColor("#06111e"))
            p.setPen(QPen(QColor("#153a54"), 1.1))
            p.setBrush(Qt.NoBrush)
            p.drawPath(chamfer_path(cr, 7.0))
        f_hdr = QFont(UI_FONT, 9, QFont.Bold)
        f_hdr.setLetterSpacing(QFont.AbsoluteSpacing, 1.5)

        if part in ("all", "shields"):
            # -- Left: circular shield ring (FORE/AFT/PORT/STBD arcs) + round HULL gauge in the middle
            sh_lvl = s.get("shield_level")
            sh_faces = s.get("shield_faces") or []
            nfaces = s.get("shield_face_count") or 0
            sh_on = s.get("pwr_shields")
            eff_lvl = None if sh_on is False else sh_lvl
            tall = c1.height() > 240
            # compact header (SHIELDS / ARM / SHLD) then a dedicated full-width face % strip
            strip_top = c1.top() + (24.0 if tall else 20.0)
            strip_h = 46.0 if tall else 26.0
            area = QRectF(c1.left() + 6, strip_top + strip_h + 2.0, c1.width() - 12,
                          c1.bottom() - 6.0 - (strip_top + strip_h + 2.0))
            label_w = 62.0
            R = min(area.height() / 2.0 - 4.0, area.width() / 2.0 - 8.0)
            R = max(28.0, R)
            cx, cy = area.center().x(), area.center().y()

            def face(i):
                v = sh_faces[i] if len(sh_faces) > i else sh_lvl
                return None if sh_on is False else v

            def pct(v):
                return "OFF" if sh_on is False else (f"{round(v * 100)}%" if v is not None else "—")

            # top row: SHIELDS / HULL title + every face % grouped together (bold, colored by health) + ARM + overall SHLD
            if nfaces == 1:
                top_faces = [("ALL", face(0))]
            elif nfaces == 2:
                top_faces = [("F", face(0)), ("A", face(1))]
            else:
                top_faces = [("P", face(2)), ("F", face(0)), ("A", face(1)), ("S", face(3))]
            p.setFont(f_hdr)
            title_w = QFontMetrics(f_hdr).horizontalAdvance("SHIELDS")
            p.setPen(C_MUTED)
            p.drawText(QRectF(c1.left() + 10, c1.top() + 4, title_w + 2, 20), Qt.AlignLeft | Qt.AlignVCenter,
                       "SHIELDS")
            armor_h = s.get("armor")
            f_side = QFont(MONO_FONT, 9, QFont.Bold)
            p.setFont(f_side)
            arm_txt = "ARM --" if armor_h is None else f"ARM {round(armor_h * 100)}%"
            arm_w = QFontMetrics(f_side).horizontalAdvance(arm_txt)
            sh_hdr_txt = "SHLD OFF" if sh_on is False else (f"SHLD {round(sh_lvl * 100)}%" if sh_lvl is not None else "SHLD —")
            f_sh = QFont(MONO_FONT, 10, QFont.Black)
            sh_w = QFontMetrics(f_sh).horizontalAdvance(sh_hdr_txt)
            right_x = c1.right() - 10
            p.setPen(self._level_color(eff_lvl))
            p.setFont(f_sh)
            p.drawText(QRectF(right_x - sh_w, c1.top() + 4, sh_w + 1, 20), Qt.AlignRight | Qt.AlignVCenter, sh_hdr_txt)
            arm_right = right_x - sh_w - 12
            p.setFont(f_side)
            p.setPen(QColor("#8a7a55") if armor_h is None else QColor("#ffc24a"))
            p.drawText(QRectF(arm_right - arm_w, c1.top() + 4, arm_w + 1, 20), Qt.AlignRight | Qt.AlignVCenter, arm_txt)
            # dedicated full-width face % strip: big bold numbers, colored by shield health
            grp_l = c1.left() + 8
            grp_r = c1.right() - 8
            grp_w = max(20.0, grp_r - grp_l)
            n_top = len(top_faces)
            cell_w = grp_w / n_top
            fsize = int(strip_h * 0.86)
            f_face = QFont(MONO_FONT, fsize, QFont.Black)
            widest = "ALL 100%" if nfaces == 1 else "S 100%"
            while fsize > 9 and (QFontMetrics(f_face).horizontalAdvance(widest) + 14 > cell_w
                                 or QFontMetrics(f_face).height() > strip_h):
                fsize -= 1
                f_face = QFont(MONO_FONT, fsize, QFont.Black)
            f_tag = QFont(UI_FONT, max(8, int(fsize * 0.5)), QFont.Bold)
            for k in range(1, n_top):
                sx = grp_l + k * cell_w
                p.setPen(QPen(QColor("#153a54"), 1.0))
                p.drawLine(QPointF(sx, strip_top + 6), QPointF(sx, strip_top + strip_h - 6))
            for k, (nm, v) in enumerate(top_faces):
                cell = QRectF(grp_l + k * cell_w, strip_top, cell_w, strip_h)
                txt = pct(v)
                tag_w = QFontMetrics(f_tag).horizontalAdvance(nm)
                val_w = QFontMetrics(f_face).horizontalAdvance(txt)
                x0 = cell.center().x() - (tag_w + 5 + val_w) / 2.0
                p.setFont(f_face)
                p.setPen(self._level_color(v) if v is not None else C_MUTED)
                p.drawText(QRectF(x0 + tag_w + 5, cell.top(), val_w + 3, cell.height()), Qt.AlignLeft | Qt.AlignVCenter, txt)
                p.setFont(f_tag)
                p.setPen(QColor("#7fb2d6"))
                p.drawText(QRectF(x0, cell.top() + fsize * 0.18, tag_w + 2, cell.height()), Qt.AlignLeft | Qt.AlignVCenter, nm)

            def seg_arc(radius, start_deg, span_deg, val, width, segs):
                rect = QRectF(cx - radius, cy - radius, radius * 2, radius * 2)
                p.setBrush(Qt.NoBrush)
                p.setPen(QPen(QColor("#0d2538"), width, Qt.SolidLine, Qt.FlatCap))
                p.drawArc(rect, int(start_deg * 16), int(span_deg * 16))
                if val is None or val <= 0.005:
                    return
                col = self._level_color(val)
                lit = max(1, int(round(val * segs)))
                step = span_deg / segs
                direction = 1 if span_deg >= 0 else -1
                gap_deg = min(1.6, abs(step) * 0.25)
                for i in range(lit):
                    a0 = start_deg + direction * (i * abs(step) + gap_deg)
                    sw = direction * (abs(step) - 2 * gap_deg)
                    g = QColor(col.red(), col.green(), col.blue(), 50)
                    p.setPen(QPen(g, width + 5.0, Qt.SolidLine, Qt.FlatCap))
                    p.drawArc(rect, int(a0 * 16), int(sw * 16))
                    p.setPen(QPen(col, width, Qt.SolidLine, Qt.FlatCap))
                    p.drawArc(rect, int(a0 * 16), int(sw * 16))

            ring_w = max(6.0, R * 0.13)
            # Qt angles: 0 = 3 o'clock, CCW positive. FORE top centered 90, PORT left 180, AFT bottom 270, STBD right 0.
            if nfaces == 1:
                arcs = [("SHLD", face(0), 92.0, -356.0, 32)]
            elif nfaces == 2:
                arcs = [("F", face(0), 176.0, -172.0, 16), ("A", face(1), -4.0, -172.0, 16)]
            else:
                arcs = [("F", face(0), 132.0, -84.0, 8), ("P", face(2), 222.0, -84.0, 8),
                        ("A", face(1), 312.0, -84.0, 8), ("S", face(3), 42.0, -84.0, 8)]
            for _n, v, a0, span, segs in arcs:
                seg_arc(R, a0, span, v, ring_w, segs)

            # middle concentric ARMOR ring (standby until telemetry carries armor)
            armor = s.get("armor")
            ar_w = max(3.0, R * 0.07)
            ar_r = R - ring_w / 2.0 - 4.0 - ar_w / 2.0
            arect = QRectF(cx - ar_r, cy - ar_r, ar_r * 2, ar_r * 2)
            p.setBrush(Qt.NoBrush)
            if armor is None:
                p.setPen(QPen(QColor("#6b5a36"), ar_w, Qt.DashLine, Qt.FlatCap))
                p.drawArc(arect, 90 * 16, -360 * 16)
            else:
                p.setPen(QPen(QColor("#2a2418"), ar_w, Qt.SolidLine, Qt.FlatCap))
                p.drawArc(arect, 90 * 16, -360 * 16)
                if armor > 0.005:
                    acol = QColor("#ffc24a") if armor > 0.30 else QColor("#ff5a3c")
                    g = QColor(acol.red(), acol.green(), acol.blue(), 60)
                    p.setPen(QPen(g, ar_w + 4.0, Qt.SolidLine, Qt.FlatCap))
                    p.drawArc(arect, 90 * 16, -int(round(360 * min(1.0, armor) * 16)))
                    p.setPen(QPen(acol, ar_w, Qt.SolidLine, Qt.FlatCap))
                    p.drawArc(arect, 90 * 16, -int(round(360 * min(1.0, armor) * 16)))

            # inner hull gauge
            hull = s.get("hull")
            hr = ar_r - ar_w / 2.0 - 4.0
            hcol = self._level_color(hull, hi=0.60, mid=0.30, hi_col=C_GREEN)
            hrect = QRectF(cx - hr, cy - hr, hr * 2, hr * 2)
            p.setBrush(QColor("#040b14"))
            p.setPen(QPen(QColor("#10293c"), 1.0))
            p.drawEllipse(QPointF(cx, cy), hr, hr)
            hw = max(4.0, hr * 0.16)
            ring_in = hr - hw / 2.0 - 2.0
            hrect = QRectF(cx - ring_in, cy - ring_in, ring_in * 2, ring_in * 2)
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(QColor("#0d2538"), hw, Qt.SolidLine, Qt.FlatCap))
            p.drawArc(hrect, 90 * 16, -360 * 16)
            if hull is not None and hull > 0.005:
                g = QColor(hcol.red(), hcol.green(), hcol.blue(), 55)
                p.setPen(QPen(g, hw + 4.0, Qt.SolidLine, Qt.FlatCap))
                p.drawArc(hrect, 90 * 16, -int(round(360 * min(1.0, hull) * 16)))
                p.setPen(QPen(hcol, hw, Qt.SolidLine, Qt.FlatCap))
                p.drawArc(hrect, 90 * 16, -int(round(360 * min(1.0, hull) * 16)))
            p.setFont(QFont(UI_FONT, max(7, min(14, int(hr * 0.24))), QFont.Bold))
            p.setPen(C_MUTED)
            p.drawText(QRectF(cx - hr, cy - hr * 0.62, hr * 2, hr * 0.36), Qt.AlignCenter, "HULL")
            p.setFont(QFont(MONO_FONT, max(10, min(30, int(hr * 0.46))), QFont.Bold))
            p.setPen(hcol if hull is not None else C_MUTED)
            p.drawText(QRectF(cx - hr, cy - hr * 0.26, hr * 2, hr * 0.62), Qt.AlignCenter,
                       f"{round(hull * 100)}%" if hull is not None else "—")

        if part in ("all", "nav"):
            # -- Middle: Quantum Travel + Nav / Contract
            qt = s.get("quantum") or {}
            qst = qt.get("state") or "STANDBY"
            qactive = qst not in ("OFF", "STANDBY", "—", "")
            qcol = C_CYAN if qst == "TRAVELING" else (C_AMBER if qactive else C_MUTED)
            p.setFont(f_hdr)
            p.setPen(qcol)
            p.drawText(QRectF(c2.left() + 10, c2.top() + 6, c2.width() - 20, 16), Qt.AlignLeft | Qt.AlignVCenter,
                       f"QUANTUM  ·  {qst}")
            dest = qt.get("destination") or ("STANDBY" if not qactive else "LOCKED")
            p.setFont(QFont(UI_FONT, 12, QFont.Bold))
            p.setPen(C_TEXT if qactive else C_MUTED)
            p.drawText(QRectF(c2.left() + 10, c2.top() + 23, c2.width() - 20, 20), Qt.AlignLeft | Qt.AlignVCenter,
                       f"→ {dest}" if qt.get("destination") else dest)
            eta = qt.get("eta_text") or "—"
            dist = qt.get("distance_text") or "—"
            p.setFont(QFont(MONO_FONT, 9, QFont.Bold))
            p.setPen(C_CYAN if qactive else C_MUTED)
            p.drawText(QRectF(c2.left() + 10, c2.top() + 44, c2.width() - 20, 16), Qt.AlignLeft | Qt.AlignVCenter,
                       f"ETA {eta}   ·   DIST {dist}")
            sp, cal = qt.get("spool"), qt.get("calibration")
            qprog = cal if (qst == "ALIGNING" and cal is not None) else (
                sp if sp is not None else (1.0 if qst == "TRAVELING" else 0.0))
            qbar = QRectF(c2.left() + 10, c2.top() + 64, c2.width() - 20, 8)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor("#0a2033"))
            p.drawRect(qbar)
            if qprog and qprog > 0:
                p.setBrush(C_CYAN if qst == "TRAVELING" else C_AMBER)
                p.drawRect(QRectF(qbar.left(), qbar.top(), qbar.width() * min(1.0, qprog), qbar.height()))
            div_y = c2.top() + 80.0
            p.setPen(QPen(QColor("#13334b"), 1.0))
            p.drawLine(QPointF(c2.left() + 10, div_y), QPointF(c2.right() - 10, div_y))
            loc = s.get("location") or {}
            ct = s.get("contract") or {}
            p.setFont(QFont(UI_FONT, 10, QFont.Bold))
            p.setPen(C_TEXT if loc.get("breadcrumb") else C_MUTED)
            p.drawText(QRectF(c2.left() + 10, div_y + 5, c2.width() - (96 if loc.get("armistice") else 20), 18),
                       Qt.AlignLeft | Qt.AlignVCenter, loc.get("breadcrumb") or "NO LOCATION")
            if loc.get("armistice"):
                ar = QRectF(c2.right() - 84, div_y + 5, 74, 17)
                p.fillPath(chamfer_path(ar, 3.0), QColor("#0b3a28"))
                p.setPen(QPen(C_GREEN, 1.0))
                p.setBrush(Qt.NoBrush)
                p.drawPath(chamfer_path(ar, 3.0))
                p.setFont(QFont(MONO_FONT, 7, QFont.Bold))
                p.setPen(C_GREEN)
                p.drawText(ar, Qt.AlignCenter, "ARMISTICE")
            # Environment strip (replaces the tracked-mission rows): TEMP · RAD · ATMO · GRAVITY
            env = s.get("env") or {}
            et, rd, br, gv = (env.get("external_temperature"), env.get("ambient_radiation_rate"),
                             env.get("breathable"), env.get("gravity"))
            top = div_y + 27.0
            bot = c2.bottom() - 6.0
            cells = [
                ("EXT TEMP", "—" if et is None else f"{et:.1f} °C",
                 C_MUTED if et is None else (C_CYAN if -10 <= et <= 40 else C_AMBER)),
                ("RADIATION", "—" if rd is None else f"{rd:.1f} RAD/S",
                 C_MUTED if rd is None else (C_RED if rd >= 50 else C_AMBER if rd >= 10 else C_GREEN)),
                ("ATMO", "—" if br is None else ("BREATHABLE" if br else "NO O2"),
                 C_MUTED if br is None else (C_GREEN if br else C_RED)),
                ("GRAVITY", "—" if gv is None else f"{gv:.2f} G", C_MUTED if gv is None else C_CYAN),
            ]
            x0, gap = c2.left() + 8.0, 5.0
            cw_ = (c2.width() - 16.0 - gap * 3) / 4.0
            for i, (lb, val, col) in enumerate(cells):
                cr = QRectF(x0 + i * (cw_ + gap), top, cw_, max(20.0, bot - top))
                p.fillPath(chamfer_path(cr, 4.0), QColor("#06121f"))
                p.setPen(QPen(QColor("#14354d"), 1.0))
                p.setBrush(Qt.NoBrush)
                p.drawPath(chamfer_path(cr, 4.0))
                p.setFont(QFont(UI_FONT, 7, QFont.Bold))
                p.setPen(QColor("#7fa8c6"))
                p.drawText(cr.adjusted(4, 2, -4, -cr.height() * 0.5), Qt.AlignHCenter | Qt.AlignTop, lb)
                size = 13
                while size > 8 and QFontMetrics(QFont(MONO_FONT, size, QFont.Bold)).horizontalAdvance(val) > cr.width() - 8:
                    size -= 1
                p.setFont(QFont(MONO_FONT, size, QFont.Bold))
                p.setPen(col)
                p.drawText(cr.adjusted(4, cr.height() * 0.36, -4, -2), Qt.AlignHCenter | Qt.AlignVCenter, val)

        if part in ("all", "fuel"):
            # -- Right: vertical segmented columns BOOST / H2 / QT / WALL
            bpct = s.get("boost_pct")
            h2 = s.get("h2_frac")
            qtf = s.get("qt_frac")
            wall = s.get("wall") or {}
            w_pct = wall.get("pct", 0) or 0
            cols = [
                ("BOOST", None if bpct is None else bpct / 100.0, f"{bpct}%" if bpct is not None else "—",
                 QColor(s.get("boost_col", "#28e0ff")), None),
                ("H2", h2, f"{round(h2 * 100)}%" if h2 is not None else "—",
                 self._level_color(h2, hi=0.35, mid=0.15, hi_col=C_CYAN), None),
                ("QT", qtf, f"{round(qtf * 100)}%" if qtf is not None else "—",
                 self._level_color(qtf, hi=0.35, mid=0.15, hi_col=C_CYAN), None),
                ("WALL", w_pct / 100.0, f"{round(w_pct)}%" if w_pct else "—",
                 C_RED if wall.get("warn") else C_CYAN, (s.get("wall_warn", 90) or 90) / 100.0),
            ]
            n = len(cols)
            cgap = 8.0
            colw = (c3.width() - 20 - cgap * (n - 1)) / n
            top_lbl = c3.top() + 6
            val_y = top_lbl + 15
            bar_top = val_y + (26 if c3.height() > 240 else 20)
            note_h = 14.0
            bar_bot = c3.bottom() - 8 - note_h - 15
            for i, (nm, frac, vtxt, col, thr) in enumerate(cols):
                x = c3.left() + 10 + i * (colw + cgap)
                f_n = QFont(UI_FONT, 9, QFont.Bold)
                f_n.setLetterSpacing(QFont.AbsoluteSpacing, 1.2)
                p.setFont(f_n)
                p.setPen(C_MUTED)
                p.drawText(QRectF(x, top_lbl, colw, 14), Qt.AlignCenter, nm)
                p.setFont(QFont(MONO_FONT, 16 if c3.height() > 240 else 12, QFont.Bold))
                p.setPen(col if frac is not None else C_MUTED)
                p.drawText(QRectF(x, val_y, colw, 22), Qt.AlignCenter, vtxt)
                bw = min(colw * 0.62, 56.0 if c3.height() > 240 else 40.0)
                bar = QRectF(x + (colw - bw) / 2.0, bar_top, bw, max(20.0, bar_bot - bar_top))
                p.setPen(QPen(QColor("#153852"), 1.0))
                p.setBrush(QColor("#040b14"))
                p.drawRect(bar)
                segs = 14
                sgap = 2.0
                seg_h = (bar.height() - sgap * (segs + 1)) / segs
                lit = 0 if frac is None else int(round(max(0.0, min(1.0, frac)) * segs))
                p.setPen(Qt.NoPen)
                for k in range(segs):
                    sy = bar.bottom() - sgap - (k + 1) * seg_h - k * sgap
                    p.setBrush(col if k < lit else QColor("#0d2236"))
                    p.drawRect(QRectF(bar.left() + 3, sy, bar.width() - 6, max(1.5, seg_h)))
                if thr is not None:
                    ty = bar.bottom() - bar.height() * max(0.0, min(1.0, thr))
                    p.setPen(QPen(C_AMBER, 2.0))
                    p.drawLine(QPointF(bar.left() - 5, ty), QPointF(bar.right() + 5, ty))
                p.setFont(QFont(MONO_FONT, 7, QFont.Bold))
                p.setPen(C_MUTED)
                note = ""
                if nm == "WALL":
                    mx = wall.get("max_num")
                    note = f"MAX {round(mx)}" if mx else "NOT SET"
                p.drawText(QRectF(x, bar.bottom() + 3, colw, note_h), Qt.AlignCenter, note)

        p.end()


class WeaponRack(QWidget):
    """Multi-column weapon rack readout from WeaponsFrame.weapons."""

    def __init__(self, parent=None, compact: bool = False):
        super().__init__(parent)
        self.setFocusPolicy(Qt.NoFocus)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.data: dict = {}
        self.compact = compact

    def set_data(self, d: dict):
        changed = (d or {}).get("weapons") != (self.data or {}).get("weapons")
        self.data = d or {}
        if changed and getattr(self, "compact", False):
            self.updateGeometry()
        self.update()

    def sizeHint(self):
        if getattr(self, "compact", False):
            n = len(self.data.get("weapons") or [])
            cols = 2 if n <= 8 else 3
            rows = max(1, (n + cols - 1) // cols) if n else 1
            return QSize(400, int(rows * 30 + (rows - 1) * 4))
        return super().sizeHint()

    def minimumSizeHint(self):
        if getattr(self, "compact", False):
            return QSize(200, 30)
        return super().minimumSizeHint()

    @staticmethod
    def _pretty(name: str) -> str:
        return name.replace("_", " ").strip()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        w, h = self.width(), self.height()
        rack = self.data.get("weapons") or []
        if not rack:
            p.setFont(QFont(UI_FONT, 11, QFont.Bold))
            p.setPen(C_MUTED)
            p.drawText(self.rect(), Qt.AlignCenter, "NO WEAPONS DATA")
            p.end()
            return
        compact = getattr(self, "compact", False)
        cols = (2 if len(rack) <= 12 else 3) if compact else (2 if len(rack) <= 8 else 3)
        rows = (len(rack) + cols - 1) // cols
        gap = 4.0 if compact else 6.0
        cw = (w - gap * (cols - 1)) / cols
        if compact:
            # top-aligned rows; shrink row height only when many guns need the space
            rh = max(18.0, min(34.0, (h - gap * (rows - 1)) / max(1, rows)))
        else:
            rh = min(58.0, (h - gap * (rows - 1)) / max(1, rows))
        for i, wp in enumerate(rack):
            c, r = (i % cols, i // cols) if compact else (i // rows, i % rows)
            rr = QRectF(c * (cw + gap), r * (rh + gap), cw, rh)
            in_p = wp.get("in_preset")
            p.fillPath(chamfer_path(rr, 5.0), QColor("#0a2236") if in_p else QColor("#06111e"))
            p.setPen(QPen(C_CYAN if in_p else QColor("#153a54"), 1.4 if in_p else 1.0))
            p.setBrush(Qt.NoBrush)
            p.drawPath(chamfer_path(rr, 5.0))
            led_w = 40.0 if compact else max(52.0, min(76.0, rr.height() * 1.4))
            p.setFont(QFont(UI_FONT, max(8, min(10, int(rr.height() * 0.36))) if compact
                            else max(10, min(15, int(rr.height() * 0.30))), QFont.Bold))
            p.setPen(C_TEXT if in_p else QColor("#8aa6c0"))
            name_r = rr.adjusted(7 if compact else 10, 0, -(led_w * 2 + (10 if compact else 18)), 0)
            fm = p.fontMetrics()
            p.drawText(name_r, Qt.AlignLeft | Qt.AlignVCenter,
                       fm.elidedText(self._pretty(wp.get("name", "")), Qt.ElideMiddle if compact else Qt.ElideRight,
                                     int(name_r.width())))
            # Flat cockpit status LEDs (dot + text), deliberately NOT button-like: no frame, no fill, no border
            for j, (txt, on, col_on) in enumerate((("PWR", wp.get("powered"), C_CYAN), ("RDY", wp.get("ready"), C_GREEN))):
                lr = QRectF(rr.right() - (2 - j) * led_w - (3 if compact else 6), rr.top(), led_w, rr.height())
                dot = max(5.0, min(9.0, rr.height() * 0.26))
                cx = lr.left() + dot / 2.0 + 1.0
                cy = lr.center().y()
                p.setPen(Qt.NoPen)
                if on:
                    p.setBrush(QColor(col_on.red(), col_on.green(), col_on.blue(), 55))   # soft glow halo
                    p.drawEllipse(QPointF(cx, cy), dot * 0.95, dot * 0.95)
                    p.setBrush(col_on)
                    p.drawEllipse(QPointF(cx, cy), dot / 2.0, dot / 2.0)
                    tc = QColor(col_on.red(), col_on.green(), col_on.blue(), 235)
                else:
                    p.setBrush(QColor("#0e2336"))
                    p.setPen(QPen(QColor("#2a4a64"), 1.0))
                    p.drawEllipse(QPointF(cx, cy), dot / 2.0, dot / 2.0)
                    p.setPen(Qt.NoPen)
                    tc = QColor("#4a6a84")
                p.setFont(QFont(MONO_FONT, max(7, min(9, int(rr.height() * 0.32))) if compact
                                else max(8, min(12, int(rr.height() * 0.22))), QFont.Bold))
                p.setPen(tc)
                p.drawText(QRectF(cx + dot / 2.0 + 3.0, lr.top(), lr.right() - (cx + dot / 2.0 + 3.0), lr.height()),
                           Qt.AlignLeft | Qt.AlignVCenter, txt)
        p.end()


class SegGauge(QWidget):
    """Large labelled segmented gauge (pilot vitals)."""

    def __init__(self, label: str, col: QColor = C_CYAN, segments: int = 20, parent=None):
        super().__init__(parent)
        self.label, self.col, self.segments = label, col, segments
        self.frac = None
        self.value_txt = "—"
        self.warn_below = None
        self.setFocusPolicy(Qt.NoFocus)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setMinimumHeight(52)

    def set(self, frac, value_txt):
        self.frac, self.value_txt = frac, value_txt
        self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        r = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        p.fillPath(chamfer_path(r, 7.0), QColor("#06111e"))
        p.setPen(QPen(QColor("#153a54"), 1.1))
        p.setBrush(Qt.NoBrush)
        p.drawPath(chamfer_path(r, 7.0))
        col = self.col
        if self.frac is not None:
            if self.frac < 0.15:
                col = C_RED
            elif self.frac < 0.35:
                col = C_AMBER
        f_l = QFont(UI_FONT, 11, QFont.Bold)
        f_l.setLetterSpacing(QFont.AbsoluteSpacing, 2.0)
        p.setFont(f_l)
        p.setPen(C_MUTED)
        p.drawText(QRectF(r.left() + 12, r.top() + 4, r.width() * 0.6, 22), Qt.AlignLeft | Qt.AlignVCenter, self.label)
        p.setFont(QFont(MONO_FONT, 18, QFont.Bold))
        p.setPen(col if self.frac is not None else C_MUTED)
        p.drawText(QRectF(r.left() + r.width() * 0.4, r.top() + 2, r.width() * 0.6 - 12, 26),
                   Qt.AlignRight | Qt.AlignVCenter, self.value_txt)
        bar = QRectF(r.left() + 12, r.top() + 32, r.width() - 24, max(10.0, r.bottom() - (r.top() + 32) - 9))
        p.setPen(QPen(QColor("#153852"), 1.0))
        p.setBrush(QColor("#040b14"))
        p.drawRect(bar)
        gap = 3.0
        seg_w = (bar.width() - gap * (self.segments + 1)) / self.segments
        lit = 0 if self.frac is None else int(round(max(0.0, min(1.0, self.frac)) * self.segments))
        if self.frac is not None and self.frac > 0 and lit == 0:
            lit = 1
        p.setPen(Qt.NoPen)
        for i in range(self.segments):
            sx = bar.left() + gap + i * (seg_w + gap)
            p.setBrush(col if i < lit else QColor("#0d2236"))
            p.drawRect(QRectF(sx, bar.top() + 3, max(2.0, seg_w), bar.height() - 6))
        p.end()


class StatTile(QWidget):
    """Small labelled readout tile (body temp, heart rate, environment cards)."""

    def __init__(self, label: str, parent=None):
        super().__init__(parent)
        self.label = label
        self.value = "—"
        self.col = C_CYAN
        self.sub = ""
        self.setFocusPolicy(Qt.NoFocus)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

    def set(self, value, col=None, sub=""):
        self.value, self.sub = value, sub
        self.col = col or C_CYAN
        self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        r = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        p.fillPath(chamfer_path(r, 7.0), QColor("#06111e"))
        p.setPen(QPen(QColor("#153a54"), 1.1))
        p.setBrush(Qt.NoBrush)
        p.drawPath(chamfer_path(r, 7.0))
        f_l = QFont(UI_FONT, 9, QFont.Bold)
        f_l.setLetterSpacing(QFont.AbsoluteSpacing, 1.6)
        p.setFont(f_l)
        p.setPen(C_MUTED)
        p.drawText(r.adjusted(10, 5, -8, 0), Qt.AlignLeft | Qt.AlignTop, self.label)
        size = max(12, int(r.height() * 0.30))
        avail = r.width() - 20
        while size > 9:
            fm = QFontMetrics(QFont(MONO_FONT, size, QFont.Bold))
            if fm.horizontalAdvance(self.value) <= avail:
                break
            size -= 1
        p.setFont(QFont(MONO_FONT, size, QFont.Bold))
        p.setPen(self.col if self.value != "—" else C_MUTED)
        p.drawText(r.adjusted(10, 18, -8, -4), Qt.AlignLeft | Qt.AlignVCenter, self.value)
        if self.sub:
            p.setFont(QFont(MONO_FONT, 8, QFont.Bold))
            p.setPen(C_MUTED)
            p.drawText(r.adjusted(8, 5, -10, -5), Qt.AlignRight | Qt.AlignBottom, self.sub)
        p.end()


class AtmoBanner(QWidget):
    """Giant breathable / no-atmosphere status banner."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.state = None
        self.sub = ""
        self.setFocusPolicy(Qt.NoFocus)
        self.setFixedHeight(84)

    def set(self, state, sub=""):
        self.state, self.sub = state, sub
        self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        r = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        if self.state is True:
            bg, bd, fg, txt = QColor("#06281b"), C_GREEN, QColor("#8dffc6"), "BREATHABLE ATMOSPHERE"
        elif self.state is False:
            bg, bd, fg, txt = QColor("#3a0a12"), C_RED, QColor("#ffb3ba"), "NO ATMO — HELMET REQ"
        else:
            bg, bd, fg, txt = QColor("#06111e"), QColor("#153a54"), C_MUTED, "ATMOSPHERE — NO DATA"
        p.fillPath(chamfer_path(r, 10.0), bg)
        p.setPen(QPen(bd, 2.2))
        p.setBrush(Qt.NoBrush)
        p.drawPath(chamfer_path(r, 10.0))
        f = QFont(UI_FONT, 26, QFont.Black)
        f.setLetterSpacing(QFont.AbsoluteSpacing, 3.0)
        p.setFont(f)
        p.setPen(fg)
        p.drawText(r.adjusted(0, 4, 0, -18 if self.sub else 0), Qt.AlignCenter, txt)
        if self.sub:
            p.setFont(QFont(MONO_FONT, 9, QFont.Bold))
            p.setPen(C_MUTED if self.state is None else fg)
            p.drawText(r.adjusted(0, 0, 0, -6), Qt.AlignHCenter | Qt.AlignBottom, self.sub)
        p.end()

class EmoteDialog(QWidget):
    """Touch emote picker for the FPS view. Never activates, so Star Citizen keeps keyboard focus."""

    def __init__(self, dash):
        flags = Qt.Tool | Qt.FramelessWindowHint | Qt.WindowDoesNotAcceptFocus | Qt.WindowStaysOnTopHint
        super().__init__(None, flags)
        self.dash = dash
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WA_AcceptTouchEvents, True)
        self.setFocusPolicy(Qt.NoFocus)
        self.setObjectName("emoteDlg")
        self.setStyleSheet(
            "#emoteDlg{background:#04080f;border:2px solid #28e0ff}"
            "QLabel{color:#28e0ff;font-weight:800;letter-spacing:2px}"
            "QPushButton{background:#071929;color:#dff6ff;border:1px solid #1b5c7d;font-weight:700}"
            "QPushButton:pressed{background:#0d3a52;color:#28e0ff}")
        v = QVBoxLayout(self)
        v.setContentsMargins(14, 10, 14, 12)
        v.setSpacing(6)
        head = QHBoxLayout()
        title = QLabel("EMOTES")
        title.setFocusPolicy(Qt.NoFocus)
        close = QPushButton("CLOSE")
        close.setFocusPolicy(Qt.NoFocus)
        close.setFixedSize(150, 46)
        close.clicked.connect(self.hide)
        head.addWidget(title, 1)
        head.addWidget(close, 0)
        v.addLayout(head)
        self.buttons = {}
        for group, items in dm.EMOTE_GROUPS:
            g = QLabel(group)
            g.setFocusPolicy(Qt.NoFocus)
            v.addWidget(g)
            grid = QGridLayout()
            grid.setSpacing(6)
            cols = 10
            for i, (cmd, label) in enumerate(items):
                b = QPushButton(label)
                b.setFocusPolicy(Qt.NoFocus)
                b.setMinimumHeight(62)
                b.clicked.connect(lambda _=False, c=cmd: self.pick(c))
                self.buttons[cmd] = b
                grid.addWidget(b, i // cols, i % cols)
            v.addLayout(grid, 1)

    def pick(self, cmd: str):
        self.dash.send({"type": "emote", "cmd": cmd})
        self.hide()

    def open_for(self):
        x, y, w, h = self.dash.geometry().getRect()
        dw, dh = min(1800, w - 40), min(620, h - 40)
        self.setGeometry(x + (w - dw) // 2, y + (h - dh) // 2, dw, dh)
        self.show()
        self.raise_()
        self.harden()

    def harden(self):
        if os.name != "nt":
            return
        try:
            import ctypes
            u = ctypes.windll.user32
            hwnd = int(self.winId())
            get = getattr(u, "GetWindowLongPtrW", u.GetWindowLongW)
            setl = getattr(u, "SetWindowLongPtrW", u.SetWindowLongW)
            get.restype = ctypes.c_ssize_t
            setl.argtypes = (ctypes.c_void_p, ctypes.c_int, ctypes.c_ssize_t)
            ex = get(ctypes.c_void_p(hwnd), GWL_EXSTYLE)
            setl(ctypes.c_void_p(hwnd), GWL_EXSTYLE, ex | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW)
        except Exception:
            pass

    def nativeEvent(self, eventType, message):
        if os.name == "nt" and bytes(eventType) == b"windows_generic_MSG":
            try:
                import ctypes.wintypes
                msg = ctypes.wintypes.MSG.from_address(int(message))
                r = activate_reply(msg.message)
                if r[0]:
                    return r
            except Exception:
                pass
        return False, 0


class NativeDash(QWidget):
    def __init__(self, client: BridgeClient | None, geom=(0, 1440, 2560, 720), topmost=True, probe=False):
        super().__init__(None)
        self.client, self.geom, self.topmost = client, geom, topmost
        self.m = dm.Model()
        self.prefs = load_prefs()
        self.dirty, self.flash_on, self._scale_h = True, True, 0
        self.fit = 1.0
        self.geom_fixes = 0
        self.mp_busy_until = 0.0
        self.hwnd = 0
        url = getattr(client, "url", "") or "ws://127.0.0.1:8765/ws"
        self.api_base = url.replace("wss://", "https://").replace("ws://", "http://")
        if self.api_base.endswith("/ws"):
            self.api_base = self.api_base[:-3]
        self._quit_armed = False
        self._jettison_armed = False
        self.view_override = None
        self._last_loco = None
        flags = Qt.Tool | Qt.FramelessWindowHint | Qt.WindowDoesNotAcceptFocus
        if topmost:
            flags |= Qt.WindowStaysOnTopHint
        self.setWindowFlags(flags)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WA_AcceptTouchEvents, True)
        self.setFocusPolicy(Qt.NoFocus)
        self.setWindowTitle(TITLE)
        icon = HERE / "web" / "apex-a-512.png"
        if icon.exists():
            self.setWindowIcon(QIcon(str(icon)))
        self.setObjectName("root")
        self._build()
        self.layout().setSizeConstraint(self.layout().SizeConstraint.SetNoConstraint)
        self.lock_size()
        if client:
            client.message.connect(self.on_message)
            client.link.connect(self.on_link)
        if probe:
            return
        t = QTimer(self)
        t.timeout.connect(self._tick)
        t.start(100)
        f = QTimer(self)
        f.timeout.connect(self._flash)
        f.start(500)
        # Lightweight 12 FPS animation timer for holographic power conduits (only paints when visible)
        a = QTimer(self)
        a.timeout.connect(self.shipMfd.tick_anim)
        a.start(85)

    # ------------------------------------------------------------------ build
    def _build(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(8, 5, 8, 6)
        root.setSpacing(5)

        # ---- Top MFD Header Strip
        self.hdrw = MfdPanel(cut=7.0)
        self.hdrw.setFixedHeight(44)
        hdr = QHBoxLayout(self.hdrw)
        hdr.setContentsMargins(12, 4, 12, 4)
        hdr.setSpacing(10)
        self.logo = lab()
        self.logo_pm = QPixmap(str(HERE / "web" / "apex-a-180.png"))
        self.logo.mouseDoubleClickEvent = lambda e: self.quit_all()
        self.ship = lab("APEX DYNAMICS  //  NO SHIP", "ship")
        self.opl = lab(dm.DASH, "op")
        self.mml = lab(dm.DASH, "op")
        self.modeBtn = Btn("MODE: FLIGHT", cut=5.0)
        self.modeBtn.setObjectName("modeBtn")
        self.modeBtn.setFixedHeight(30)
        self.modeBtn.clicked.connect(self.toggle_mode)
        self.telemStrip = lab("", "tstrip")
        self.telemStrip.setTextFormat(Qt.RichText)
        self.telemStrip.setAlignment(Qt.AlignCenter)
        self.modeSel = {}
        self.modeSelBox = QWidget()
        msl = QHBoxLayout(self.modeSelBox)
        msl.setContentsMargins(0, 0, 0, 0)
        msl.setSpacing(4)
        for mk in ("FLIGHT", "MINING", "FPS"):
            b = Btn(mk, cut=5.0)
            b.setObjectName("modeBtn")
            b.setFixedSize(72, 30)
            b.clicked.connect(lambda _=False, k=mk: self.set_view_mode(k))
            self.modeSel[mk] = b
            msl.addWidget(b)
        self.statusl = lab("connecting…", "status")
        self.cfgBtn = Btn("CONFIG", cut=5.0)
        self.cfgBtn.setObjectName("cfgBtn")
        self.cfgBtn.setFixedSize(90, 30)
        self.cfgBtn.clicked.connect(self.toggle_config)
        self.mute = Btn("BETTY", "on", cut=5.0)
        self.mute.setObjectName("mute")
        self.mute.setFixedSize(88, 30)
        self.mute.clicked.connect(lambda: self.send({"type": "apex", "cmd": "mute", "on": not self.m.APEX.get("muted")}))
        self.quitBtn = Btn("QUIT", cut=5.0)
        self.quitBtn.setObjectName("quitBtn")
        self.quitBtn.setFixedSize(92, 30)
        self.quitBtn.clicked.connect(self.on_quit_click)
        self._quit_timer = QTimer(self)
        self._quit_timer.setSingleShot(True)
        self._quit_timer.timeout.connect(self._reset_quit)

        for w in (self.logo, self.ship, self.opl, self.mml, self.modeBtn, self.modeSelBox):
            hdr.addWidget(w, 0)
        self.modeBtn.hide()
        hdr.addWidget(self.telemStrip, 1)
        hdr.addWidget(self.statusl, 0)
        hdr.addWidget(self.cfgBtn, 0)
        hdr.addWidget(self.mute, 0)
        hdr.addWidget(self.quitBtn, 0)
        root.addWidget(self.hdrw, 0)

        # No-telemetry warning banner (hidden when live)
        self.nt = lab("NO GAME TELEMETRY — check Settings > FOIP > Game Telemetry"
                      "   <span style='color:#ff9aa1;font-weight:600'>buttons still work · set FLIGHT / MINING "
                      "with the MODE button</span>", "nt")
        self.nt.setAlignment(Qt.AlignCenter)
        root.addWidget(self.nt, 0)

        # ---- Main 3-Column MFD Body: 24% Left Power | 50% Center Ship Holoviewer | 26% Right Button/Light Bank
        body = QHBoxLayout()
        body.setSpacing(8)
        for col, stretch in ((self._left(), 24), (self._middle(), 50), (self._right(), 26)):
            col.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
            body.addWidget(col, stretch)
        root.addLayout(body, 1)

        self.config = ConfigPanel(self)
        self.presetPanel = PowerPresetPanel(self)
        self.keypad = Keypad(self, lambda v: self.send({"type": "apex", "cmd": "wall_manual", "value": v}))
        self.toastl = lab("", "toast")
        self.toastl.setParent(self)
        self.toastl.hide()
        self.toast_t = QTimer(self)
        self.toast_t.setSingleShot(True)
        self.toast_t.timeout.connect(self.toastl.hide)

    def _panel(self, title: str = ""):
        p = MfdPanel(title, cut=11.0)
        v = QVBoxLayout(p)
        v.setContentsMargins(12, 10, 12, 10)
        v.setSpacing(6)
        if title:
            v.addWidget(lab(title, "h3"), 0)
        return p, v

    # ---- LEFT COLUMN: Tall, Narrow Power Distribution Columns (anti-fat-finger!)
    def _left(self):
        p, v = self._panel()
        self.leftPanel = p
        self.powerWrap = QWidget()
        v.addWidget(self.powerWrap, 1)
        v = QVBoxLayout(self.powerWrap)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(6)
        v.addWidget(lab("POWER DISTRIBUTION", "h3"), 0)
        # Power Level Presets: [ SET ] [ 1 ] [ 2 ] [ 3 ] (per-ship, power_presets.json)
        self.presets = pp.PowerPresets()
        self.recall = PowerRecallRunner(self._preset_send, self)
        self.active_preset = None
        self._preset_ship = None
        pr = QHBoxLayout()
        pr.setSpacing(8)
        self.presetSetBtn = Btn("SET", cut=6.0)
        self.presetSetBtn.setObjectName("pbtn")
        self.presetSetBtn.setFixedHeight(76)
        self.presetSetBtn.setStyleSheet("#pbtn{font-size:%dpx;}" % max(16, int(720 * 0.036)))
        self.presetSetBtn.clicked.connect(self.open_preset_panel)
        pr.addWidget(self.presetSetBtn, 1)
        self.presetBtns = {}
        for n in pp.SLOTS:
            b = PresetSlotBtn(n)
            b.setObjectName("pbtn")
            b.setFixedHeight(76)
            b.setStyleSheet("#pbtn{font-size:%dpx;}" % max(16, int(720 * 0.036)))
            b.clicked.connect(lambda _=False, n=n: self.recall_preset(n))
            self.presetBtns[n] = b
            pr.addWidget(b, 1)
        v.addLayout(pr, 0)
        pw = QHBoxLayout()
        pw.setSpacing(10)
        self.pb = {}
        for s, title, field in dm.SYS:
            col = QVBoxLayout()
            col.setSpacing(8)
            short_title = {"weapons": "WPN", "engines": "ENG", "shields": "SHLD"}[s]
            for suf, txt in (("_max", "MAX"), ("_up", "▲ INC"), ("_down", "▼ DEC"), ("_min", "MIN")):
                b = TwoLineBtn(txt, short_title, cut=8.0) if suf == "_max" else Btn(txt, cut=8.0)
                b.setObjectName("pbtn")
                b.setMinimumHeight(60)
                b.clicked.connect(lambda _=False, k=f"power_{s}{suf}": self.press(k))
                col.addWidget(b, 1)
            b = TwoLineBtn("ON / OFF", short_title, led=True, cut=8.0)
            b.setObjectName("pbtn")
            b.setMinimumHeight(64)
            b.clicked.connect(lambda _=False, s=s, f=field: self.press(self.m.power_bind(f"power_{s}", self.m.power(f))))
            self.pb[s] = b
            col.addWidget(b, 1)
            pw.addLayout(col, 1)
        v.addLayout(pw, 1)

        r = QHBoxLayout()
        r.setSpacing(10)
        self.pb_all = Btn("MAX POWER", led=True, cut=8.0)
        self.pb_all.setObjectName("pbtn")
        self.pb_all.setMinimumHeight(62)
        self.pb_all.clicked.connect(lambda: self.press(self.m.power_bind("power_all", self.m.power("powerplants"))))
        rs = Btn("RESET PIPS", cut=8.0)
        rs.setObjectName("pbtn")
        rs.setMinimumHeight(62)
        rs.clicked.connect(lambda: self.press("power_reset"))
        r.addWidget(self.pb_all, 1)
        r.addWidget(rs, 1)
        v.addLayout(r, 0)
        self.fpsLeft = self._fps_left()
        p.layout().addWidget(self.fpsLeft, 1)
        self.fpsLeft.hide()
        return p

    def _fps_left(self):
        box = QWidget()
        v = QVBoxLayout(box)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(7)
        v.addWidget(lab("PILOT VITALS", "h3"), 0)
        self.vitals = {}
        for key, label, col in (("health", "HEALTH", C_GREEN), ("oxygen", "OXYGEN", C_CYAN),
                                ("hunger", "HUNGER", C_AMBER), ("thirst", "THIRST", C_CYAN)):
            g = SegGauge(label, col)
            self.vitals[key] = g
            v.addWidget(g, 3)
        row = QHBoxLayout()
        row.setSpacing(7)
        self.vitalTiles = {}
        for key, label in (("body_temperature", "BODY TEMP"), ("heart_rate", "HEART RATE"), ("intoxication", "INTOXICATION")):
            t = StatTile(label)
            self.vitalTiles[key] = t
            row.addWidget(t, 1)
        v.addLayout(row, 2)
        return box

    # ---- CENTER COLUMN: Holographic Ship MFD Centerpiece (or Ping Signature Scanner in Mining Mode)
    def _middle(self):
        p, v = self._panel()
        self.flightWrap = QWidget()
        fw = QVBoxLayout(self.flightWrap)
        fw.setContentsMargins(0, 0, 0, 0)
        fw.setSpacing(6)

        # Flight deck: compass tape (kept) -> larger caution bank -> WPN/FC, with a speed/alt ribbon
        self.compass = CompassStrip()
        fw.addWidget(self.compass, 0)

        # Row 2: slim 1x10 caution & systems strip
        ch = QHBoxLayout()
        ch.addWidget(lab("CAUTION & SYSTEMS BANK", "h3"))
        ch.addStretch(1)
        self.ifcsPills = {}
        for key in ("atmo", "grav", "wind"):
            pl = IfcsPill(key)
            self.ifcsPills[key] = pl
            ch.addWidget(pl, 0)
        ch.addSpacing(4)
        fw.addLayout(ch)
        ag = QGridLayout()
        ag.setSpacing(5)
        self.annCenter = {}
        for idx, (k, t) in enumerate(dm.ANN):
            lamp = AnnLamp(t, compact=True)
            lamp.setFixedHeight(30)          # one slim 1x10 warning strip
            self.annCenter[k] = lamp
            ag.addWidget(lamp, 0, idx)
        fw.addLayout(ag, 0)

        # Row 3: large, bright flight telemetry ribbon (SPEED / MODE / ALT / RAD ALT / G / VSI)
        self.ribbon = FlightRibbon()
        fw.addWidget(self.ribbon, 0)

        # Row 4: "U" layout — left tall shield/armor/hull dial, center stack (compact WPN/FC + FC buttons,
        # quantum/location card at bottom), right tall BOOST/H2/QT/WALL columns
        u = QHBoxLayout()
        u.setSpacing(8)
        self.bottomCards = BottomCards(part="shields")
        self.shieldLeg = self.bottomCards
        u.addWidget(self.shieldLeg, 28)

        stack = QVBoxLayout()
        stack.setSpacing(6)
        self.wpnPanel = QFrame()
        self.wpnPanel.setObjectName("wpnp")
        self.wpnPanel.setStyleSheet("#wpnp{background:#050e19;border:1px solid #1b5c7d;}")
        wv = QVBoxLayout(self.wpnPanel)
        wv.setContentsMargins(8, 4, 8, 6)
        wv.setSpacing(4)
        wh = QHBoxLayout()
        wh.setSpacing(6)
        wh.addWidget(lab("WPN / FC", "h3"))
        self.wpnPreset = lab("PRESET —", "wpnpreset")
        wh.addStretch(1)
        # Weapon group / preset cycling: real touch buttons flanking the live preset name
        self.wpnPrevBtn = Btn("◀", cut=5.0)
        self.wpnNextBtn = Btn("▶", cut=5.0)
        for b, bind in ((self.wpnPrevBtn, "weapon_group_prev"), (self.wpnNextBtn, "weapon_group_next")):
            b.setObjectName("wpncycle")
            b.setFixedSize(46, 30)
            b.setStyleSheet("#wpncycle{font-size:16px;}")
            b.setToolTip("Previous weapon group / preset" if bind == "weapon_group_prev"
                         else "Next weapon group / preset")
            b.clicked.connect(lambda _=False, k=bind: self.press_weapon_group(k))
        wh.addWidget(self.wpnPrevBtn, 0)
        wh.addWidget(self.wpnPreset, 0)
        wh.addWidget(self.wpnNextBtn, 0)
        wv.addLayout(wh)
        self.weaponRack = WeaponRack(compact=True)
        wv.addWidget(self.weaponRack, 1)      # list area absorbs the spare height
        fcrow = QHBoxLayout()
        fcrow.setSpacing(6)
        self.fcChips = {}
        for cid, label, act in (("gimbal", "GIMBAL", "v_weapon_gimbals_state_toggle"),
                                ("stagger", "STAGGER", "v_weapon_staggered_fire_toggle"),
                                ("piptype", "LAG/LEAD PIP", "v_weapon_pip_toggle_lead_lag"),
                                ("precision", "PRECISION", "v_weapon_pip_prec_line_toggle")):
            b = Btn(label, led=True, cut=5.0)
            b.setObjectName("fcchip")
            b.setFixedHeight(42)
            b.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            b.clicked.connect(lambda _=False, a=act: self.action(a))
            self.fcChips[cid] = b
            fcrow.addWidget(b, 1)
        wv.addLayout(fcrow)                   # FC buttons anchored at the bottom of the WPN / FC card
        stack.addWidget(self.wpnPanel, 1)
        self.navCard = BottomCards(part="nav")
        self.navCard.setFixedHeight(172)
        stack.addWidget(self.navCard, 0)
        u.addLayout(stack, 46)

        self.fuelLeg = BottomCards(part="fuel")
        u.addWidget(self.fuelLeg, 26)
        fw.addLayout(u, 1)

        self.shipMfd = ShipMfdWidget()      # legacy PFD painter kept for compatibility (not shown)
        self.shipMfd.hide()

        # Compact Speed Wall calibration bar at bottom of center MFD
        sw = QHBoxLayout()
        sw.setSpacing(8)
        self.calib = Btn("CALIBRATE WALL", cut=6.0)
        self.calib.setFixedHeight(36)
        self.calib.clicked.connect(lambda: self.send({"type": "apex", "cmd": "calibrate"}))
        self.wallSet = Btn("SET MAX", cut=6.0)
        self.wallSet.setFixedHeight(36)
        self.wallSet.clicked.connect(lambda: self.keypad.open())
        sw.addWidget(self.calib, 2)
        sw.addWidget(self.wallSet, 2)
        sw.addWidget(lab("WALL WARN", "dim"), 0)
        self.thr = QSlider(Qt.Horizontal)
        self.thr.setRange(80, 98)
        self.thr.setValue(90)
        self.thr.setFocusPolicy(Qt.NoFocus)
        self.thr.valueChanged.connect(lambda x: self.thrV.setText(f"{x}%"))
        self.thr.sliderReleased.connect(lambda: self.send({"type": "apex", "cmd": "wall_threshold", "value": self.thr.value() / 100}))
        self.thrV = lab("90%", "dim")
        sw.addWidget(self.thr, 3)
        sw.addWidget(self.thrV, 0)
        fw.addLayout(sw, 0)

        v.addWidget(self.flightWrap, 1)

        # Central FLIGHT READY startup overlay (shown while ship power is off / no telemetry)
        self.flightReadyOverlay = FlightReadyOverlay(self.flight_ready_tap, self.flightWrap)
        self.flightReadyOverlay.hide()
        self.flightWrap.installEventFilter(self)

        # Mining mode center swap: Ping Signature scanner
        self.sigTable, _ = dm.load_sig_table()
        self.sigPad = dm.SigPad(self.sigTable)
        self.pingBox = self._ping_lookup()
        v.addWidget(self.pingBox, 1)
        self.pingBox.hide()
        self.fpsCenter = self._fps_center()
        v.addWidget(self.fpsCenter, 1)
        self.fpsCenter.hide()
        return p

    def _fps_center(self):
        box = QWidget()
        v = QVBoxLayout(box)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(7)
        self.atmoBanner = AtmoBanner()
        v.addWidget(self.atmoBanner, 0)
        env = QHBoxLayout()
        env.setSpacing(7)
        self.envTiles = {}
        for key, label in (("ext_temp", "EXTERNAL TEMP"), ("radiation", "AMBIENT RADIATION"),
                           ("gravity", "GRAVITY"), ("pressure", "PRESSURE")):
            t = StatTile(label)
            self.envTiles[key] = t
            env.addWidget(t, 1)
        v.addLayout(env, 2)
        info = QHBoxLayout()
        info.setSpacing(7)
        # location / jurisdiction / armistice + contract
        lc = QFrame()
        lc.setObjectName("fpscard")
        lc.setStyleSheet("#fpscard{background:#06111e;border:1px solid #153a54;}")
        lv = QVBoxLayout(lc)
        lv.setContentsMargins(12, 8, 12, 8)
        lv.setSpacing(4)
        lh = QHBoxLayout()
        lh.addWidget(lab("LOCATION / MISSION", "h3"))
        lh.addStretch(1)
        self.fpsArm = lab("", "armbadge")
        lh.addWidget(self.fpsArm)
        lv.addLayout(lh)
        self.fpsLoc = lab("—", "fpsloc")
        self.fpsLoc.setWordWrap(True)
        lv.addWidget(self.fpsLoc)
        self.fpsJur = lab("", "dim")
        lv.addWidget(self.fpsJur)
        self.fpsContract = lab("", "fpscontract")
        self.fpsContract.setWordWrap(True)
        lv.addWidget(self.fpsContract)
        self.fpsObjective = lab("", "fpsobj")
        self.fpsObjective.setWordWrap(True)
        lv.addWidget(self.fpsObjective)
        lv.addStretch(1)
        info.addWidget(lc, 3)
        self.fpsCs = StatTile("CRIMESTAT")
        self.fpsUec = StatTile("aUEC BALANCE")
        info.addWidget(self.fpsCs, 1)
        info.addWidget(self.fpsUec, 1)
        v.addLayout(info, 3)
        return box

    def _ping_lookup(self):
        """Mining mode center MFD: automatic ping readout + manual signature keypad."""
        box = QWidget()
        h = QHBoxLayout(box)
        h.setContentsMargins(2, 2, 2, 2)
        h.setSpacing(10)
        left = QVBoxLayout()
        left.setSpacing(4)
        top = QHBoxLayout()
        top.addWidget(lab("PING SIGNATURE SCANNER", "h3"))
        self.sigStatus = lab("", "sigstatus")
        top.addWidget(self.sigStatus)
        top.addStretch(1)
        left.addLayout(top)
        self.sigDisp = lab(dm.DASH, "sigdisp")
        self.sigDisp.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        left.addWidget(self.sigDisp)
        self.sigOre = lab("", "sigore")
        self.sigOre.setTextFormat(Qt.RichText)
        self.sigOre.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        left.addWidget(self.sigOre)
        self.sigConf = lab("", "sigconf")
        self.sigConf.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        left.addWidget(self.sigConf)
        self.sigLast = lab("", "siglast")
        self.sigLast.setTextFormat(Qt.RichText)
        self.sigLast.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        left.addWidget(self.sigLast)
        left.addStretch(1)
        btns = QHBoxLayout()
        btns.setSpacing(8)
        self.sigScan = Btn("SCAN HUD NOW", "cyan", cut=7.0)
        self.sigScan.setFixedHeight(48)
        self.sigScan.clicked.connect(lambda: self.send({"type": "sig_scan"}))
        self.sigTypeBtn = Btn("TYPE #", cut=7.0)
        self.sigTypeBtn.setFixedHeight(48)
        self.sigTypeBtn.clicked.connect(self.toggle_pad)
        btns.addWidget(self.sigScan, 2)
        btns.addWidget(self.sigTypeBtn, 1)
        left.addLayout(btns)
        h.addLayout(left, 5)

        self.padBox = QFrame()
        self.padBox.setObjectName("sigpadbox")
        pv = QVBoxLayout(self.padBox)
        pv.setContentsMargins(8, 6, 8, 6)
        pv.setSpacing(4)
        self.padDisp = lab(dm.DASH, "padDisp")
        self.padDisp.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        pv.addWidget(self.padDisp)
        self.padRes = lab("", "padRes")
        self.padRes.setTextFormat(Qt.RichText)
        self.padRes.setWordWrap(True)
        pv.addWidget(self.padRes)
        g = QGridLayout()
        g.setSpacing(4)
        for i, k in enumerate(["7", "8", "9", "4", "5", "6", "1", "2", "3", "C", "0", "⌫"]):
            b = Btn(k, "off" if k == "C" else "", cut=5.0)
            b.setObjectName("sigkey")
            b.clicked.connect(lambda _=False, k=k: self.sig_key(k))
            g.addWidget(b, i // 3, i % 3)
        pv.addLayout(g, 1)
        h.addWidget(self.padBox, 4)
        self.padBox.hide()

        # Right ~32%: BEAM POWER rotary touch dial module
        self.beamBox = QFrame()
        self.beamBox.setObjectName("beambox")
        self.beamBox.setStyleSheet("#beambox{background:#050e19;border:1px solid #1b5c7d;border-radius:6px;}")
        bv = QVBoxLayout(self.beamBox)
        bv.setContentsMargins(8, 6, 8, 8)
        bv.setSpacing(4)
        bh = QHBoxLayout()
        bh.addWidget(lab("BEAM POWER", "h3"))
        bh.addStretch(1)
        self.mpSrc = lab("", "dim")
        self.mpSrc.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        bh.addWidget(self.mpSrc)
        bv.addLayout(bh)
        self.mp = BeamDial()
        self.mp.pressed.connect(self._mp_committed)
        bv.addWidget(self.mp, 1)
        br = QHBoxLayout()
        br.setSpacing(6)
        self.mpDown = Btn("− 5%", cut=6.0)
        self.mpDown.setFixedHeight(48)
        self.mpDown.clicked.connect(lambda: self.mp.nudge(-5))
        self.mpSync = Btn("RE-SYNC", cut=6.0)
        self.mpSync.setFixedHeight(48)
        self.mpSync.clicked.connect(lambda: self.send({"type": "apex", "cmd": "mining_resync"}))
        self.mpUp = Btn("+ 5%", cut=6.0)
        self.mpUp.setFixedHeight(48)
        self.mpUp.clicked.connect(lambda: self.mp.nudge(5))
        br.addWidget(self.mpDown, 2)
        br.addWidget(self.mpSync, 3)
        br.addWidget(self.mpUp, 2)
        bv.addLayout(br)
        h.addWidget(self.beamBox, 3)
        return box

    def toggle_pad(self):
        on = self.padBox.isHidden()
        self.padBox.setVisible(on)
        self.sigTypeBtn.setText("CLOSE #" if on else "TYPE #")
        if not on:
            self.sigPad.key("C")
        self.dirty = True

    def sig_key(self, k):
        self.sigPad.key(k)
        self.dirty = True

    def render_sig(self):
        M = self.m
        c = M.sig_card()
        manual = (not self.padBox.isHidden()) and bool(self.sigPad.val)
        st = c["status"]
        set_text(self.sigStatus, c["status_text"] if not manual else "MANUAL ENTRY")
        if self.sigStatus.property("st") != (st if not manual else "manual"):
            self.sigStatus.setProperty("st", st if not manual else "manual")
            self.sigStatus.style().unpolish(self.sigStatus)
            self.sigStatus.style().polish(self.sigStatus)
        if manual and int(self.sigPad.val) >= 1000:
            ok, head, lines = dm.sig_text(int(self.sigPad.val), self.sigTable)
            set_text(self.sigDisp, dm.fmt_sig(int(self.sigPad.val)))
            ore = "<br>".join(dm.esc(x) for x in ([head.split(" = ", 1)[1]] if ok else lines)) or dm.esc(head)
            set_text(self.sigOre, f'<span style="color:{"#2de88a" if ok else "#ffaa22"}">{ore}</span>')
            set_text(self.sigConf, "typed by hand" if ok else dm.esc(head))
        else:
            set_text(self.sigDisp, dm.fmt_sig(c["value"]) if c["value"] else dm.DASH)
            col = "#2de88a" if st == "live" else ("#c9d86a" if st in ("held", "label") else "#5d84a6")
            if c["lines"]:
                set_text(self.sigOre, f'<span style="color:{col}">' + "<br>".join(dm.esc(x) for x in c["lines"])
                                    + (f' <span style="font-size:{self.px(3.2)}px;color:#8aa6c0">({dm.esc(c["rarity"])})</span>'
                                       if c["rarity"] else "") + "</span>")
            else:
                set_text(self.sigOre, f'<span style="color:#5d84a6">{"ping a rock" if st == "waiting" else "—"}</span>')
            note = c["conf_text"] + (" · " if c["conf_text"] and c["note"] else "") + c["note"]
            if not note:
                note = c["trigger"] if st == "waiting" else ""
            set_text(self.sigConf, dm.esc(note))
            lvl = c["conf_level"]
            cs = {"HIGH": "hi", "MEDIUM": "mid", "LOW": "low", "UNKNOWN": "low"}.get(lvl, "")
            if self.sigConf.property("st") != cs:
                self.sigConf.setProperty("st", cs)
                self.sigConf.style().unpolish(self.sigConf)
                self.sigConf.style().polish(self.sigConf)
        hs = c["history"]
        if hs:
            ln = hs[0]
            parts = [f'LAST PING <b style="color:#dff6ff">{dm.fmt_sig(ln["value"]) if ln["value"] else ""}</b> '
                     f'{dm.esc(ln["text"])} · {ln["ago_s"]} s ago']
            for o in hs[1:3]:
                parts.append(f'{dm.fmt_sig(o["value"]) if o["value"] else ""} {dm.esc(o["text"])} · {o["ago_s"]} s')
            set_text(self.sigLast, "<br>".join(parts))
        else:
            set_text(self.sigLast, 'LAST PING —')
        if not self.padBox.isHidden():
            set_text(self.padDisp, self.sigPad.display)
            state, head, lines = self.sigPad.result()
            txt = dm.esc(head) + ("<br>" + "<br>".join(dm.esc(x) for x in lines[:2]) if lines else "")
            set_text(self.padRes, txt)

    # ---- RIGHT COLUMN: Organized Cockpit Button & Indicator-Light Bank
    def _right(self):
        p, v = self._panel()
        self.rightPanel = p
        self.rightTitle = lab("SHIP SYSTEMS & FLIGHT TOGGLES", "h3")
        v.addWidget(self.rightTitle, 0)

        # 1) Top: 2x5 Annunciator Caution Light Bank (Mining mode only; Flight shows the larger center bank)
        self.annBox = QWidget()
        ag = QGridLayout(self.annBox)
        ag.setContentsMargins(0, 0, 0, 0)
        ag.setSpacing(5)
        self.ann = {}
        for idx, (k, t) in enumerate(dm.ANN):
            lamp = AnnLamp(t)
            self.ann[k] = lamp
            ag.addWidget(lamp, idx // 5, idx % 5)
        v.addWidget(self.annBox, 0)

        # 2) Flight/Combat Button Bank (Ship Systems + Countermeasures)
        self.flightBank = QWidget()
        fb = QVBoxLayout(self.flightBank)
        fb.setContentsMargins(0, 4, 0, 0)
        fb.setSpacing(8)

        fb.addWidget(lab("SHIP SYSTEMS", "h3"), 0)
        ug = QGridLayout()
        ug.setSpacing(7)
        self.utilBtns = {}
        util_specs = [
            ("lamp", "LAMP", "act", "v_light_amplification_toggle"),
            ("gear", "GEAR", "key", "landing_gear"),
            ("doors", "DOORS", "key", "doors_toggle"),
            ("lights", "LIGHTS", "key", "headlights"),
            ("atc", "ATC LAND", "act", "v_atc_request"),
            ("load_bay", "LOAD BAY", "act", "v_atc_loading_area_request"),
        ]
        for idx, (uid, lbl, kind, target) in enumerate(util_specs):
            b = Btn(lbl, led=True, cut=7.0)
            b.setObjectName("ubtn")
            b.setMinimumHeight(54)
            if kind == "key":
                b.clicked.connect(lambda _=False, k=target: self.press(k))
            else:
                b.clicked.connect(lambda _=False, a=target: self.action(a))
            self.utilBtns[uid] = b
            ug.addWidget(b, idx // 3, idx % 3)
        fb.addLayout(ug, 2)

        fb.addWidget(lab("FLIGHT TOGGLES", "h3"), 0)
        tg = QGridLayout()
        tg.setSpacing(7)
        self.toggleBtns = {}
        toggle_specs = [
            ("vtol", "VTOL", "v_vtol_toggle"),
            ("coupled", "COUPLED", "v_ifcs_vector_decoupling_toggle"),
            ("gsafe", "G-SAFE", "v_ifcs_toggle_gforce_safety"),
            ("esp", "ESP", "v_ifcs_toggle_esp"),
            ("spd_lim", "SPD LIM", "v_ifcs_speed_limiter_toggle"),
            ("cruise", "CRUISE", "v_ifcs_throttle_swap_mode"),
            ("hail", "HAIL", "v_target_hail"),
            ("chat", "CHAT", "toggle_chat"),      # no 5.0 telemetry action: keypress fallback (F12)
        ]
        # actions with no 5.0 telemetry action fall back to a keybinds.json key press
        toggle_fallback = {"cruise": "cruise_mode"}
        toggle_key_only = {"chat": "toggle_chat"}
        for idx, (tid, lbl, act) in enumerate(toggle_specs):
            b = Btn(lbl, led=True, cut=7.0)
            b.setObjectName("ubtn")
            b.setMinimumHeight(50)
            if tid in toggle_key_only:
                b.clicked.connect(lambda _=False, k=toggle_key_only[tid]: self.press(k))
            else:
                b.clicked.connect(lambda _=False, a=act, fb=toggle_fallback.get(tid): self.action(a, fallback_bind=fb))
            self.toggleBtns[tid] = b
            tg.addWidget(b, idx // 4, idx % 4)
        self.utilBtns["spd_lim"] = self.toggleBtns["spd_lim"]
        fb.addLayout(tg, 2)

        # Countermeasures Bank
        cm_hdr = QHBoxLayout()
        cm_hdr.addWidget(lab("COUNTERMEASURES", "h3"))
        cm_hdr.addStretch(1)
        self.cmCount = lab("DECOY — · NOISE —", "cmcnt")
        cm_hdr.addWidget(self.cmCount)
        fb.addLayout(cm_hdr, 0)

        cm_main = QHBoxLayout()
        cm_main.setSpacing(8)
        self.cmLaunch = {}
        for k, t in (("decoy_launch", "LAUNCH DECOY"), ("noise_launch", "LAUNCH NOISE")):
            self.cmLaunch[k] = None
            b = Btn(t, "warn", cut=8.0)
            b.setObjectName("cmbtn")
            b.setMinimumHeight(64)
            b.clicked.connect(lambda _=False, k=k: self.press(k))
            self.cmLaunch[k] = b
            cm_main.addWidget(b, 1)
        fb.addLayout(cm_main, 1)

        cm_sub = QHBoxLayout()
        cm_sub.setSpacing(8)
        for k, t in (("decoy_burst_down", "BURST −"), ("decoy_burst_up", "BURST +")):
            b = Btn(t, cut=6.0)
            b.setObjectName("ubtn")
            b.setMinimumHeight(44)
            b.clicked.connect(lambda _=False, k=k: self.press(k))
            cm_sub.addWidget(b, 1)
        fb.addLayout(cm_sub, 0)

        v.addWidget(self.flightBank, 1)

        # 3) Mining Mode Bank: LASER MODE + MOD 1/2/3 (beam power dial lives in the center panel)
        self.mineBox = QWidget()
        mv = QVBoxLayout(self.mineBox)
        mv.setContentsMargins(0, 4, 0, 0)
        mv.setSpacing(6)
        mv.addWidget(lab("MINING LASER", "h3"))
        mg = QGridLayout()
        mg.setSpacing(6)
        m_specs = [
            ("LASER MODE", "v_toggle_mining_laser_type", "cyan"),
            ("MOD 1", "v_mining_use_consumable1", ""),
            ("MOD 2", "v_mining_use_consumable2", ""),
            ("MOD 3", "v_mining_use_consumable3", ""),
        ]
        for idx, (lbl, aname, st) in enumerate(m_specs):
            b = Btn(lbl, st, cut=7.0)
            b.setObjectName("ubtn")
            b.setMinimumHeight(64)
            b.clicked.connect(lambda _=False, a=aname: self.action(a))
            mg.addWidget(b, 0, idx)
        mv.addLayout(mg)

        v.addWidget(self.mineBox, 0)
        self.mineBox.hide()

        self.oreBox = QWidget()
        ov = QVBoxLayout(self.oreBox)
        ov.setContentsMargins(0, 4, 0, 0)
        ov.setSpacing(3)
        ov.addWidget(lab("ORE ADVISOR", "h3"))
        sa = QScrollArea()
        sa.setWidgetResizable(True)
        sa.setFrameShape(QFrame.NoFrame)
        sa.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        sa.setFocusPolicy(Qt.NoFocus)
        sa.setStyleSheet("QScrollArea{background:#050d18;border:1px solid #153a54;}")
        sa.viewport().setStyleSheet("background:#050d18;")
        QScroller.grabGesture(sa.viewport(), QScroller.TouchGesture)
        self.ore = lab("ping a rock in mining mode", "ore")
        self.ore.setTextFormat(Qt.RichText)
        self.ore.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        self.ore.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Minimum)
        sa.setWidget(self.ore)
        ov.addWidget(sa, 1)
        v.addWidget(self.oreBox, 1)
        self.oreBox.hide()

        # 2-tap JETTISON tucked at the very bottom, under the Ore Advisor and away from the common buttons
        self.jetBox = QWidget()
        jv = QVBoxLayout(self.jetBox)
        jv.setContentsMargins(0, 0, 0, 0)
        jv.setSpacing(6)
        sep = QFrame()
        sep.setFixedHeight(2)
        sep.setStyleSheet("background:#5a2a14;")
        jv.addSpacing(8)
        jv.addWidget(sep)
        self.jetBtn = Btn("JETTISON", "warn", cut=7.0)
        self.jetBtn.setObjectName("ubtn")
        self.jetBtn.setMinimumHeight(52)
        self.jetBtn.clicked.connect(self.on_jettison_click)
        self._jet_timer = QTimer(self)
        self._jet_timer.setSingleShot(True)
        self._jet_timer.timeout.connect(self._reset_jettison)
        jv.addWidget(self.jetBtn)
        v.addWidget(self.jetBox, 0)
        self.jetBox.hide()

        # 4) FPS / on-foot controls
        self.fpsRight = QWidget()
        fv = QVBoxLayout(self.fpsRight)
        fv.setContentsMargins(0, 4, 0, 0)
        fv.setSpacing(8)
        fg = QGridLayout()
        fg.setSpacing(8)
        self.fpsBtns = {}
        fps_specs = [
            ("helmet", "HELMET", "toggleEquipHelmet"),
            ("flashlight", "FLASHLIGHT", "toggle_flashlight"),
            ("mobiglas", "MOBIGLAS", "mobiglas"),
            ("inventory", "INVENTORY", "pc_pit_inventory"),
            ("starmap", "STARMAP", "v_starmap"),
            ("visor", "VISOR WIPE", "visor_wipe"),
            ("recenter", "RECENTER", "headtrack_recenter_device"),
            ("hmd", "HMD RECENTER", "hmd_recenter"),
        ]
        for idx, (fid, lbl, act) in enumerate(fps_specs):
            b = Btn(lbl, cut=8.0)
            b.setObjectName("ubtn")
            b.setMinimumHeight(70)
            b.clicked.connect(lambda _=False, a=act: self.action(a))
            self.fpsBtns[fid] = b
            fg.addWidget(b, idx // 2, idx % 2)
        self.emoteBtn = Btn("EMOTES", "cyan", cut=8.0)
        self.emoteBtn.setObjectName("ubtn")
        self.emoteBtn.setMinimumHeight(64)
        self.emoteBtn.clicked.connect(self.open_emotes)
        self.emoteDlg = None
        fg.addWidget(self.emoteBtn, (len(fps_specs) + 1) // 2, 0, 1, 2)
        fv.addLayout(fg, 1)
        v.addWidget(self.fpsRight, 1)
        self.fpsRight.hide()
        return p

    # ------------------------------------------------------------------ styling
    def px(self, vh):
        return max(8, round(self.logical_geom()[3] * vh / 100 * self.fit))

    def compute_fit(self) -> float:
        probe = NativeDash(None, self.geom, self.topmost, probe=True)
        fit = 1.0
        try:
            for _ in range(6):
                probe.fit = fit
                probe._scale_h = 0
                probe.apply_scale()
                probe.ensurePolished()
                lay = probe.layout()
                lay.invalidate()
                lay.activate()
                need = lay.totalMinimumSize().height()
                target = probe.logical_geom()[3]
                log(f"fit {fit:.3f}: layout minimum height {need} (target {target})")
                if need <= target or need <= 0:
                    break
                fit = max(0.65, fit * target / need * 0.98)
        finally:
            probe.deleteLater()
        self.fit = fit
        self._scale_h = 0
        self.apply_scale()
        return fit

    def apply_scale(self):
        h = self.logical_geom()[3]
        if h == self._scale_h or h < 100:
            return
        self._scale_h = h
        P = self.px
        self.setStyleSheet(f"""
#root{{background:#04080f}}
QWidget{{color:#dff6ff;font-family:"Bahnschrift","Segoe UI","DejaVu Sans",Arial}}
QScrollArea{{background:transparent}}
#ship{{font-size:{P(2.8)}px;font-weight:800;color:#28e0ff;letter-spacing:2px;padding-right:{P(1)}px}}
#op{{font-size:{P(2.1)}px;font-weight:700;color:#8fd3ff;background:#071929;border:1px solid #1b5c7d;padding:2px {P(1.1)}px}}
#tstrip{{font-family:"Consolas","DejaVu Sans Mono",monospace;font-size:{P(2.0)}px;color:#9cd8f5;font-weight:700;padding:0 {P(1)}px}}
#status{{font-family:"Consolas","DejaVu Sans Mono",monospace;font-size:{P(1.8)}px;color:#5d84a6;padding-right:{P(0.8)}px}}
#nt{{background:#3b0912;border:1px solid #ff3b4e;color:#ffc2c6;font-weight:800;font-size:{P(2.2)}px;padding:3px}}
#h3,#h3f{{font-size:{P(2.0)}px;letter-spacing:3px;color:#28e0ff;font-weight:800}}
#pt{{font-family:"Consolas","DejaVu Sans Mono",monospace;font-size:{P(2.4)}px;font-weight:800;letter-spacing:3px;color:#8fd3ff}}
#dim{{font-size:{P(2.0)}px;color:#5d84a6;letter-spacing:1px}}
#wpnpreset{{font-family:"Consolas","DejaVu Sans Mono",monospace;font-size:{P(2.2)}px;font-weight:800;color:#ffaa22;padding-left:{P(1)}px}}
#fcchip{{font-size:{P(1.8)}px}}
#fpsloc{{font-size:{P(3.2)}px;font-weight:800;color:#dff6ff}}
#fpscontract{{font-size:{P(2.6)}px;font-weight:800;color:#ffaa22}}
#fpsobj{{font-size:{P(2.2)}px;color:#dff6ff}}
#armbadge{{font-family:"Consolas",monospace;font-size:{P(1.8)}px;font-weight:800;color:#2de88a;background:#0b3a28;border:1px solid #2de88a;padding:1px 6px}}
#cmcnt{{font-family:"Consolas","DejaVu Sans Mono",monospace;font-size:{P(2.0)}px;font-weight:700;color:#ffaa22}}
QPushButton{{font-family:"Bahnschrift","Segoe UI",Arial;font-size:{P(2.2)}px;font-weight:800;letter-spacing:1px;border:none;background:transparent}}
#pbtn{{font-size:{P(2.5)}px;letter-spacing:1.5px}}
#ubtn{{font-size:{P(2.1)}px;letter-spacing:1px}}
#cmbtn{{font-size:{P(2.4)}px;letter-spacing:1.5px}}
#modeBtn,#cfgBtn,#mute,#quitBtn{{font-size:{P(2.0)}px}}
#ore{{font-size:{P(2.4)}px;background:#050d18;color:#d6e9f7;padding:6px;}}
#mpV{{font-family:"Consolas","DejaVu Sans Mono",monospace;font-size:{P(3.2)}px;font-weight:800;color:#28e0ff}}
QSlider::groove:horizontal{{height:{P(1.6)}px;background:#0a2236;border:1px solid #185878}}
QSlider::handle:horizontal{{width:{P(4)}px;height:{P(4)}px;margin:-{P(1.2)}px 0;background:#28e0ff;border:2px solid #dff6ff}}
#mp{{min-height:{P(4.2)}px}}
#cfg{{background:#050e19;border:2px solid #28e0ff}}
#cfgtitle{{font-size:{P(4.0)}px;font-weight:800;color:#28e0ff;letter-spacing:3px}}
#cfgclose{{min-width:{P(24)}px;min-height:{P(8)}px;font-size:{P(3.0)}px}}
#cfgnav{{font-size:{P(3.0)}px;min-height:{P(9)}px}}
#cfgmute{{font-size:{P(3.2)}px}}
#cfgpreset{{font-size:{P(3.0)}px}}
#cfgcall{{font-size:{P(2.8)}px}}
#cfgvoice{{font-size:{P(2.4)}px}}
#cfgvol{{font-family:"Consolas",monospace;font-size:{P(3.6)}px;font-weight:800;color:#28e0ff;padding-left:{P(1.5)}px}}
#cfghint{{font-size:{P(2.2)}px;color:#5d84a6}}
#keypad{{background:#061220;border:2px solid #28e0ff}}
#kpdisp{{font-family:"Consolas",monospace;font-size:{P(5.5)}px;font-weight:800;color:#28e0ff;background:#04080f;padding:0 {P(1)}px}}
#sigdisp{{font-family:"Consolas",monospace;font-size:{P(13)}px;font-weight:800;color:#28e0ff;letter-spacing:1px}}
#sigore{{font-size:{P(6.5)}px;font-weight:800}}
#sigconf{{font-size:{P(2.8)}px;color:#8aa6c0}}
#sigconf[st="hi"]{{color:#2de88a}}
#sigconf[st="mid"]{{color:#ffaa22}}
#sigconf[st="low"]{{color:#ff3b4e}}
#siglast{{font-size:{P(2.5)}px;color:#5d84a6}}
#sigstatus{{font-size:{P(2.6)}px;font-weight:800;color:#5d84a6;padding-left:{P(1.5)}px}}
#sigstatus[st="live"]{{color:#2de88a}}
#sigstatus[st="held"],#sigstatus[st="label"]{{color:#c9d86a}}
#sigstatus[st="manual"]{{color:#28e0ff}}
#sigstatus[st="off"]{{color:#ff3b4e}}
#sigpadbox{{background:#061220;border:1px solid #1b5c7d}}
#padDisp{{font-family:"Consolas",monospace;font-size:{P(4.8)}px;font-weight:800;color:#28e0ff;background:#04080f;padding:0 {P(1)}px}}
#padRes{{font-size:{P(2.2)}px;color:#8aa6c0}}
#sigkey{{font-size:{P(3.0)}px}}
#toast{{background:#081c2e;border:1px solid #28e0ff;color:#dff6ff;font-size:{P(2.4)}px;font-weight:700;padding:{P(0.8)}px {P(1.6)}px}}
""")
        if not self.logo_pm.isNull():
            self.logo.setPixmap(self.logo_pm.scaledToHeight(P(4.2), Qt.SmoothTransformation))
        self.dirty = True

    # ------------------------------------------------------------------ fixed geometry
    def logical_geom(self):
        x, y, w, h = self.geom
        dpr = self.devicePixelRatio() or 1.0
        scr = self.screen()
        if scr is not None and dpr != 1.0:
            o = scr.geometry()
            n = scr.nativeGeometry() if hasattr(scr, "nativeGeometry") else o
            x = o.x() + round((x - n.x()) / dpr)
            y = o.y() + round((y - n.y()) / dpr)
        return (x, y, round(w / dpr), round(h / dpr))

    def lock_size(self):
        x, y, w, h = self.logical_geom()
        self.setMinimumSize(0, 0)
        self.setMaximumSize(w, h)
        self.setFixedSize(w, h)
        if (self.x(), self.y()) != (x, y):
            self.move(x, y)

    def place_physical(self):
        if os.name != "nt":
            return
        try:
            import ctypes
            u = ctypes.windll.user32
            hwnd = int(self.winId())
            x, y, w, h = self.geom
            HWND_TOPMOST, HWND_TOP = -1, 0
            u.SetWindowPos(ctypes.c_void_p(hwnd), ctypes.c_void_p(HWND_TOPMOST if self.topmost else HWND_TOP),
                           x, y, w, h, 0x0010)
        except Exception as ex:
            log(f"place: {ex}")

    def enforce_geometry(self):
        x, y, w, h = self.logical_geom()
        g = self.geometry()
        if (g.x(), g.y(), g.width(), g.height()) != (x, y, w, h):
            self.geom_fixes += 1
            self.lock_size()
            self.place_physical()
            log(f"geometry re-applied ({g.x()},{g.y()}) {g.width()}x{g.height()} -> ({x},{y}) {w}x{h}")

    def eventFilter(self, obj, ev):
        if obj is getattr(self, "flightWrap", None) and ev.type() in (QEvent.Resize, QEvent.Show):
            self._place_flight_ready_overlay()
        return super().eventFilter(obj, ev)

    def _place_flight_ready_overlay(self):
        ov = getattr(self, "flightReadyOverlay", None)
        if ov is None:
            return
        # cover the area below the compass tape so heading stays visible
        top = self.compass.geometry().bottom() + 6 if getattr(self, "compass", None) is not None else 0
        ov.setGeometry(0, top, self.flightWrap.width(), max(0, self.flightWrap.height() - top))
        ov.raise_()

    # ------------------------------------------------------------------ power presets
    def current_ship_name(self) -> str:
        name = self.m.g(dm.V + "name")
        key = pp.normalize_ship(name)
        return "" if key == pp.DEFAULT_KEY else key

    def _preset_send(self, msg):
        return self.send(msg)

    def _power_states(self) -> dict:
        return {s: self.m.power(pp.SYSTEM_INFO[s][0]) for s in pp.SYSTEMS}

    def open_preset_panel(self):
        if not self.config.isHidden():
            self.config.close_panel()
        self.presetPanel.open()

    def run_preset_slot(self, slot, tag=None, why=""):
        seq = pp.build_sequence(slot, self._power_states())
        self.recall.start(seq, self.presets.step_delay_ms, tag=tag)
        return seq

    def recall_preset(self, n):
        n = str(n)
        slot = self.presets.slot(self.current_ship_name(), n)
        self.active_preset = n
        self.run_preset_slot(slot, tag=n)
        self.refresh_preset_bar()
        self.toast(f"PRESET {n}: {pp.slot_summary(slot)}")

    def refresh_preset_bar(self):
        if not hasattr(self, "presetBtns"):
            return
        ship = self.current_ship_name()
        if ship != self._preset_ship:
            self._preset_ship = ship
            self.active_preset = None
        slots = self.presets.slots_for(ship)
        for n, b in self.presetBtns.items():
            b.set_base("cyan" if n == self.active_preset else "")

    def flight_ready_tap(self):
        """Central FLIGHT READY: telemetry action v_flightready, keypress fallback ralt+r (flight_ready bind)."""
        self.action("v_flightready", fallback_bind="flight_ready")

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if getattr(self, "config", None) is not None:
            self.config.reposition()
        if getattr(self, "presetPanel", None) is not None and not self.presetPanel.isHidden():
            self.presetPanel.reposition()
        if (self.width(), self.height()) != self.logical_geom()[2:]:
            QTimer.singleShot(0, self.enforce_geometry)

    # ------------------------------------------------------------------ never activate (Windows)
    def showEvent(self, e):
        super().showEvent(e)
        if not getattr(self, "_fit_done", False):
            self._fit_done = True
            f = self.compute_fit()
            if f < 1.0:
                log(f"layout fit factor {f:.3f}")
        if os.name == "nt":
            QTimer.singleShot(0, self.harden)
        for ms in (0, 150, 500, 1500):
            QTimer.singleShot(ms, self.enforce_geometry)

    def harden(self):
        try:
            import ctypes
            u = ctypes.windll.user32
            self.hwnd = int(self.winId())
            get = getattr(u, "GetWindowLongPtrW", u.GetWindowLongW)
            setl = getattr(u, "SetWindowLongPtrW", u.SetWindowLongW)
            get.restype = ctypes.c_ssize_t
            setl.argtypes = (ctypes.c_void_p, ctypes.c_int, ctypes.c_ssize_t)
            ex = get(ctypes.c_void_p(self.hwnd), GWL_EXSTYLE)
            setl(ctypes.c_void_p(self.hwnd), GWL_EXSTYLE, ex | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW)
            self.place_physical()
            x, y, w, h = self.geom
            log(f"native dash hwnd {self.hwnd:#x} at {x},{y} {w}x{h} exstyle {get(ctypes.c_void_p(self.hwnd), GWL_EXSTYLE):#x}")
        except Exception as ex:
            log(f"harden: {ex}")

    def nativeEvent(self, eventType, message):
        if os.name == "nt" and bytes(eventType) == b"windows_generic_MSG":
            try:
                import ctypes.wintypes
                msg = ctypes.wintypes.MSG.from_address(int(message))
                r = activate_reply(msg.message)
                if r[0]:
                    return r
            except Exception:
                pass
        return False, 0

    # ------------------------------------------------------------------ io
    def send(self, obj) -> bool:
        ok = bool(self.client and self.client.send(obj))
        if not ok:
            self.toast("not connected")
        return ok

    def press(self, bind):
        self.send({"type": "key", "bind": bind})

    def press_weapon_group(self, bind: str):
        """◀ / ▶ weapon group / preset cycle via keypress fallback (no 5.0 telemetry action exists)."""
        keys = getattr(self.m, "keys", None) or {}
        label = "PREV" if bind.endswith("prev") else "NEXT"
        if keys and bind not in keys:
            self.toast(f"WEAPON GROUP {label}: no key bound — bind it in Star Citizen (keyboard) or keybinds.json")
            return False
        if not self.send({"type": "key", "bind": bind}):
            return False
        if not keys:
            self.toast(f"WEAPON GROUP {label}: needs a keyboard bind in Star Citizen + keybinds.json")
        return True

    def action(self, action_name: str, hold_ms: int | None = None, fallback_bind: str | None = None):
        msg = {"type": "action", "action_name": action_name}
        if hold_ms is not None:
            msg["hold_ms"] = int(hold_ms)
        if fallback_bind:
            msg["fallback_bind"] = fallback_bind
        self.send(msg)

    def _reset_jettison(self):
        self._jettison_armed = False
        self.jetBtn.setText("JETTISON")
        self.jetBtn.set_base("warn")

    def on_jettison_click(self):
        if not self._jettison_armed:
            self._jettison_armed = True
            self.jetBtn.setText("CONFIRM?")
            self.jetBtn.set_base("off")
            self._jet_timer.start(3000)
            return
        self._jet_timer.stop()
        self._reset_jettison()
        self.action("v_jettison_volatile_cargo")

    def _reset_quit(self):
        self._quit_armed = False
        self.quitBtn.setText("QUIT")
        self.quitBtn.set_base("")

    def on_quit_click(self):
        if not self._quit_armed:
            self._quit_armed = True
            self.quitBtn.setText("CONFIRM?")
            self.quitBtn.set_base("off")
            self._quit_timer.start(3000)
            return
        self._quit_timer.stop()
        self._reset_quit()
        self.quit_all()

    def quit_all(self):
        import urllib.request
        try:
            req = urllib.request.Request(f"{self.api_base}/api/shutdown", data=b"", method="POST")
            with urllib.request.urlopen(req, timeout=1.0):
                pass
        except Exception:
            pass
        QApplication.quit()

    def set_view_mode(self, mode: str):
        """Top-bar FLIGHT / MINING / FPS selector (manual view choice)."""
        self.view_override = mode
        if mode in ("FLIGHT", "MINING"):
            self.m.APEX["manual_mode"] = mode
            self.prefs["mode"] = mode
            save_prefs(self.prefs)
            self.send({"type": "apex", "cmd": "mode", "mode": mode})
        elif self.m.APEX.get("manual_mode") == "MINING":
            self.m.APEX["manual_mode"] = "FLIGHT"
            self.send({"type": "apex", "cmd": "mode", "mode": "FLIGHT"})
        self.dirty = True

    def view_mode(self) -> str:
        """Current view: manual choice wins until locomotion changes; otherwise ON_FOOT/EVA -> FPS,
        mining operator mode -> MINING, else FLIGHT."""
        loco = self.m.locomotion()
        if loco and self._last_loco and loco != self._last_loco:
            self.view_override = None
        if loco:
            self._last_loco = loco
        if self.view_override:
            return self.view_override
        if loco in ("ON_FOOT", "EVA"):
            return "FPS"
        if self.m.mining():
            return "MINING"
        return "FLIGHT"

    def toggle_mode(self):
        nxt = "FLIGHT" if self.m.APEX.get("manual_mode") == "MINING" else "MINING"
        self.view_override = nxt
        self.m.APEX["manual_mode"] = nxt
        self.prefs["mode"] = nxt
        save_prefs(self.prefs)
        self.send({"type": "apex", "cmd": "mode", "mode": nxt})
        self.dirty = True

    def _mp_committed(self, v):
        """Dial released / nudge / wheel settled: send the same mining_power command as the old slider."""
        v = int(round(v / 5.0) * 5)
        self.mp_busy_until = time.monotonic() + 1.5
        self.send({"type": "apex", "cmd": "mining_power", "value": v})

    def on_link(self, text):
        self.set_status(text)

    def set_status(self, text):
        fm = self.statusl.fontMetrics()
        self.statusl.setToolTip(text)
        self.statusl.setText(fm.elidedText(text, Qt.ElideRight, int(self.width() * 0.16)))

    def on_message(self, m):
        if m.get("type") == "shutdown":
            QApplication.quit()
            return
        t = self.m.feed(m)
        if m.get("type") == "hello":
            if m.get("status"):
                self.set_status(str(m["status"].get("text", "")))
            if self.prefs.get("mode"):
                self.send({"type": "apex", "cmd": "mode", "mode": self.prefs["mode"]})
        elif m.get("type") == "status":
            self.set_status(str((m.get("status") or {}).get("text", "")))
        elif m.get("type") == "sync_controls_result":
            self.config.on_sync_result(m)
        if t:
            self.toast(t)
        self.dirty = True

    def toggle_config(self):
        if not self.config.isHidden():
            self.config.close_panel()
        else:
            self.config.open()

    def toast(self, text):
        self.toastl.setText(text)
        self.toastl.adjustSize()
        self.toastl.move((self.width() - self.toastl.width()) // 2, self.height() - self.toastl.height() - 12)
        self.toastl.raise_()
        self.toastl.show()
        self.toast_t.start(1800)

    # ------------------------------------------------------------------ render
    def _tick(self):
        if self.dirty:
            self.render()

    def _flash(self):
        self.flash_on = not self.flash_on
        if self.m.sig_hist and self.m.mining():
            self.dirty = True
        for k, _ in dm.ANN:
            if "flash" in self.m.ann(k):
                self.dirty = True
                break
        if "MAJOR" in self.m.en(dm.V + "annunciators.misl"):
            self.dirty = True   # incoming missile: CM launch buttons strobe with MISL

    def open_emotes(self):
        if self.emoteDlg is None:
            self.emoteDlg = EmoteDialog(self)
        self.emoteDlg.open_for()

    def render_fps(self, loc):
        M = self.m
        vt = M.vitals()
        for key, g in self.vitals.items():
            f = vt[key]["frac"]
            g.set(f, f"{round(f * 100)}%" if f is not None else "—")
        bt = vt["body_temperature"]
        if bt["current"] is not None:
            self.vitalTiles["body_temperature"].set(f"{bt['current']:.1f}°C", C_CYAN)
        else:
            self.vitalTiles["body_temperature"].set("—")
        hr = vt["heart_rate"]
        hr_col = C_RED if (hr is not None and (hr > 150 or hr < 40)) else (C_AMBER if (hr is not None and hr > 120) else C_GREEN)
        self.vitalTiles["heart_rate"].set(f"{round(hr)} BPM" if hr is not None else "—", hr_col)
        ix = vt["intoxication"]
        if ix is not None and ix > 0:
            self.vitalTiles["intoxication"].set(f"LVL {int(ix)}", C_AMBER if ix < 3 else C_RED)
        else:
            self.vitalTiles["intoxication"].set("NONE" if ix is not None else "—", C_GREEN)

        env = M.environment()
        ai = M.actor_info()
        loco = ai["locomotion"]
        self.atmoBanner.set(env["breathable"], ("EVA" if loco == "EVA" else ("ON FOOT" if loco == "ON_FOOT" else "")))
        et = env["external_temperature"]
        et_col = C_CYAN if (et is not None and -10 <= et <= 40) else C_AMBER
        self.envTiles["ext_temp"].set(f"{et:.1f} °C" if et is not None else "—", et_col)
        rd = env["ambient_radiation_rate"]
        rd_col = C_RED if (rd is not None and rd >= 50) else (C_AMBER if (rd is not None and rd >= 10) else C_GREEN)
        self.envTiles["radiation"].set(f"{rd:.1f}" if rd is not None else "—", rd_col, "RAD/S")
        gv = vt["gravity"]
        self.envTiles["gravity"].set(f"{gv:.2f} G" if gv is not None else "—", C_CYAN)
        pr = vt["pressure"]
        self.envTiles["pressure"].set(f"{pr:.2f} atm" if pr is not None else "—", C_CYAN)

        set_text(self.fpsLoc, loc.get("breadcrumb") or "NO LOCATION")
        set_text(self.fpsArm, "ARMISTICE" if loc.get("armistice") else "")
        self.fpsArm.setVisible(bool(loc.get("armistice")))
        set_text(self.fpsJur, ("JURISDICTION · " + loc["jurisdiction"]) if loc.get("jurisdiction") else "")
        ct = M.contract()
        if ct.get("title"):
            set_text(self.fpsContract, f"{ct['title']}  [{ct['progress']}]" if ct.get("progress") else ct["title"])
            set_text(self.fpsObjective, ct.get("objective") or "")
        else:
            set_text(self.fpsContract, "NO TRACKED CONTRACT")
            set_text(self.fpsObjective, "")
        cs = ai["crime_stat"]
        self.fpsCs.set(str(int(cs)) if cs is not None else "—", C_RED if (cs or 0) > 0 else C_GREEN,
                       "WANTED" if (cs or 0) > 0 else "CLEAN")
        uec = ai["uec"]
        self.fpsUec.set(f"{int(uec):,}" if uec is not None else "—", C_CYAN)

    def cm_alert_state(self) -> str:
        """Countermeasure launch buttons' visual state from annunciators.misl:
        '' (normal amber), 'misl_minor', 'misl_major', or 'misl_dim' (flash-off phase)."""
        st = self.m.en(dm.V + "annunciators.misl")
        if "MAJOR" in st:
            return "misl_major" if self.flash_on else "misl_dim"
        if "MINOR" in st:
            if "FLASHING" in st and not self.flash_on:
                return "misl_dim"
            return "misl_minor"
        return ""

    def update_cm_alert(self):
        st = self.cm_alert_state()
        sk = str((self.m.APEX or {}).get("missile_seeker") or "").upper()
        for key, b in getattr(self, "cmLaunch", {}).items():
            if b is None:
                continue
            if not st:
                b.set_base("warn")
            elif sk == "IR":
                b.set_base(st if "decoy" in key.lower() else "warn")
            elif sk in ("EM", "CS"):
                b.set_base(st if "noise" in key.lower() else "warn")
            else:
                b.set_base(st)

    def render(self):
        self.dirty = False
        M, P = self.m, self.px
        name = M.g(dm.V + "name")
        clean_name = str(name).replace("_", " ").upper() if name else "NO SHIP"
        set_text(self.ship, f"APEX MFD  //  {clean_name}")
        tel, op = M.tel_op(), M.op()
        set_text(self.opl, (op + ("" if tel else " (MAN)")) if op else dm.DASH)
        set_text(self.mml, M.master_mode())

        # Header PC + server stats strip (GameFrame.debug); location lives in the info card below
        loc = M.location()
        ds = M.debug_stats()
        sep = " <span style='color:#2a5573'>·</span> "
        hb = []
        if ds["fps"] is not None:
            hb.append(f"FPS <span style='color:#dff6ff'>{round(ds['fps'])}</span>")
        if ds["vram_used_mb"] is not None and ds["vram_budget_mb"]:
            hb.append(f"VRAM <span style='color:#dff6ff'>{ds['vram_used_mb'] / 1024:.1f}/{ds['vram_budget_mb'] / 1024:.1f}G</span>")
        if ds["server_fps"] is not None:
            sf = ds["server_fps"]
            scol = "#2de88a" if sf >= 8.0 else ("#ffaa22" if sf >= 4.0 else "#ff3b4e")
            t = f"SFPS <span style='color:{scol}'>{sf:.1f}</span>"
            if ds["hitch_count"]:
                t += f" <span style='color:#ffaa22'>H{int(ds['hitch_count'])}</span>"
            hb.append(t)
        if ds["ping_ms"] is not None:
            hb.append(f"PING <span style='color:#dff6ff'>{round(ds['ping_ms'])}ms</span>")
        if ds["loss_pct"] is not None:
            lp = ds["loss_pct"]
            lcol = "#2de88a" if lp < 1.0 else ("#ffaa22" if lp < 5.0 else "#ff3b4e")
            hb.append(f"LOSS <span style='color:{lcol}'>{lp:.1f}%</span>")
        shard = ds["shard_name"] or ds["shard_id"]
        if shard:
            short = shard if len(shard) <= 18 else shard[:17] + "…"
            hb.append(f"SHARD <span style='color:#dff6ff'>{short.upper()}</span>")
        set_text(self.telemStrip, sep.join(hb))

        view = self.view_mode()
        mining = view == "MINING"
        fps_mode = view == "FPS"
        for mk, b in self.modeSel.items():
            b.set_base(("mining" if mk == "MINING" else "cyan") if mk == view else "")

        self.nt.setVisible(not M.live())
        self.modeBtn.hide()

        # 2x5 Annunciator Caution Light Bank
        for bank in (self.ann, self.annCenter):
            for k, lamp in bank.items():
                c = M.ann(k)
                st = c.split()[0] if c and not c.startswith(" ") else ""
                if ("flash" in c or (k == "misl" and "MAJOR" in c)) and not self.flash_on:
                    st = "dim"
                lamp.set_state(st)
                if k == "misl":
                    sk = str((M.APEX or {}).get("missile_seeker") or "").upper()
                    lamp.set_text("MISL " + sk if sk in ("IR", "EM", "CS") and st else "MISL")

        # Left Power Distribution Columns
        for s, _, field in dm.SYS:
            on = M.power(field)
            self.pb[s].set_base("on" if on is True else "off" if on is False else "")
            self.pb[s].set_led("on" if on is True else "off" if on is False else "")
            self.pb[s].setText("ON" if on is True else "OFF" if on is False else "ON / OFF")
        a = M.power("powerplants")
        self.pb_all.set_base("on" if a is True else "off" if a is False else "")
        self.pb_all.set_led("on" if a is True else "off" if a is False else "")

        # Right Utility Button LEDs
        gear = M.en(dm.V + "flight.state.gear")
        door = M.en(dm.V + "doors.openState")
        lights = bool(M.g(dm.V + "lightsEnabled"))
        spd_lim = M.avail(dm.V + "flight.settings.ifcsSpeedLimiter")
        self.utilBtns["gear"].set_led("on" if "DEPLOYED" in gear else ("warn" if "ING" in gear else ""))
        self.utilBtns["gear"].set_base("on" if "DEPLOYED" in gear else "")
        self.utilBtns["doors"].set_led("warn" if "OPENED" in door else "")
        self.utilBtns["doors"].set_base("warn" if "OPENED" in door else "")
        self.utilBtns["lights"].set_led("cyan" if lights else "")
        self.utilBtns["lights"].set_base("cyan" if lights else "")
        lamp_on = M.g(dm.V + "flight.settings.flightLightAmplification") is True
        self.utilBtns["lamp"].set_led("cyan" if lamp_on else "")
        self.utilBtns["lamp"].set_base("cyan" if lamp_on else "")
        self.utilBtns["spd_lim"].set_led("cyan" if spd_lim else "")
        self.utilBtns["spd_lim"].set_base("cyan" if spd_lim else "")

        # Flight toggles lit from live telemetry
        FS = dm.V + "flight.settings."
        vtol = M.en(dm.V + "flight.state.vtol")
        tgl = {
            "vtol": "DEPLOYED" in vtol,
            "coupled": M.avail(FS + "ifcsCoupled"),
            "gsafe": M.avail(FS + "ifcsGSafe"),
            "esp": M.avail(FS + "ifcsEsp"),
            "cruise": M.avail(FS + "ifcsCruiseMode"),
        }
        for tid, on in tgl.items():
            b = self.toggleBtns[tid]
            b.set_base("cyan" if on else "")
            b.set_led("cyan" if on else "")
        if "ING" in vtol:
            self.toggleBtns["vtol"].set_led("warn")

        # WPN / FC panel
        wp = M.weapons()
        pname = wp["preset_name"] or (f"PRESET {wp['preset_index'] + 1}" if wp["preset_index"] is not None else "PRESET —")
        set_text(self.wpnPreset, pname.upper())
        ws_ = wp["settings"]
        fc = {
            "gimbal": None if ws_["gimbals_locked"] is None else (not ws_["gimbals_locked"]),
            "stagger": ws_["staggered_fire"],
            "piptype": None if ws_["use_lag_pips"] is None else (not ws_["use_lag_pips"]),
            "precision": ws_["precision_lines"],
        }
        for cid, on in fc.items():
            b = self.fcChips[cid]
            if cid == "piptype":
                b.setText("LAG PIP" if ws_["use_lag_pips"] else ("LEAD PIP" if ws_["use_lag_pips"] is False else "LAG/LEAD PIP"))
            b.set_base("cyan" if on else "")
            b.set_led("cyan" if on else "")
        self.weaponRack.set_data(wp)

        # Countermeasures counts
        cm = M.countermeasures()
        d_txt = str(cm["decoy"]) if cm["decoy"] is not None else dm.DASH
        n_txt = str(cm["noise"]) if cm["noise"] is not None else dm.DASH
        set_text(self.cmCount, f"DECOY {d_txt}  ·  NOISE {n_txt}")
        self.update_cm_alert()

        # Speed Wall controls
        w = M.wall()
        self.calib.set_base("warn" if w["armed"] else "")
        self.calib.setText("BOOST TO MAX…" if w["armed"] else "CALIBRATE WALL")
        if not self.thr.isSliderDown() and (M.APEX.get("wall") or {}).get("threshold"):
            self.thr.blockSignals(True)
            self.thr.setValue(w["thr"])
            self.thr.blockSignals(False)
            self.thrV.setText(f"{w['thr']}%")

        # Center Holographic Ship MFD snapshot
        inst = M.inst()
        bpct, bcol = M.boost()
        sh_lvl, sh_faces = M.shield_faces()
        w_snap = dict(w)
        w_snap["max_num"] = (M.APEX.get("wall") or {}).get("max")
        snap = {
            "speed_txt": inst["spd"][0],
            "speed_num": M.num(dm.I + "speed"),
            "alt_txt": inst["alt"][0],
            "alt_num": M.num(dm.I + "altitude"),
            "ralt_txt": inst["ralt"][0],
            "ralt_num": M.num(dm.I + "radarAltitude"),
            "is_landed": M.g(dm.V + "flight.state.isLanded"),
            "vsi_txt": inst["vsi"][0],
            "vsi_num": M.num(dm.I + "verticalSpeedIndicator"),
            "gm_txt": inst["gm"][0],
            "gm_num": M.num(dm.I + "gMeter"),
            "hdg_txt": inst["hdg"][0] + ("°" if inst["hdg"][0] != dm.DASH else ""),
            "hdg_num": M.num(dm.I + "heading"),
            "den_txt": inst["den"][0],
            "den_num": M.num(dm.I + "atmosphericDensity"),
            "master_mode": M.master_mode(),
            "mode_label": M.mode_label(),
            "boost_pct": bpct if M.frac(dm.I + "boost.reserves") is not None else None,
            "boost_col": bcol,
            "boost_engaged": bool(M.g(dm.I + "boost.engaged")),
            "wall": w_snap,
            "hull": M.frac(dm.V + "health"),
            "armor": M.armor() if hasattr(M, "armor") else None,
            "h2_frac": M.frac(dm.I + "hydrogenFuel"),
            "qt_frac": M.frac(dm.I + "quantumFuel"),
            "shield_level": sh_lvl,
            "shield_faces": sh_faces,
            "shield_face_count": getattr(M, "shield_face_count", 0),
            "pwr_all": a,
            "pwr_weapons": M.power("weapons"),
            "pwr_engines": M.power("engines"),
            "pwr_shields": M.power("shieldGenerators"),
            "quantum": M.quantum(),
            "location": loc,
            "contract": M.contract(),
            "crimestat": M.g("actor.state.crimeStat"),
            "env": {**M.environment(), "gravity": M.vitals().get("gravity")},
            "flight_env": M.flight_env(),
            "chips": M.chips(),
        }
        self.shipMfd.set_snapshot(snap)
        self.bottomCards.set_snapshot(snap)
        self.navCard.set_snapshot(snap)
        self.fuelLeg.set_snapshot(snap)
        self.ribbon.set_snapshot(snap)
        fe = snap.get("flight_env") or {}
        self.ifcsPills["atmo"].set_value(fe.get("density"))
        self.ifcsPills["grav"].set_value(fe.get("grav_comp"))
        self.ifcsPills["wind"].set_value(fe.get("wind_comp"))
        self.compass.set_heading(snap["hdg_num"])

        # Betty / Config
        if not self.config.isHidden():
            self.config.refresh()
            self.config.refresh_ship()
        muted = bool(M.APEX.get("muted"))
        self.mute.set_base("off" if muted else "on")
        self.mute.setText("MUTED" if muted else "BETTY")

        # Flight / Mining / FPS view swap
        ship_view = not fps_mode
        self.flightWrap.setVisible(ship_view and not mining)
        show_fr = ship_view and not mining and M.power("powerplants") is not True
        if show_fr:
            self._place_flight_ready_overlay()
        self.flightReadyOverlay.setVisible(show_fr)
        self.pingBox.setVisible(mining)
        self.flightBank.setVisible(ship_view and not mining)
        self.mineBox.setVisible(mining)
        self.oreBox.setVisible(mining)
        self.jetBox.setVisible(mining)
        self.annBox.setVisible(mining)
        self.powerWrap.setVisible(ship_view)
        self.refresh_preset_bar()
        if not ship_view and not self.presetPanel.isHidden():
            self.presetPanel.close_panel()
        self.fpsLeft.setVisible(fps_mode)
        self.fpsCenter.setVisible(fps_mode)
        self.fpsRight.setVisible(fps_mode)
        set_text(self.rightTitle, "CAUTION & SYSTEMS BANK" if mining else (
            "ON-FOOT & UTILITY CONTROLS" if fps_mode else "SHIP SYSTEMS & FLIGHT TOGGLES"))
        if fps_mode:
            self.render_fps(loc)

        self.render_sig()
        pct, src = M.mining_power()
        self.mpSrc.setText(src)
        if pct is not None and time.monotonic() > self.mp_busy_until and not self.mp.is_down():
            self.mp.set_value(int(pct))
        set_text(self.ore, M.ore_html(P))


def single_instance() -> bool:
    if os.name != "nt":
        return True
    import ctypes
    k = ctypes.windll.kernel32
    single_instance.h = k.CreateMutexW(None, False, "Local\\ApexDynamicsNativeDash")
    return k.GetLastError() != 183


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--x", type=int, default=0)
    ap.add_argument("--y", type=int, default=1440)
    ap.add_argument("--w", type=int, default=2560)
    ap.add_argument("--h", type=int, default=720)
    ap.add_argument("--no-topmost", action="store_true")
    ap.add_argument("--snapshot", metavar="PNG", help="render offscreen, save a screenshot and exit")
    ap.add_argument("--after", type=float, default=4.0)
    ap.add_argument("--mode", help="with --snapshot: send this manual MODE first (FLIGHT/MINING)")
    ap.add_argument("--ore-json", help="with --snapshot: show this ore card (test data)")
    ap.add_argument("--sig-json", help="with --snapshot: show this ping-signature payload (test data)")
    ap.add_argument("--config", metavar="PRESET", help="with --snapshot: open the CONFIG panel")
    ap.add_argument("--pack", default="standard", help="with --config: sample line pack")
    ap.add_argument("--voice", default="kristin", help="with --config: sample voice")
    ap.add_argument("--pad", help="with --snapshot: open the manual pad and type these digits")
    a = ap.parse_args(argv)
    if a.snapshot:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    elif not single_instance():
        log("already running")
        return 0
    QGuiApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    app = QApplication(sys.argv[:1])
    app.setQuitOnLastWindowClosed(True)
    client = BridgeClient(f"ws://{a.host}:{a.port}/ws")
    w = NativeDash(client, (a.x, a.y, a.w, a.h), topmost=not a.no_topmost)
    if a.snapshot:
        w.prefs = {"mode": a.mode} if a.mode else {}
        w.resize(a.w, a.h)
        w.show()

        def shot():
            if a.ore_json:
                w.m.feed({"type": "ore", "ore": json.loads(Path(a.ore_json).read_text())})
            if a.sig_json:
                w.m.feed({"type": "meta", "meta": {"ore_ocr": True, "sig_trigger": "continuously in scan mode; ping fallback: V",
                                                    "sig_region": "whole screen"}})
                w.m.feed({"type": "sig", "sig": json.loads(Path(a.sig_json).read_text())})
            if a.config:
                import apex
                dis = apex.preset_disabled(a.config)
                if a.config == "custom":
                    dis = apex.preset_disabled("mining_quiet") + ["hull_25"]
                w.m.APEX.update({"muted": False, "betty": {"disabled": dis, "volume": 65, "preset": a.config,
                                                           "pack": a.pack, "voice": a.voice}})
                w.config.open()
            if a.pad:
                w.toggle_pad()
                for ch in a.pad:
                    w.sig_key(ch)
            w.render()
            for _ in range(5):
                app.processEvents()
            w.grab().save(a.snapshot)
            app.quit()
        QTimer.singleShot(int(a.after * 1000), shot)
    else:
        log(f"start (bridge {client.url})")
        w.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
