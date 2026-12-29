"""Apex Dash - CONTESTED ZONE MAPS panel for the Edge (native) dash.

Adds a "CZ MAPS" button to the top bar. The panel lets you pick a zone, flip
between its maps (annotated / clean / Terada), and zoom and pan with touch
(drag, pinch, double-tap) or the mouse (drag, wheel).

Map list: maps/cz/index.json (falls back to web/cz/index.json).
Images:   maps/cz/<file>      (falls back to web/cz/<file>).

Installed from NativeDash.__init__ with:
    try:
        import cz_maps_ui
        cz_maps_ui.install(self)
    except Exception as ex:
        log(f"contested zone maps unavailable: {ex}")
and re-placed from NativeDash.resizeEvent with cz_maps_ui.place_all(self).
"""
from __future__ import annotations

import json
from pathlib import Path

from PySide6.QtCore import Qt, QEvent, QPointF, QRectF, QTimer
from PySide6.QtGui import QColor, QImageReader, QPainter, QPixmap
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget)

HERE = Path(__file__).resolve().parent
MAX_ZOOM = 12.0


def maps_dir() -> Path:
    for d in (HERE / "maps" / "cz", HERE / "web" / "cz"):
        if (d / "index.json").is_file():
            return d
    return HERE / "maps" / "cz"


def load_index(directory: Path | None = None) -> dict:
    d = directory or maps_dir()
    try:
        data = json.loads((d / "index.json").read_text(encoding="utf-8"))
    except Exception:
        return {"zones": []}
    zones = []
    for z in data.get("zones") or []:
        if not isinstance(z, dict):
            continue
        floors = [f for f in (z.get("floors") or []) if isinstance(f, dict) and f.get("file")]
        if floors:
            z = dict(z)
            z["floors"] = floors
            zones.append(z)
    data["zones"] = zones
    return data


def image_path(filename: str, directory: Path | None = None) -> Path | None:
    name = Path(str(filename)).name
    for d in ([directory] if directory else []) + [HERE / "maps" / "cz", HERE / "web" / "cz"]:
        p = d / name
        if p.is_file():
            return p
    return None


def _btn(text, h=44, size=16):
    try:
        import nativedash as nd
        b = nd.Btn(text, cut=6.0)
    except Exception:
        b = QPushButton(text)
    b.setMinimumHeight(h)
    f = b.font()
    f.setPixelSize(size)
    f.setBold(True)
    b.setFont(f)
    return b


def _set_sel(b, on):
    try:
        b.set_base("cyan" if on else "")
    except Exception:
        b.setStyleSheet("background:#0d3a55;color:#e8fbff;" if on else "")


class MapCanvas(QWidget):
    """Zoomable / pannable image view. Touch: drag, pinch, double-tap. Mouse: drag, wheel, double-click."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WA_AcceptTouchEvents, True)
        self.setMouseTracking(False)
        self.pix = QPixmap()
        self.scale = 1.0
        self.fit_scale = 1.0
        self.off = QPointF(0, 0)
        self._drag = None
        self._pinch = None
        self._touch_active = False
        self._last_tap = 0.0
        self.message = ""
        self.setStyleSheet("background:#02050a;")

    def set_image(self, path: Path | None):
        self.pix = QPixmap()
        self.message = ""
        if path is None:
            self.message = "Map image not found"
        else:
            r = QImageReader(str(path))
            r.setAutoTransform(True)
            img = r.read()
            if img.isNull():
                self.message = "Map image could not be read"
            else:
                self.pix = QPixmap.fromImage(img)
        self.fit()

    def fit(self):
        if self.pix.isNull() or self.width() <= 0 or self.height() <= 0:
            self.update()
            return
        self.fit_scale = min(self.width() / self.pix.width(), self.height() / self.pix.height())
        self.scale = self.fit_scale
        self.off = QPointF(0, 0)
        self._clamp()
        self.update()

    def _clamp(self):
        iw, ih = self.pix.width() * self.scale, self.pix.height() * self.scale
        if iw <= self.width():
            x = (self.width() - iw) / 2
        else:
            x = min(0.0, max(self.width() - iw, self.off.x()))
        if ih <= self.height():
            y = (self.height() - ih) / 2
        else:
            y = min(0.0, max(self.height() - ih, self.off.y()))
        self.off = QPointF(x, y)

    def zoom_at(self, factor, center: QPointF | None = None):
        if self.pix.isNull():
            return
        if center is None:
            center = QPointF(self.width() / 2, self.height() / 2)
        new = max(self.fit_scale, min(self.fit_scale * MAX_ZOOM, self.scale * factor))
        r = new / self.scale if self.scale else 1.0
        self.off = QPointF(center.x() - (center.x() - self.off.x()) * r,
                           center.y() - (center.y() - self.off.y()) * r)
        self.scale = new
        self._clamp()
        self.update()

    def toggle_zoom(self, pos: QPointF):
        if self.scale > self.fit_scale * 1.05:
            self.fit()
        else:
            self.zoom_at(3.0, pos)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self.fit()

    def paintEvent(self, e):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor("#02050a"))
        if self.pix.isNull():
            p.setPen(QColor("#ffb62e"))
            f = p.font()
            f.setPixelSize(20)
            p.setFont(f)
            p.drawText(self.rect(), Qt.AlignCenter, self.message or "No map")
            return
        p.setRenderHint(QPainter.SmoothPixmapTransform, True)
        target = QRectF(self.off.x(), self.off.y(), self.pix.width() * self.scale, self.pix.height() * self.scale)
        p.drawPixmap(target, self.pix, QRectF(self.pix.rect()))

    # ---- mouse (Windows touch often arrives as synthesized mouse events)
    def mousePressEvent(self, e):
        if self._touch_active:
            return
        if e.button() == Qt.LeftButton:
            self._drag = (e.position(), QPointF(self.off))

    def mouseMoveEvent(self, e):
        if self._touch_active or self._drag is None:
            return
        start, off0 = self._drag
        d = e.position() - start
        self.off = QPointF(off0.x() + d.x(), off0.y() + d.y())
        self._clamp()
        self.update()

    def mouseReleaseEvent(self, e):
        self._drag = None

    def mouseDoubleClickEvent(self, e):
        if not self._touch_active:
            self.toggle_zoom(e.position())

    def wheelEvent(self, e):
        d = e.angleDelta().y()
        if d:
            self.zoom_at(1.2 if d > 0 else 1 / 1.2, e.position())
        e.accept()

    # ---- raw touch
    def event(self, e):
        t = e.type()
        if t in (QEvent.Type.TouchBegin, QEvent.Type.TouchUpdate, QEvent.Type.TouchEnd, QEvent.Type.TouchCancel):
            self._touch(e, t)
            e.accept()
            return True
        return super().event(e)

    def _touch(self, e, t):
        import time
        pts = [p.position() for p in e.points()]
        if t == QEvent.Type.TouchBegin:
            self._touch_active = True
        if t == QEvent.Type.TouchCancel:
            self._pinch = self._drag = None
            self._touch_active = False
            return
        if len(pts) >= 2:
            a, b = pts[0], pts[1]
            d = ((a.x() - b.x()) ** 2 + (a.y() - b.y()) ** 2) ** 0.5
            c = QPointF((a.x() + b.x()) / 2, (a.y() + b.y()) / 2)
            if self._pinch is None or t == QEvent.Type.TouchBegin:
                self._pinch = (d, QPointF(c))
            else:
                d0, c0 = self._pinch
                if d0 > 0:
                    self.zoom_at(d / d0, c)
                self.off = QPointF(self.off.x() + c.x() - c0.x(), self.off.y() + c.y() - c0.y())
                self._clamp()
                self.update()
                self._pinch = (d, QPointF(c))
            self._drag = None
        elif len(pts) == 1:
            self._pinch = None
            pos = pts[0]
            if t == QEvent.Type.TouchBegin or self._drag is None:
                self._drag = (QPointF(pos), QPointF(self.off))
                if t == QEvent.Type.TouchBegin:
                    now = time.monotonic()
                    if now - self._last_tap < 0.32:
                        self.toggle_zoom(pos)
                        self._last_tap = 0.0
                    else:
                        self._last_tap = now
            elif t == QEvent.Type.TouchUpdate:
                start, off0 = self._drag
                self.off = QPointF(off0.x() + pos.x() - start.x(), off0.y() + pos.y() - start.y())
                self._clamp()
                self.update()
        if t == QEvent.Type.TouchEnd:
            self._pinch = self._drag = None
            QTimer.singleShot(150, self._clear_touch)

    def _clear_touch(self):
        self._touch_active = False


class CzPanel(QFrame):
    def __init__(self, dash):
        super().__init__(dash)
        self.dash = dash
        self.setObjectName("czPanel")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setStyleSheet(
            "QFrame#czPanel{background:#04080f;border:2px solid #28e0ff;}"
            "QLabel{color:#cfe7ff;background:transparent;}")
        self.data = {"zones": []}
        self.zi = 0
        self.fi = 0
        self.zone_btns = []
        self.floor_btns = []

        root = QVBoxLayout(self)
        root.setContentsMargins(8, 6, 8, 6)
        root.setSpacing(6)

        head = QHBoxLayout()
        head.setSpacing(8)
        self.title = QLabel("CONTESTED ZONE MAPS")
        self.title.setStyleSheet("color:#8fe3ff;font-size:22px;font-weight:900;letter-spacing:2px;")
        self.sub = QLabel("")
        self.sub.setStyleSheet("color:#6f9fc4;font-size:15px;font-weight:700;")
        head.addWidget(self.title)
        head.addWidget(self.sub, 1)
        for text, fn, w in (("−", lambda: self.canvas.zoom_at(1 / 1.4), 64),
                            ("+", lambda: self.canvas.zoom_at(1.4), 64),
                            ("FIT", lambda: self.canvas.fit(), 80),
                            ("TIPS", self.toggle_tips, 90),
                            ("✕  CLOSE", self.close_panel, 140)):
            b = _btn(text, 46, 20)
            b.setFixedWidth(w)
            b.clicked.connect(fn)
            head.addWidget(b)
        root.addLayout(head)

        body = QHBoxLayout()
        body.setSpacing(8)
        left = QVBoxLayout()
        left.setSpacing(6)
        lab = QLabel("PICK A ZONE")
        lab.setStyleSheet("color:#6f9fc4;font-size:13px;font-weight:800;letter-spacing:2px;")
        left.addWidget(lab)
        left.setContentsMargins(0, 0, 0, 0)
        self.zone_box = QVBoxLayout()
        self.zone_box.setSpacing(6)
        left.addLayout(self.zone_box, 1)
        lw = QWidget()
        lw.setLayout(left)
        lw.setFixedWidth(300)
        lw.setStyleSheet("background:transparent;")
        body.addWidget(lw)

        right = QVBoxLayout()
        right.setSpacing(6)
        fl = QHBoxLayout()
        fl.setSpacing(6)
        self.prev_btn = _btn("◀", 46, 22)
        self.prev_btn.setFixedWidth(70)
        self.prev_btn.clicked.connect(lambda: self.step_floor(-1))
        self.next_btn = _btn("▶", 46, 22)
        self.next_btn.setFixedWidth(70)
        self.next_btn.clicked.connect(lambda: self.step_floor(1))
        fl.addWidget(self.prev_btn)
        self.floor_box = QHBoxLayout()
        self.floor_box.setSpacing(6)
        fl.addLayout(self.floor_box, 1)
        fl.addWidget(self.next_btn)
        right.addLayout(fl)

        self.canvas = MapCanvas(self)
        right.addWidget(self.canvas, 1)
        self.credit = QLabel("")
        self.credit.setStyleSheet("color:#6f9fc4;font-size:13px;")
        right.addWidget(self.credit)
        body.addLayout(right, 1)
        root.addLayout(body, 1)

        self.tips = QLabel("", self)
        self.tips.setWordWrap(True)
        self.tips.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        self.tips.setStyleSheet("QLabel{background:rgba(4,12,22,242);border:2px solid #28e0ff;color:#cfe7ff;"
                                "font-size:17px;padding:12px;}")
        self.tips.hide()
        self.hide()

    # ---- data / UI
    def reload(self):
        self.data = load_index()
        while self.zone_box.count():
            it = self.zone_box.takeAt(0)
            w = it.widget()
            if w is not None:
                w.deleteLater()
        self.zone_btns = []
        for i, z in enumerate(self.data["zones"]):
            b = _btn("", 60, 20)
            name = str(z.get("name") or z.get("id") or "?")
            sub = str(z.get("subtitle") or "")
            b.setText(name + ("\n" + sub if sub else ""))
            f = b.font()
            f.setPixelSize(16)
            b.setFont(f)
            b.clicked.connect(lambda _=False, i=i: self.show_zone(i, 0))
            self.zone_box.addWidget(b, 1)
            self.zone_btns.append(b)
        if not self.data["zones"]:
            self.canvas.set_image(None)
            self.canvas.message = "No contested zone maps found (maps/cz/index.json)"
            self.canvas.update()

    def show_zone(self, zi, fi=0):
        zones = self.data["zones"]
        if not zones:
            return
        self.zi = max(0, min(zi, len(zones) - 1))
        z = zones[self.zi]
        floors = z["floors"]
        self.fi = max(0, min(fi, len(floors) - 1))
        for i, b in enumerate(self.zone_btns):
            _set_sel(b, i == self.zi)
        while self.floor_box.count():
            it = self.floor_box.takeAt(0)
            w = it.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()
        self.floor_btns = []
        for i, f in enumerate(floors):
            label = str(f.get("name") or f"MAP {i + 1}")
            if len(floors) > 1:
                label += f"   ({i + 1}/{len(floors)})"
            b = _btn(label, 46, 17)
            b.clicked.connect(lambda _=False, i=i: self.show_zone(self.zi, i))
            self.floor_box.addWidget(b, 1)
            self.floor_btns.append(b)
            _set_sel(b, i == self.fi)
        self.prev_btn.setVisible(len(floors) > 1)
        self.next_btn.setVisible(len(floors) > 1)
        floor = floors[self.fi]
        self.title.setText(str(z.get("name") or ""))
        self.sub.setText(str(z.get("subtitle") or ""))
        ver = str(self.data.get("game_version") or "")
        self.credit.setText(str(floor.get("credit") or "") + ("   ·   " + ver if ver else "")
                            + "   ·   drag to move, pinch or double-tap to zoom")
        notes = z.get("notes") or []
        self.tips.setText(str(z.get("name") or "") + " TIPS\n\n" + "\n".join("•  " + str(n) for n in notes))
        self.canvas.set_image(image_path(floor["file"]))

    def step_floor(self, d):
        zones = self.data["zones"]
        if not zones:
            return
        n = len(zones[self.zi]["floors"])
        self.show_zone(self.zi, (self.fi + d) % n)

    def toggle_tips(self):
        if self.tips.isHidden():
            w = min(620, self.width() - 40)
            self.tips.setFixedWidth(w)
            self.tips.adjustSize()
            h = min(self.tips.sizeHint().height() + 10, self.height() - 90)
            self.tips.setGeometry(self.width() - w - 16, 62, w, h)
            self.tips.show()
            self.tips.raise_()
        else:
            self.tips.hide()

    # ---- panel
    def place(self):
        d = self.dash
        m = 6
        self.setGeometry(m, m, d.width() - 2 * m, d.height() - 2 * m)
        self.raise_()

    def open_panel(self):
        try:
            self.dash.close_drawers()
        except Exception:
            pass
        self.reload()
        self.place()
        self.show()
        self.raise_()
        if self.data["zones"]:
            self.show_zone(self.zi, self.fi)

    def close_panel(self):
        self.tips.hide()
        self.hide()

    def toggle(self):
        if self.isHidden():
            self.open_panel()
        else:
            self.close_panel()


def install(dash):
    dash.czPanel = CzPanel(dash)
    btn = _btn("CZ MAPS", 30, 14)
    btn.setObjectName("czMapsBtn")
    btn.setFixedSize(104, 32)
    btn.setToolTip("Contested Zone maps: Checkmate, Orbituary, Ruin Station, Supervisor, Executive Hangar")
    btn.clicked.connect(dash.czPanel.toggle)
    dash.czMapsBtn = btn
    hdr = getattr(dash, "hdrw", None)
    lay = hdr.layout() if hdr is not None else None
    placed = False
    anchor = getattr(dash, "logBtn", None) or getattr(dash, "quitBtn", None)
    if lay is not None and anchor is not None:
        idx = lay.indexOf(anchor)
        if idx >= 0:
            lay.insertWidget(idx, btn, 0)
            placed = True
    if not placed and lay is not None:
        lay.addWidget(btn, 0)
        placed = True
    if not placed:
        btn.setParent(dash)
        btn.move(dash.width() - 260, 8)
    btn.show()


def place_all(dash):
    p = getattr(dash, "czPanel", None)
    if p is not None and not p.isHidden():
        p.place()
