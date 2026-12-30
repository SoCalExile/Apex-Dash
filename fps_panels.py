"""Apex Dash - FPS (on-foot) screen extras: vitals ring, animated heart-rate ECG, jurisdiction badge,
compact CrimeStat / aUEC chips, fixed-size kill feed, squad QRF panel and the in-game FPS minimap overlay.

Shared by the Edge native dash (nativedash.py). Pure display widgets: they only read data the dash already
has (telemetry snapshot, Game.log combat snapshot, QRF pins) and never send keys or touch the game.
"""
from __future__ import annotations

import math
import time

import overlays as ov

from PySide6.QtCore import Qt, QRectF, QPointF, QTimer, Signal
from PySide6.QtGui import QColor, QPen, QPainter, QFont, QPolygonF, QFontMetrics
from PySide6.QtWidgets import QWidget, QSizePolicy, QPushButton, QHBoxLayout, QVBoxLayout, QLabel

import dash_theme as THM

C_MUTED = QColor("#5d84a6")
C_TEXT = QColor("#dff6ff")
C_GREEN = "#2de88a"
C_AMBER = "#ffaa22"
C_RED = "#ff3b4e"
C_CYAN = "#28e0ff"

LOW_FRAC = 0.25          # ring value (health) at or below this fraction pulses
C_YELLOW = "#ffe14a"
C_ORANGE = "#ff8c1a"


def health_color(hp) -> str:
    """HEALTH ring color by health fraction: green above 60%, yellow 40-60%, orange above 25% up to
    40%, red at or below 25% (where the ring also pulses red)."""
    if not isinstance(hp, (int, float)):
        return C_MUTED.name()
    if hp <= LOW_FRAC:
        return C_RED
    if hp < 0.40:
        return C_ORANGE
    if hp <= 0.60:
        return C_YELLOW
    return C_GREEN
FOOT_MAYDAY = "HOLD MAYDAY · ON FOOT"
FLASH_S = 6.0            # jurisdiction badge flash duration after a change
ECG_FPS_MS = 33          # ~30 fps, only while the FPS view is visible and a heart rate is known
KILL_ROWS = 4            # kill feed shows the newest 4 lines, never more


def _nd():
    import nativedash
    return nativedash


def _fonts():
    nd = _nd()
    return nd.UI_FONT, nd.MONO_FONT


def _accent() -> QColor:
    try:
        if THM.on():
            return THM.col("accent")
    except Exception:
        pass
    return QColor(C_CYAN)


def _lab(p, rect, text, size=10, align=Qt.AlignLeft, color=None, spacing=1.6):
    ui, _ = _fonts()
    f = QFont(ui, size, QFont.Bold)
    f.setLetterSpacing(QFont.AbsoluteSpacing, spacing)
    p.setFont(f)
    p.setPen(color if color is not None else QColor("#7fa8c6"))
    p.drawText(rect, align | Qt.AlignVCenter, text)


def vitals_from_model(M) -> dict:
    """Pull the on-foot vitals the telemetry model exposes. Only real telemetry fields are returned:
    O2 (actor.vitals.oxygen), body temperature and heart rate. Suit temperature and suit air reserve
    are not in the 5.0 telemetry schema, so they are not shown at all."""
    vt = M.vitals() or {}
    ox = vt.get("oxygen") or {}
    return {
        "o2_frac": ox.get("frac"),
        "o2_current": ox.get("current"),
        "o2_max": ox.get("max"),
        "health_frac": (vt.get("health") or {}).get("frac"),
        "body_temp": (vt.get("body_temperature") or {}).get("current"),
        "heart": vt.get("heart_rate"),
    }


def hr_color(hr) -> str:
    if not isinstance(hr, (int, float)):
        return "#34506a"
    if hr > 150 or hr < 40:
        return C_RED
    if hr > 120:
        return C_AMBER
    return C_GREEN


# One heartbeat shape as (fraction of the beat, amplitude -1..1): flat, P, flat, Q, R, S, flat, T, flat.
ECG_SHAPE = ((0.00, 0.0), (0.12, 0.0), (0.18, 0.18), (0.24, 0.0), (0.34, 0.0), (0.38, -0.12),
             (0.42, 1.0), (0.46, -0.35), (0.50, 0.0), (0.62, 0.0), (0.70, 0.28), (0.78, 0.0), (1.00, 0.0))


def ecg_value(phase: float) -> float:
    ph = phase % 1.0
    for (a, va), (b, vb) in zip(ECG_SHAPE, ECG_SHAPE[1:]):
        if a <= ph <= b:
            t = 0.0 if b == a else (ph - a) / (b - a)
            return va + (vb - va) * t
    return 0.0


class EcgTrace(QWidget):
    """Scrolling ECG trace. The sweep speed follows the heart rate (beats per second = BPM / 60), so a
    higher BPM scrolls faster and shows beats closer together in time. Flat line when no HR data.
    Repaints at ~30 fps only while visible and while a heart rate is known."""

    BEAT_PX_AT_60 = 150.0     # pixels per beat at 60 BPM -> speed scales with BPM

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFocusPolicy(Qt.NoFocus)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setMinimumHeight(28)
        self.hr = None
        self._phase = 0.0          # beat phase at the right edge (the newest sample)
        self._last = time.monotonic()
        self._timer = QTimer(self)
        self._timer.setInterval(ECG_FPS_MS)
        self._timer.timeout.connect(self._tick)
        self.frames = 0

    def set_hr(self, hr):
        self.hr = float(hr) if isinstance(hr, (int, float)) and hr > 0 else None
        self._sync_timer()
        self.update()

    def active(self) -> bool:
        return self._timer.isActive()

    def _sync_timer(self):
        want = self.hr is not None and self.isVisible()
        if want and not self._timer.isActive():
            self._last = time.monotonic()
            self._timer.start()
        elif not want and self._timer.isActive():
            self._timer.stop()

    def showEvent(self, e):
        super().showEvent(e)
        self._sync_timer()

    def hideEvent(self, e):
        self._timer.stop()
        super().hideEvent(e)

    def _tick(self):
        if not self.isVisible() or self.hr is None:
            self._timer.stop()
            return
        now = time.monotonic()
        dt = max(0.0, min(0.25, now - self._last))
        self._last = now
        self._phase = (self._phase + dt * self.hr / 60.0) % 1000.0
        self.frames += 1
        self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        r = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        p.fillRect(r, QColor(2, 8, 14, 160))
        mid = r.center().y()
        # faint grid
        p.setPen(QPen(QColor(40, 120, 150, 40), 1.0))
        step = 16.0
        x = r.left()
        while x < r.right():
            p.drawLine(QPointF(x, r.top()), QPointF(x, r.bottom()))
            x += step
        p.drawLine(QPointF(r.left(), mid), QPointF(r.right(), mid))
        col = QColor(hr_color(self.hr))
        if self.hr is None:
            p.setPen(QPen(col, 2.0))
            p.drawLine(QPointF(r.left() + 2, mid), QPointF(r.right() - 2, mid))
            p.end()
            return
        beat_px = max(40.0, self.BEAT_PX_AT_60 * 60.0 / max(30.0, min(220.0, self.hr)))
        amp = r.height() * 0.40
        pts = []
        n = max(2, int(r.width()))
        for i in range(n + 1):
            x = r.left() + i
            beats_back = (r.right() - x) / beat_px
            v = ecg_value(self._phase - beats_back)
            pts.append(QPointF(x, mid - v * amp))
        glow = QColor(col)
        glow.setAlpha(60)
        p.setPen(QPen(glow, 5.0, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.drawPolyline(QPolygonF(pts))
        p.setPen(QPen(col, 2.0, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.drawPolyline(QPolygonF(pts))
        # bright sweep head at the right edge
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#ffffff"))
        p.drawEllipse(pts[-1], 2.6, 2.6)
        p.end()


class VitalsRing(QWidget):
    """VITALS card: big HEALTH ring on the left; BODY TEMP, HEART RATE and the animated ECG trace on the
    right. Only real telemetry fields are shown. The ring shows actor.vitals.health (the same field the
    PILOT VITALS health bar used) and pulses red when health is low. O2 is shown once, as the OXYGEN bar
    in PILOT VITALS."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFocusPolicy(Qt.NoFocus)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setFixedHeight(196)
        self.data: dict = {}
        self._pulse_t0 = time.monotonic()
        self._timer = QTimer(self)
        self._timer.setInterval(120)
        self._timer.timeout.connect(self._tick)
        self.ecg = EcgTrace(self)

    def set_data(self, d: dict):
        self.data = dict(d or {})
        self.ecg.set_hr(self.data.get("heart"))
        if self.low() and self.isVisible():
            if not self._timer.isActive():
                self._timer.start()
        elif self._timer.isActive():
            self._timer.stop()
        self.update()

    def low(self) -> bool:
        v = self.data.get("health_frac")
        return isinstance(v, (int, float)) and v <= LOW_FRAC

    def _tick(self):
        if not self.isVisible() or not self.low():
            self._timer.stop()
            return
        self.update()

    def hideEvent(self, e):
        self._timer.stop()
        super().hideEvent(e)

    def showEvent(self, e):
        super().showEvent(e)
        if self.low():
            self._timer.start()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._place_ecg()

    def _split(self):
        r = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        left_w = min(r.width() * 0.42, r.height() + 10)
        return r, left_w

    def _place_ecg(self):
        r, left_w = self._split()
        x = r.left() + left_w + 14
        w = r.right() - 14 - x
        top = r.top() + 28
        h = r.bottom() - 12 - top
        # ECG sits under the two readouts
        ey = top + h * 0.52
        self.ecg.setGeometry(int(x), int(ey), int(max(10, w)), int(max(10, r.bottom() - 12 - ey)))

    @staticmethod
    def _fmt_pct(f):
        return f"{round(f * 100)}%" if isinstance(f, (int, float)) else "--"

    def paintEvent(self, e):
        ui, mono = _fonts()
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        r, left_w = self._split()
        THM.card(p, r, self, 7.0)
        acc = _accent()
        _lab(p, QRectF(r.left() + 12, r.top() + 4, r.width() - 24, 20), "VITALS", 10, color=acc)
        d = self.data
        area = QRectF(r.left() + 6, r.top() + 26, left_w - 6, r.height() - 32)
        R = max(20.0, min(area.width(), area.height()) / 2.0 - 6)
        cx, cy = area.center().x(), area.center().y()
        hp = d.get("health_frac")
        low = self.low()
        pulse = 0.5 + 0.5 * math.sin((time.monotonic() - self._pulse_t0) * 2 * math.pi / 0.9) if low else 0.0
        ring_w = max(8.0, R * 0.16)
        track = QRectF(cx - R, cy - R, 2 * R, 2 * R)
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor("#0d2236"), ring_w, Qt.SolidLine, Qt.FlatCap))
        p.drawArc(track, 0, 360 * 16)
        if isinstance(hp, (int, float)):
            col = QColor(health_color(hp))   # green > yellow > orange > red as health drops
            if low:
                col = QColor(255, 59, 78, int(140 + 115 * pulse))
                halo = QColor(255, 59, 78, int(30 + 70 * pulse))
                p.setPen(QPen(halo, ring_w + 10 + 6 * pulse))
                p.drawArc(track, 0, 360 * 16)
            p.setPen(QPen(col, ring_w, Qt.SolidLine, Qt.FlatCap))
            p.drawArc(track, 90 * 16, -int(360 * 16 * max(0.0, min(1.0, hp))))
        p.setFont(QFont(mono, max(18, int(R * 0.52)), QFont.Bold))
        p.setPen(QColor(C_RED) if low else (QColor(health_color(hp)) if isinstance(hp, (int, float)) else C_MUTED))
        p.drawText(QRectF(cx - R, cy - R * 0.55, 2 * R, R * 0.8), Qt.AlignCenter, self._fmt_pct(hp))
        _lab(p, QRectF(cx - R, cy + R * 0.18, 2 * R, R * 0.32), "LOW HEALTH" if low else "HEALTH",
             max(8, int(R * (0.13 if low else 0.17))), Qt.AlignCenter, QColor(C_RED) if low else None,
             spacing=1.0 if low else 1.6)
        # divider
        dx = r.left() + left_w + 4
        p.setPen(QPen(QColor("#14354d"), 1.0))
        p.drawLine(QPointF(dx, r.top() + 30), QPointF(dx, r.bottom() - 12))
        # right side: BODY TEMP | HEART RATE, ECG underneath (child widget)
        x = r.left() + left_w + 14
        w = r.right() - 14 - x
        top = r.top() + 28
        h = r.bottom() - 12 - top
        rh = h * 0.50
        half = w / 2.0
        bt = d.get("body_temp")
        hr = d.get("heart")
        _lab(p, QRectF(x, top, half - 8, 18), "BODY TEMP", 10)
        tcol = C_TEXT if bt is None or 35.5 <= bt <= 38.5 else (C_AMBER if 34.0 <= bt <= 40.0 else C_RED)
        p.setFont(QFont(mono, 26, QFont.Bold))
        p.setPen(QColor(tcol) if isinstance(bt, (int, float)) else C_MUTED)
        p.drawText(QRectF(x, top + 18, half - 8, rh - 18), Qt.AlignLeft | Qt.AlignVCenter,
                   f"{bt:.1f}°C" if isinstance(bt, (int, float)) else "--")
        p.setPen(QPen(QColor("#14354d"), 1.0))
        p.drawLine(QPointF(x + half - 4, top + 4), QPointF(x + half - 4, top + rh - 6))
        _lab(p, QRectF(x + half + 8, top, half - 8, 18), "HEART RATE", 10)
        has_hr = isinstance(hr, (int, float)) and hr > 0
        p.setFont(QFont(mono, 26, QFont.Bold))
        p.setPen(QColor(hr_color(hr)) if has_hr else C_MUTED)
        txt = f"{round(hr)}" if has_hr else "--"
        p.drawText(QRectF(x + half + 8, top + 18, half - 8, rh - 18), Qt.AlignLeft | Qt.AlignVCenter, txt)
        if has_hr:
            adv = QFontMetrics(p.font()).horizontalAdvance(txt)
            p.setFont(QFont(mono, 11, QFont.Bold))
            p.drawText(QRectF(x + half + 12 + adv, top + 18, half - adv - 12, rh - 18),
                       Qt.AlignLeft | Qt.AlignVCenter, "BPM")
        p.end()


class CompactChip(QWidget):
    """Small one-line readout chip (CRIMESTAT / aUEC) for the FPS jurisdiction strip."""

    def __init__(self, label: str, parent=None):
        super().__init__(parent)
        self.setFocusPolicy(Qt.NoFocus)
        self.label = label
        self.value = "--"
        self.sub = ""
        self.col = C_CYAN
        self.setFixedHeight(40)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)

    def set(self, value, col=None, sub=""):
        self.value, self.sub = str(value), str(sub or "")
        self.col = col or C_CYAN
        self.updateGeometry()
        self.update()

    def sizeHint(self):
        from PySide6.QtCore import QSize
        ui, mono = _fonts()
        lw = QFontMetrics(QFont(ui, 10, QFont.Bold)).horizontalAdvance(self.label)
        vw = QFontMetrics(QFont(mono, 17, QFont.Bold)).horizontalAdvance(self.value + ("  " + self.sub if self.sub else ""))
        return QSize(int(lw + vw + 44), 40)

    def minimumSizeHint(self):
        return self.sizeHint()

    def paintEvent(self, e):
        ui, mono = _fonts()
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        r = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        THM.card(p, r, self, 6.0)
        lf = QFont(ui, 10, QFont.Bold)
        lf.setLetterSpacing(QFont.AbsoluteSpacing, 1.4)
        p.setFont(lf)
        p.setPen(QColor("#7fa8c6"))
        lw = QFontMetrics(lf).horizontalAdvance(self.label)
        p.drawText(QRectF(r.left() + 12, r.top(), lw + 4, r.height()), Qt.AlignLeft | Qt.AlignVCenter, self.label)
        p.setFont(QFont(mono, 17, QFont.Bold))
        p.setPen(QColor(self.col))
        txt = self.value + ("  " + self.sub if self.sub else "")
        p.drawText(QRectF(r.left() + lw + 24, r.top(), r.right() - lw - 36 - r.left(), r.height()),
                   Qt.AlignRight | Qt.AlignVCenter, txt)
        p.end()


def jurisdiction_state(loc: dict, extras: dict | None = None) -> dict:
    """{'armistice': bool, 'jurisdiction': str, 'lawless': bool|None}.
    lawless is True when the jurisdiction text says lawless / unclaimed / none, False when a jurisdiction
    is named, None when telemetry gives no jurisdiction at all."""
    loc = loc or {}
    arm = bool(loc.get("armistice")) or bool((extras or {}).get("armistice"))
    jur = str(loc.get("jurisdiction") or "").strip()
    law = None
    if jur:
        law = any(w in jur.lower() for w in ("lawless", "unclaimed", "no jurisdiction", "none"))
    return {"armistice": arm, "jurisdiction": jur, "lawless": law}


class JurisdictionBadge(QWidget):
    """Jurisdiction + CrimeStat badge. Flashes for a few seconds when entering / leaving armistice or
    when entering lawless space."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFocusPolicy(Qt.NoFocus)
        self.setFixedHeight(40)
        self.state = {"armistice": False, "jurisdiction": "", "lawless": None}
        self.crime = None
        self._prev = None
        self.flash_text = ""
        self.flash_col = C_AMBER
        self._flash_until = 0.0
        self._timer = QTimer(self)
        self._timer.setInterval(250)
        self._timer.timeout.connect(self._tick)

    def set_state(self, st: dict, crime):
        st = dict(st or {})
        prev = self._prev
        if prev is not None:
            if bool(st.get("armistice")) != bool(prev.get("armistice")):
                self._flash("ENTERING ARMISTICE" if st.get("armistice") else "LEAVING ARMISTICE",
                            C_GREEN if st.get("armistice") else C_AMBER)
            elif st.get("lawless") is True and prev.get("lawless") is not True:
                self._flash("ENTERING LAWLESS SPACE", C_RED)
        self._prev = st
        self.state = st
        self.crime = crime
        self.update()

    def _flash(self, text, col):
        self.flash_text, self.flash_col = text, col
        self._flash_until = time.monotonic() + FLASH_S
        self._timer.start()

    def flashing(self) -> bool:
        return time.monotonic() < self._flash_until

    def _tick(self):
        if not self.flashing():
            self._timer.stop()
        self.update()

    def paintEvent(self, e):
        ui, mono = _fonts()
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        r = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        st = self.state
        flash = self.flashing()
        on_phase = flash and int(time.monotonic() * 3) % 2 == 0
        path = THM.chamfer(r, 7.0)
        if flash and on_phase:
            c = QColor(self.flash_col)
            p.fillPath(path, QColor(c.red(), c.green(), c.blue(), 70))
            p.setPen(QPen(c, 2.4))
        else:
            THM.card(p, r, self, 7.0)
            p.setBrush(Qt.NoBrush)
        if flash and on_phase:
            p.setBrush(Qt.NoBrush)
            p.drawPath(path)
        x = r.left() + 12
        if flash:
            f = QFont(ui, 15, QFont.Black)
            f.setLetterSpacing(QFont.AbsoluteSpacing, 2.0)
            p.setFont(f)
            p.setPen(QColor(self.flash_col))
            p.drawText(QRectF(x, r.top(), r.width() * 0.62, r.height()), Qt.AlignLeft | Qt.AlignVCenter, self.flash_text)
        else:
            if st.get("armistice"):
                tag, col = "ARMISTICE", C_GREEN
            elif st.get("lawless") is True:
                tag, col = "LAWLESS", C_RED
            elif st.get("jurisdiction"):
                tag, col = st["jurisdiction"].upper(), C_CYAN
            else:
                tag, col = "--", "#5d84a6"
            _lab(p, QRectF(x, r.top(), 130, r.height()), "JURISDICTION", 10)
            f = QFont(ui, 16, QFont.Black)
            f.setLetterSpacing(QFont.AbsoluteSpacing, 1.6)
            p.setFont(f)
            p.setPen(QColor(col))
            p.drawText(QRectF(x + 118, r.top(), r.width() * 0.45, r.height()), Qt.AlignLeft | Qt.AlignVCenter, tag)
        # CrimeStat moved to the compact chip beside this badge (FPS strip)
        p.end()


class SquadPanel(QWidget):
    """Active QRF pins (org beacons + local / relay pin inbox): callsign, distance, bearing. Tap -> NAV."""

    tapped = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFocusPolicy(Qt.NoFocus)
        self.setCursor(Qt.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setMinimumHeight(90)
        self.pins: list = []
        self.setToolTip("Squad QRF calls - tap to open the NAV map")

    def set_pins(self, pins):
        self.pins = [q for q in (pins or []) if isinstance(q, dict)]
        self.update()

    def mousePressEvent(self, e):
        self.tapped.emit()
        e.accept()

    @staticmethod
    def _compass(b):
        if not isinstance(b, (int, float)):
            return ""
        names = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"]
        return names[int(((b % 360) + 22.5) // 45) % 8]

    def paintEvent(self, e):
        ui, mono = _fonts()
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        r = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        THM.card(p, r, self, 7.0)
        acc = _accent()
        _lab(p, QRectF(r.left() + 12, r.top() + 4, r.width() - 24, 20), "SQUAD · QRF CALLS", 10, color=acc)
        if self.pins:
            p.setFont(QFont(mono, 11, QFont.Bold))
            p.setPen(QColor(C_RED))
            p.drawText(QRectF(r.left() + 12, r.top() + 4, r.width() - 24, 20), Qt.AlignRight | Qt.AlignVCenter,
                       str(len(self.pins)))
        top = r.top() + 28
        if not self.pins:
            p.setFont(QFont(ui, 13, QFont.Bold))
            p.setPen(C_MUTED)
            p.drawText(QRectF(r.left() + 12, top, r.width() - 24, r.bottom() - top - 4), Qt.AlignCenter,
                       "No active QRF calls")
            p.end()
            return
        rh = 40.0
        n = max(1, int((r.bottom() - top - 4) // rh))
        flash_on = int(time.time() * 2) % 2 == 0
        for i, q in enumerate(self.pins[:n]):
            y = top + i * rh
            row = QRectF(r.left() + 8, y, r.width() - 16, rh - 5)
            p.fillPath(THM.chamfer(row, 5.0), QColor(58, 8, 14, 200))
            p.setPen(QPen(QColor(255, 59, 78, 230 if flash_on else 120), 1.4))
            p.setBrush(Qt.NoBrush)
            p.drawPath(THM.chamfer(row, 5.0))
            cs = str(q.get("callsign") or q.get("label") or "Pilot")
            p.setFont(QFont(ui, 15, QFont.Black))
            p.setPen(QColor("#ffd0d0"))
            p.drawText(row.adjusted(10, 0, -row.width() * 0.45, 0), Qt.AlignLeft | Qt.AlignVCenter, cs)
            bits = []
            if q.get("distance_text"):
                bits.append(str(q["distance_text"]))
            b = q.get("bearing_deg")
            if isinstance(b, (int, float)):
                bits.append(f"BRG {int(round(b)) % 360:03d}° {self._compass(b)}")
            p.setFont(QFont(mono, 14, QFont.Bold))
            p.setPen(QColor("#ffe9e9"))
            p.drawText(row.adjusted(row.width() * 0.4, 0, -10, 0), Qt.AlignRight | Qt.AlignVCenter,
                       "  ·  ".join(bits) if bits else "--")
        if len(self.pins) > n:
            p.setFont(QFont(ui, 10, QFont.Bold))
            p.setPen(C_MUTED)
            p.drawText(QRectF(r.left() + 12, r.bottom() - 16, r.width() - 24, 14), Qt.AlignRight | Qt.AlignVCenter,
                       f"+{len(self.pins) - n} more")
        p.end()


def _elide(fm: QFontMetrics, text: str, width: float) -> str:
    return fm.elidedText(str(text), Qt.ElideRight, max(10, int(width)))


def render_kill_feed(panel, snap):
    """Fixed-size FPS kill feed body: newest KILL_ROWS lines, one row each with fixed line height,
    long names elided to the panel width. Never changes the panel's size."""
    nd = _nd()
    L = nd.L
    snap = snap if isinstance(snap, dict) else None
    major = {"kill", "death", "ship_kill", "ship_loss", "nearby", "interdicted", "breach"}
    evs = [e for e in ((snap or {}).get("events") or []) if isinstance(e, dict) and e.get("kind") in major]
    body = panel.body
    ui, mono = _fonts()
    font = QFont(mono, 19, QFont.Bold)
    fm = QFontMetrics(font)
    avail = max(120.0, body.width() - 8.0)
    hg = (snap or {}).get("hot_grid") or {}
    rows_left = KILL_ROWS
    out = []
    row_h = 32
    if hg.get("active"):
        out.append(f"<div style='line-height:{row_h}px'><span style='color:#ff8a2a;font-weight:900'>HOT GRID · "
                   f"{int(hg.get('count') or 0)} {panel._esc(L('PVP'))}</span></div>")
        rows_left -= 1
    if not evs:
        msg = L("No combat events yet") if (snap or {}).get("log_found") else L("Waiting for Game.log")
        out.append(f"<div style='line-height:{row_h}px'><span style='color:#5d84a6'>{panel._esc(msg)}</span></div>")
    me = (snap or {}).get("player") or ""
    for e in evs[:rows_left]:
        tag, col = panel.KIND.get(e.get("kind"), ("NEAR", "#5d84a6"))
        kind = e.get("kind")
        tele = e.get("type") == "telemetry" or kind in ("missile_lock", "shield_hit", "hull_hit", "injury")
        killer = e.get("killer_display") or e.get("killer") or ""
        victim = e.get("victim_display") or e.get("victim") or ""
        ship = e.get("vehicle") or ""
        if kind == "interdicted":
            a, b = L("INTERDICTED"), ""
        elif tele:
            a, b = e.get("summary") or str(kind or "").replace("_", " ").upper(), ""
        elif kind == "ship_kill":
            a, b = killer or me or "?", ship or "?"
        elif kind == "ship_loss":
            a, b = killer or "?", ship or me or "?"
        elif kind == "nearby" and e.get("type") == "vehicle":
            tag, col = "HOT", "#ff6a2a"
            a, b = killer or "?", ship or victim or "?"
        elif kind == "nearby":
            a, b = killer or "?", victim or "?"
        elif kind == "death":
            a, b = killer or "?", victim or me or "?"
        elif kind == "kill":
            a, b = killer or me or "?", victim or "?"
        else:
            a, b = e.get("other_display") or e.get("other") or victim or "?", ""
        try:
            hhmm = time.strftime("%H:%M", time.localtime(float(e.get("ts_unix") or 0)))
        except Exception:
            hhmm = ""
        tag_txt = L(tag)
        fixed = fm.horizontalAdvance(tag_txt) + fm.horizontalAdvance("  · " + hhmm) + fm.horizontalAdvance(" → " if b else "") + 18
        room = max(40.0, avail - fixed)
        if b:
            a_txt = _elide(fm, a, room * 0.5)
            b_txt = _elide(fm, b, room - fm.horizontalAdvance(a_txt))
            txt = f"{a_txt} → {b_txt}"
        else:
            txt = _elide(fm, a, room)
        out.append(f"<div style='line-height:{row_h}px'><span style='color:{col};font-weight:800'>{panel._esc(tag_txt)}</span> "
                   f"<span style='color:#dff6ff'>{panel._esc(txt)}</span> "
                   f"<span style='color:#5d84a6'>· {hhmm}</span></div>")
    body.setStyleSheet(f"font-family:{mono};font-size:19px;color:#dff6ff;")
    body.setText("".join(out))


class FpsMapGameOverlay(ov.OverlayWindow):
    """In-game FPS minimap: a frameless, translucent, always-on-top window that floats over Star Citizen
    (borderless windowed) on the main monitor, exactly like the pop-out MFD overlays (same base class:
    Qt.Tool + WindowDoesNotAcceptFocus + ShowWithoutActivating, WS_EX_NOACTIVATE, click-through when locked,
    drag by the header / resize by the corner grip while unlocked, position saved in overlay_layout.json).

    The map itself is the existing heading-up mini radar (flight_minimap.make_mini_map): terrain, POIs,
    mission marker, QRF pins, YOU arrow and the 5 / 25 / 100 km range button. It is rendered into the
    overlay with the overlay opacity so the game shows through. Display only: never sends keys."""

    kind = "fpsmap"
    userClosed = Signal()

    def __init__(self, kind: str = "fpsmap", manager=None, dash=None):
        super().__init__("fpsmap", manager)
        self.dash = dash if dash is not None else getattr(manager, "dash", None)
        self.map = None
        try:
            import flight_minimap
            self.map = flight_minimap.make_mini_map(self.dash)
            self.map.game_overlay = True
            self.map.setParent(self)
            self.map.setAttribute(Qt.WA_TransparentForMouseEvents, True)
            self.map.setCursor(Qt.ArrowCursor)
            self.map.setToolTip("")
            self.map.hide()                      # rendered into this window's paintEvent instead
        except Exception as ex:
            try:
                _nd().log(f"FPS minimap overlay: mini map unavailable: {ex}")
            except Exception:
                pass
        self._place_map()

    def _map_rect(self) -> QRectF:
        r = QRectF(self.rect()).adjusted(1.0, 1.0, -1.0, -1.0)
        top = r.top() + (ov.HEADER_H if not self.locked else 18)
        return QRectF(r.left() + 8, top + 4, r.width() - 16, r.bottom() - top - 12)

    def _place_map(self):
        if self.map is None:
            return
        m = self._map_rect()
        self.map.resize(max(20, int(m.width())), max(20, int(m.height())))

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._place_map()

    def set_locked(self, locked: bool):
        super().set_locked(locked)
        self._place_map()

    def refresh(self, vg, hdg):
        if self.map is not None:
            self.map.set_vg(vg, hdg)
            self.update()

    def range_km(self):
        return getattr(self.map, "range_km", None)

    def _range_rect_in_self(self):
        rb = getattr(self.map, "_range_btn_rect", None) if self.map is not None else None
        if rb is None:
            return None
        m = self._map_rect()
        return QRectF(rb).translated(m.left(), m.top())

    def mousePressEvent(self, e):
        if self.locked or e.button() != Qt.LeftButton:
            return super().mousePressEvent(e)
        pos = e.position().toPoint()
        if self._in_close(pos):
            self.userClosed.emit()
            return
        rr = self._range_rect_in_self()
        if rr is not None and rr.adjusted(-6, -6, 6, 6).contains(e.position()) and not self._in_header(pos):
            try:
                self.map.cycle_range()
            except Exception:
                pass
            self.update()
            return
        if not self._in_header(pos) and not self._in_grip(pos):
            # body: drag the whole overlay
            self._drag_from = e.globalPosition().toPoint()
            self._drag_origin = self.pos()
            return
        super().mousePressEvent(e)

    def _theme_cols(self):
        acc, bg, edge = QColor(C_CYAN), QColor("#04080f"), QColor("#175a7a")
        try:
            if THM.on():
                acc = THM.col("accent")
                bg = QColor(THM.col("fill1"))
                edge = THM.col("edge")
        except Exception:
            pass
        return acc, bg, edge

    def paintEvent(self, e):
        from PySide6.QtGui import QPixmap
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        acc, bg, edge = self._theme_cols()
        r = QRectF(self.rect()).adjusted(1.0, 1.0, -1.0, -1.0)
        path = ov.chamfer_path(r, 10.0)
        c = QColor(bg)
        c.setAlphaF(self.opacity)
        p.fillPath(path, c)
        border = QColor(edge if self.locked else acc)
        border.setAlpha(150 if self.locked else 230)
        p.setPen(QPen(border, 1.6))
        p.setBrush(Qt.NoBrush)
        p.drawPath(path)
        head = QRectF(r.left(), r.top(), r.width(), ov.HEADER_H)
        if not self.locked:
            hb = QColor(acc)
            hb.setAlpha(40)
            p.save()
            p.setClipPath(path)
            p.fillRect(head, hb)
            p.restore()
            p.setPen(QPen(QColor(acc.red(), acc.green(), acc.blue(), 120), 1.0))
            p.drawLine(QPointF(r.left() + 2, r.top() + ov.HEADER_H), QPointF(r.right() - 2, r.top() + ov.HEADER_H))
            p.setPen(Qt.NoPen)
            p.setBrush(acc)
            for i in range(3):
                p.drawEllipse(QPointF(r.left() + 12 + i * 6, r.top() + ov.HEADER_H / 2), 1.6, 1.6)
            ov._text(p, head.adjusted(34, 0, -ov.HEADER_H - 4, 0), "FPS MINIMAP  ·  DRAG TO MOVE", acc, 12, spacing=1.6)
            cb = QRectF(r.right() - ov.HEADER_H + 5, r.top() + 5, ov.HEADER_H - 10, ov.HEADER_H - 10)
            p.setPen(QPen(QColor("#cfe8f5"), 1.4))
            p.drawLine(cb.topLeft(), cb.bottomRight())
            p.drawLine(cb.topRight(), cb.bottomLeft())
            p.setPen(QPen(acc, 1.4))
            bx, by = r.right() - 5, r.bottom() - 5
            for i in range(3):
                o = 4 + i * 5
                p.drawLine(QPointF(bx - o, by), QPointF(bx, by - o))
        else:
            ov._text(p, QRectF(r.left() + 12, r.top() + 3, r.width() - 24, 15), "FPS MINIMAP", acc, 10, spacing=1.6)
        m = self._map_rect()
        if self.map is not None and m.width() > 20 and m.height() > 20:
            self._place_map()
            pm = QPixmap(self.map.size())
            pm.fill(Qt.transparent)
            self.map.render(pm)
            p.save()
            p.setClipPath(path)
            # see-through: clear what the frame painted under the map, then draw the map faded by the
            # overlay opacity, so the game shows through the map itself
            p.setCompositionMode(QPainter.CompositionMode_Clear)
            p.fillRect(m, Qt.transparent)
            p.setCompositionMode(QPainter.CompositionMode_SourceOver)
            p.setOpacity(max(0.45, min(1.0, self.opacity)))
            p.drawPixmap(int(m.left()), int(m.top()), pm)
            p.restore()
        p.end()
