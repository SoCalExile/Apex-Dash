"""Mini Radar / NAV map for the main FLIGHT screen of Apex Dash (drawer redesign).

Compact heading-up radar drawn from the same VerseGuide snapshot the full NAV view uses:
PlanetFab terrain slice when the body has a map, otherwise a tactical range grid (space / no map),
a compass ring, the yellow YOU heading arrow, nearby QT markers, and the active Guide Me target
route with a compact turn cue ("◀ TURN LEFT 36° · 14.2 km").

Tapping the mini map opens the full NAV view.
"""
from __future__ import annotations

import math
import time

from PySide6.QtCore import Qt, QRectF, QPointF, QTimer
from PySide6.QtGui import QPainter, QColor, QPen, QFont, QPolygonF, QPainterPath


def _nd():
    import nativedash
    return nativedash


from PySide6.QtWidgets import QWidget
import dash_theme as T


class _DashHolder(QWidget):
    """NavMap looks up ``parent.dash`` to fetch PlanetFab terrain; give it one."""

    def __init__(self, dash):
        super().__init__(None)
        self.dash = dash


RADAR_RANGES_KM = (5.0, 25.0, 100.0)     # single cycle button: 5 -> 25 -> 100 -> 5
RADAR_RANGE_DEFAULT_KM = 25.0            # the mini radar's original fixed range


def normalize_radar_range(val) -> float:
    try:
        v = float(val)
    except Exception:
        return RADAR_RANGE_DEFAULT_KM
    for r in RADAR_RANGES_KM:
        if abs(v - r) < 1e-6:
            return r
    return RADAR_RANGE_DEFAULT_KM


def next_radar_range(cur) -> float:
    cur = normalize_radar_range(cur)
    i = RADAR_RANGES_KM.index(cur)
    return RADAR_RANGES_KM[(i + 1) % len(RADAR_RANGES_KM)]


def save_radar_range(km) -> bool:
    """Write only "radar_range_km" into native_dash.json, keeping every other key."""
    import json
    import os
    nd = _nd()
    path = nd.PREFS
    try:
        data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        if not isinstance(data, dict):
            raise ValueError("native_dash.json is not a JSON object")
        data["radar_range_km"] = int(km) if float(km).is_integer() else float(km)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(data), encoding="utf-8")
        os.replace(tmp, path)
        return True
    except Exception as ex:
        nd.log(f"radar range save failed: {ex}")
        return False


def make_mini_map(dash):
    nd = _nd()

    class MiniNavMap(nd.NavMap):
        RANGE_KM = 25.0

        def __init__(self, dash):
            self._holder = _DashHolder(dash)
            super().__init__(self._holder)
            self.dash = dash
            self.setObjectName("miniNav")
            self.setMinimumHeight(120)
            self.setMinimumWidth(160)
            self.setCursor(Qt.PointingHandCursor)
            self.setToolTip("Mini radar / NAV map - tap to open the full NAV view")
            self.zoom_sel = "25"
            self.range_km = self._load_range()
            self._range_btn_rect = None
            self.hdg_up = True
            self.painted_terrain = False
            self.painted_qt = 0
            self.painted_route = False
            self.cue_text = ""
            T.register(self, "radar")

        def _load_range(self):
            prefs = getattr(dash, "prefs", None)
            if not isinstance(prefs, dict):
                try:
                    prefs = nd.load_prefs()
                except Exception:
                    prefs = {}
            return normalize_radar_range((prefs or {}).get("radar_range_km", RADAR_RANGE_DEFAULT_KM))

        def cycle_range(self):
            self.range_km = next_radar_range(self.range_km)
            save_radar_range(self.range_km)
            prefs = getattr(self.dash, "prefs", None)
            if isinstance(prefs, dict):
                prefs["radar_range_km"] = int(self.range_km)
            self.update()
            return self.range_km

        def _draw_range_button(self, p, W, H):
            """One touch button in the lower-left corner showing the current range; tap to cycle."""
            bw, bh = 92.0, 42.0
            x, y = 10.0, H - bh - 30.0
            r = QRectF(x, y, bw, bh)
            self._range_btn_rect = r
            path = QPainterPath()
            c = 7.0
            path.moveTo(r.left() + c, r.top()); path.lineTo(r.right() - c, r.top())
            path.lineTo(r.right(), r.top() + c); path.lineTo(r.right(), r.bottom() - c)
            path.lineTo(r.right() - c, r.bottom()); path.lineTo(r.left() + c, r.bottom())
            path.lineTo(r.left(), r.bottom() - c); path.lineTo(r.left(), r.top() + c); path.closeSubpath()
            p.save()
            p.setPen(QPen(QColor("#28e0ff"), 1.8))
            p.setBrush(QColor(10, 52, 78, 235))
            p.drawPath(path)
            p.setFont(QFont(nd.UI_FONT, 13, QFont.Black))
            p.setPen(QColor("#e8fbff"))
            p.drawText(r, Qt.AlignCenter, f"{self.range_km:g} KM")
            p.restore()

        def mousePressEvent(self, e):
            rb = getattr(self, "_range_btn_rect", None)
            if rb is not None and rb.adjusted(-6, -6, 6, 6).contains(e.position()):
                self.cycle_range()
                e.accept()
                return
            r = getattr(self, "_posfix_rect", None)
            if r is not None and r.contains(e.position()):
                self._request_pos_fix()
                e.accept()
                return
            try:
                self.dash.open_nav_from_mini()
            except Exception as ex:
                nd.log(f"mini map tap failed: {ex}")
            e.accept()

        def _hdg(self, v):
            h = nd.vg_num(v.get("guide.heading_deg"))
            if h is None:
                h = nd.vg_num(self.hdg_fallback)
            return h

        def _cue(self, vg_all, v, dest):
            try:
                txt = nd.nav_cue_text(vg_all) if vg_all else ""
            except Exception:
                txt = ""
            kind = None
            try:
                kind = nd.nav_cue_parts(vg_all)[0] if vg_all else None
            except Exception:
                kind = None
            if txt:
                if kind == "left":
                    txt = "◀ " + txt
                elif kind == "right":
                    txt = txt + " ▶"
            elif dest:
                txt = "◆ " + str(v.get("route.to.name") or nd.L("TARGET"))
            col = "#ffb62e"
            try:
                if txt and vg_all:
                    col = nd.nav_cue_color(vg_all) or col
            except Exception:
                pass
            dist = v.get("guide.distance_text") or v.get("route.distance_text") or ""
            return txt, col, str(dist or "")

        def _draw_qrf(self, p, xy, cx, cy, R):
            """Flashing red QRF: <Callsign> pins from orgmates' panic beacons (clamped to the rim if far)."""
            self.painted_qrf = 0
            dash = getattr(self, "dash", None)
            if dash is None or not hasattr(dash, "active_qrf_pins"):
                return
            try:
                pins = dash.active_qrf_pins()
            except Exception:
                return
            for q in pins:
                try:
                    x, y = xy(float(q["lat"]), float(q["lon"]))
                except Exception:
                    continue
                dx, dy = x - cx, y - cy
                dd = math.hypot(dx, dy)
                lim = R - 22.0
                if getattr(self, "game_overlay", False) and dx > 0:
                    # keep the "QRF: <callsign>" label (drawn to the right of the pin) inside the overlay
                    lim = max(20.0, R - 22.0 - 70.0)
                if dd > lim and dd > 0:
                    x, y = cx + dx / dd * lim, cy + dy / dd * lim
                nd.draw_qrf_marker(p, x, y, str(q.get("label") or "QRF"), nd.qrf_flash_on(), big=False)
                self.painted_qrf += 1

        def _request_pos_fix(self):
            self._posfix_t = time.monotonic()
            self.update()
            QTimer.singleShot(4100, self.update)
            try:
                np_ = getattr(self.dash, "navPanel", None)
                if np_ is not None:
                    np_.pos_fix()
            except Exception as ex:
                nd.log(f"mini map pos fix failed: {ex}")

        def _paint_nofix(self, p, W, H, v, hdg):
            dash = self.dash
            snap = getattr(getattr(dash, "navCard", None), "snap", None) or {}
            pad = 12.0
            foot_h = 22.0
            # header (same as the radar view)
            p.setFont(QFont(nd.UI_FONT, 11, QFont.Bold))
            p.setPen(nd.C_CYAN)
            p.drawText(QRectF(8, 2, W * 0.55, 20), Qt.AlignLeft | Qt.AlignVCenter, (nd.L("MINIMAP") if getattr(self, "game_overlay", False) else nd.L("MINI RADAR") + "  ›  " + nd.L("NAV")))
            if hdg is not None:
                p.setFont(QFont(nd.MONO_FONT, 10, QFont.Bold))
                p.setPen(QColor("#bfe6ff"))
                p.drawText(QRectF(W * 0.45, 2, W * 0.55 - 8, 20), Qt.AlignRight | Qt.AlignVCenter,
                           f"HDG {int(round(hdg)) % 360:03d}°")
            y = 30.0
            # amber banner
            ban = QRectF(pad, y, W - 2 * pad, 64)
            p.setBrush(QColor(52, 32, 4, 215))
            p.setPen(QPen(QColor("#ffb62e"), 1.4))
            p.drawRoundedRect(ban, 5, 5)
            p.setFont(QFont(nd.UI_FONT, 17, QFont.Black))
            p.setPen(QColor("#ffd27a"))
            p.drawText(ban.adjusted(12, 4, -12, -30), Qt.AlignLeft | Qt.AlignVCenter, "⚠  " + nd.L("NO POSITION FIX"))
            p.setFont(QFont(nd.UI_FONT, 11, QFont.Bold))
            p.setPen(QColor("#e8cf9a"))
            p.drawText(ban.adjusted(12, 34, -12, -4), Qt.AlignLeft | Qt.AlignVCenter,
                       nd.L("Radar needs your location. Tap POS FIX below."))
            y = ban.bottom() + 10
            # big POS FIX button
            bt = QRectF(pad, y, W - 2 * pad, 84)
            busy = time.monotonic() - getattr(self, "_posfix_t", 0.0) < 4.0
            path = nd.chamfer_path(bt, 8.0)
            p.fillPath(path, QColor("#0e4a63") if busy else QColor("#0a3448"))
            p.setPen(QPen(nd.C_CYAN, 2.0))
            p.setBrush(Qt.NoBrush)
            p.drawPath(path)
            T.posfix_fx(p, path)
            self._fx_rect = bt.adjusted(-6, -6, 6, 6)
            p.setFont(QFont(nd.UI_FONT, 22, QFont.Black))
            p.setPen(QColor("#b8f6ff"))
            p.drawText(bt, Qt.AlignCenter, nd.L("REQUESTING FIX…") if busy else nd.L("TAP FOR POS FIX"))
            self._posfix_rect = bt
            y = bt.bottom() + 22
            limit = H - foot_h - 4

            def section(title, col):
                nonlocal y
                f_s = QFont(nd.UI_FONT, 12, QFont.Bold)
                f_s.setLetterSpacing(QFont.AbsoluteSpacing, 1.4)
                p.setFont(f_s)
                p.setPen(col)
                p.drawText(QRectF(pad + 2, y, W - 2 * pad, 20), Qt.AlignLeft | Qt.AlignVCenter, title)
                p.setPen(QPen(QColor("#13334b"), 1.0))
                p.drawLine(QPointF(pad, y + 23), QPointF(W - pad, y + 23))
                y += 30

            def line(text, font, col, h):
                nonlocal y
                if y + h > limit:
                    return
                p.setFont(font)
                p.setPen(col)
                fmx = p.fontMetrics()
                p.drawText(QRectF(pad + 2, y, W - 2 * pad - 4, h), Qt.AlignLeft | Qt.AlignVCenter,
                           fmx.elidedText(str(text), Qt.ElideRight, int(W - 2 * pad - 4)))
                y += h

            qt = snap.get("quantum") or {}
            qst = qt.get("state") or "STANDBY"
            qactive = qst not in ("OFF", "STANDBY", "IDLE", "—", "")
            if y + 80 < limit:
                section(nd.L("QUANTUM") + "  ·  " + str(qst),
                        nd.C_CYAN if qst == "TRAVELING" else (nd.C_AMBER if qactive else nd.C_MUTED))
                dest = qt.get("destination")
                line(("→ " + str(dest)) if dest else nd.L("No quantum route set"),
                     QFont(nd.UI_FONT, 21 if dest else 14, QFont.Bold), nd.C_TEXT if dest else nd.C_MUTED, 34)
                if qactive:
                    line(f"ETA {qt.get('eta_text') or '—'}   ·   DIST {qt.get('distance_text') or '—'}",
                         QFont(nd.MONO_FONT, 15, QFont.Bold), nd.C_CYAN, 28)
                    sp, cal = qt.get("spool"), qt.get("calibration")
                    qprog = cal if (qst == "ALIGNING" and cal is not None) else (
                        sp if sp is not None else (1.0 if qst == "TRAVELING" else 0.0))
                    if y + 12 < limit:
                        bar = QRectF(pad + 2, y + 3, W - 2 * pad - 4, 10)
                        p.setPen(Qt.NoPen)
                        p.setBrush(QColor("#0a2033"))
                        p.drawRect(bar)
                        if qprog:
                            p.setBrush(nd.C_CYAN if qst == "TRAVELING" else nd.C_AMBER)
                            p.drawRect(QRectF(bar.left(), bar.top(), bar.width() * min(1.0, qprog), bar.height()))
                        y += 16
                y += 22
            loc = snap.get("location") or {}
            if y + 60 < limit:
                section(nd.L("LAST KNOWN LOCATION"), QColor("#7fb2d6"))
                bc = loc.get("breadcrumb") or v.get("route.body_name") or ""
                line(bc or nd.L("Unknown - tap POS FIX"), QFont(nd.UI_FONT, 18, QFont.Bold),
                     nd.C_TEXT if bc else nd.C_MUTED, 30)
                if loc.get("jurisdiction"):
                    line("JURIS " + str(loc["jurisdiction"]) + ("   ·   ARMISTICE" if loc.get("armistice") else ""),
                         QFont(nd.MONO_FONT, 13, QFont.Bold), QColor("#bfe6ff"), 24)
                tname = v.get("route.to.name")
                if tname:
                    body = v.get("route.body_name")
                    line("◆ " + nd.L("NAV TARGET") + ": " + str(tname) + (f" ({body})" if body else ""),
                         QFont(nd.UI_FONT, 14, QFont.Bold), QColor("#ffb62e"), 26)
            p.setFont(QFont(nd.UI_FONT, 10, QFont.Bold))
            p.setPen(nd.C_MUTED)
            p.drawText(QRectF(6, H - foot_h, W - 12, foot_h - 2), Qt.AlignCenter, nd.L("Tap anywhere else to open NAV"))
            p.setPen(QPen(QColor("#1b5c7d"), 1.0))
            p.setBrush(Qt.NoBrush)
            p.drawRect(QRectF(0.5, 0.5, W - 1, H - 1))

        def paintEvent(self, _e):
            p = QPainter(self)
            p.setRenderHint(QPainter.Antialiasing, True)
            W, H = float(self.width()), float(self.height())
            T.fill_bg(p, self.rect(), self, QColor("#040a12"))
            self._hits, self._labels, self._avoid = [], [], []
            vg_all = self.vg if isinstance(self.vg, dict) else {}
            v = nd.vg_values(self.vg)
            slat, slon = nd.vg_num(v.get("spot.lat_deg")), nd.vg_num(v.get("spot.lon_deg"))
            dlat, dlon = nd.vg_num(v.get("route.to.lat_deg")), nd.vg_num(v.get("route.to.lon_deg"))
            ship = slat is not None and slon is not None
            dest = dlat is not None and dlon is not None
            hdg = self._hdg(v)
            self.painted_terrain = False
            self.painted_qt = 0
            self.painted_route = False
            if not ship:
                # Edge redesign: no fix -> show a POS FIX call to action + quantum / last-known info
                self.cue_text = ""
                self._paint_nofix(p, W, H, v, hdg)
                self._draw_range_button(p, W, H)
                p.end()
                return
            self._posfix_rect = None

            cue, cue_col, dist = self._cue(vg_all, v, dest)
            self.cue_text = cue
            head_h, foot_h = 24.0, (30.0 if cue else 20.0)
            area = QRectF(4, head_h, max(10.0, W - 8), max(10.0, H - head_h - foot_h))
            self._area = area
            cx, cy = area.center().x(), area.center().y()
            R = max(20.0, min(area.width(), area.height()) / 2.0 - 4.0)
            rot = hdg if hdg is not None else 0.0

            disc = QPainterPath()
            disc.addEllipse(QPointF(cx, cy), R, R)
            p.save()
            p.setClipPath(disc)
            p.fillPath(disc, QColor("#05111d"))
            ppk = (R - 16.0) / self.range_km
            th = math.radians(rot)
            cs, sn = math.cos(th), math.sin(th)
            try:
                Rm = nd.nav_radius_m(vg_all)
            except Exception:
                Rm = 1_000_000.0

            def xy(lat, lon):
                dx, dy = nd.nav_local_km(lat, lon, slat, slon, Rm)
                dx, dy = dx * cs - dy * sn, dx * sn + dy * cs
                return cx + dx * ppk, cy - dy * ppk

            if ship:
                img = None
                try:
                    img = self._terrain(vg_all)
                except Exception:
                    img = None
                if img is not None:
                    ext = R / ppk * 1.45
                    k = Rm / 1000.0 * math.pi / 180.0
                    cl = math.cos(math.radians(max(-89.0, min(89.0, slat))))
                    dlat_e = ext / k
                    dlon_e = ext / (k * max(0.05, cl))
                    p.save()
                    p.translate(cx, cy)
                    p.rotate(-rot)
                    lat_hi, lat_lo = min(90.0, slat + dlat_e), max(-90.0, slat - dlat_e)
                    if lat_hi > lat_lo:
                        try:
                            self._draw_terrain(p, img, slon - dlon_e, slon + dlon_e, lat_lo, lat_hi,
                                               lambda L_: (L_ - slon) * k * cl * ppk,
                                               lambda La: -(La - slat) * k * ppk, area)
                            self.painted_terrain = True
                        except Exception:
                            pass
                    p.restore()
                p.setBrush(Qt.NoBrush)
                for frac, lab_ in ((0.5, self.range_km / 2), (1.0, self.range_km)):
                    rr = (R - 16.0) * frac
                    p.setPen(QPen(QColor(127, 212, 255, 120), 1.2, Qt.DashLine if frac < 1 else Qt.SolidLine))
                    p.drawEllipse(QPointF(cx, cy), rr, rr)
                    p.setFont(QFont(nd.MONO_FONT, 8, QFont.Bold))
                    p.setPen(QColor("#7fb4d4"))
                    p.drawText(QRectF(cx + rr * 0.70 - 26, cy + rr * 0.70 - 8, 52, 16), Qt.AlignCenter, f"{lab_:g} km")
                p.setPen(QPen(QColor(60, 150, 200, 70), 1.0))
                p.drawLine(QPointF(cx, cy - R + 16), QPointF(cx, cy + R - 16))
                p.drawLine(QPointF(cx - R + 16, cy), QPointF(cx + R - 16, cy))

                try:
                    pois = self._pois_for_map(vg_all)
                except Exception:
                    pois = []
                for la, lo, pid, name, kind in pois:
                    if kind not in ("qt", "qtnear", "saved"):
                        continue
                    x, y = xy(la, lo)
                    if math.hypot(x - cx, y - cy) > R - 18:
                        continue
                    col = QColor("#ffd23c") if kind == "qtnear" else (QColor("#7fe6ff") if kind == "qt" else QColor("#b48cff"))
                    p.setPen(QPen(col, 1.6))
                    p.setBrush(QColor(col.red(), col.green(), col.blue(), 70))
                    s = 6.0
                    p.drawPolygon(QPolygonF([QPointF(x, y - s), QPointF(x + s, y), QPointF(x, y + s), QPointF(x - s, y)]))
                    self.painted_qt += 1

                if dest:
                    tx, ty = xy(dlat, dlon)
                    ddx, ddy = tx - cx, ty - cy
                    dd = math.hypot(ddx, ddy)
                    lim = R - 20
                    if dd > lim and dd > 0:
                        tx, ty = cx + ddx / dd * lim, cy + ddy / dd * lim
                    p.setPen(QPen(QColor("#ffb62e"), 2.2, Qt.DashLine))
                    p.drawLine(QPointF(cx, cy), QPointF(tx, ty))
                    p.setPen(QPen(QColor("#2a1c00"), 1.4))
                    p.setBrush(QColor("#ff9a2a"))
                    s = 8.0
                    p.drawPolygon(QPolygonF([QPointF(tx, ty - s), QPointF(tx + s, ty), QPointF(tx, ty + s), QPointF(tx - s, ty)]))
                    tname = str(v.get("route.to.name") or "")
                    if tname and math.hypot(tx - cx, ty - cy) > 48:
                        p.setFont(QFont(nd.UI_FONT, 9, QFont.Bold))
                        p.setPen(QColor("#ffd08a"))
                        ly = ty + 9 if ty < cy + R - 40 else ty - 25
                        # keep the label on the side away from the YOU arrow
                        lx = tx - 150 if tx > cx else tx + 10
                        p.drawText(QRectF(lx, ly, 140, 16), Qt.AlignRight if tx > cx else Qt.AlignLeft, tname[:18])
                    self.painted_route = True

                self._draw_qrf(p, xy, cx, cy, R)

                def rp(fwd, side):
                    return QPointF(cx + side, cy - fwd)
                p.setPen(QPen(QColor(255, 220, 90, 90), 4.0))
                p.setBrush(Qt.NoBrush)
                p.drawEllipse(QPointF(cx, cy), 12.0, 12.0)
                p.setBrush(QColor("#ffd23c"))
                p.setPen(QPen(QColor("#2a1c00"), 1.6))
                p.drawPolygon(QPolygonF([rp(15, 0), rp(-9, 9.5), rp(-4.5, 0), rp(-9, -9.5)]))
                p.setFont(QFont(nd.UI_FONT, 8, QFont.Bold))
                p.setPen(QColor("#ffe58a"))
                p.drawText(QRectF(cx - 30, cy + 15, 60, 14), Qt.AlignCenter, nd.L("YOU"))
            else:
                p.setBrush(Qt.NoBrush)
                for frac in (0.33, 0.66, 1.0):
                    p.setPen(QPen(QColor(127, 212, 255, 90), 1.1, Qt.DashLine))
                    p.drawEllipse(QPointF(cx, cy), (R - 16) * frac, (R - 16) * frac)
                p.setPen(QPen(QColor(60, 150, 200, 70), 1.0))
                p.drawLine(QPointF(cx, cy - R + 16), QPointF(cx, cy + R - 16))
                p.drawLine(QPointF(cx - R + 16, cy), QPointF(cx + R - 16, cy))
                p.setFont(QFont(nd.UI_FONT, 10, QFont.Bold))
                p.setPen(QColor("#7fb4d4"))
                p.drawText(QRectF(cx - R, cy + 22, 2 * R, 40), Qt.AlignHCenter | Qt.AlignTop | Qt.TextWordWrap,
                           nd.L("NO POSITION FIX") + "\n" + nd.L("Tap to open NAV"))
            T.radar_sweep(p, cx, cy, R)
            self._fx_rect = QRectF(cx - R - 2, cy - R - 2, 2 * R + 4, 2 * R + 4)
            p.restore()

            p.save()
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(QColor(60, 150, 200, 150), 1.4))
            p.drawEllipse(QPointF(cx, cy), R, R)
            for deg in range(0, 360, 10):
                ang = math.radians(deg - rot)
                major = deg % 30 == 0
                r1 = R - (8.0 if major else 4.0)
                p.setPen(QPen(QColor(150, 220, 255, 220 if deg % 90 == 0 else (150 if major else 90)), 1.4 if major else 1.0))
                p.drawLine(QPointF(cx + math.sin(ang) * r1, cy - math.cos(ang) * r1),
                           QPointF(cx + math.sin(ang) * R, cy - math.cos(ang) * R))
            p.setFont(QFont(nd.UI_FONT, 10, QFont.Bold))
            for deg, lab_ in ((0, "N"), (90, "E"), (180, "S"), (270, "W")):
                ang = math.radians(deg - rot)
                rr = R - 18.0
                x, y = cx + math.sin(ang) * rr, cy - math.cos(ang) * rr
                p.setPen(QColor("#ff6a4d") if deg == 0 else QColor("#bfe6ff"))
                p.drawText(QRectF(x - 10, y - 9, 20, 18), Qt.AlignCenter, lab_)
            tb = None
            try:
                tb = nd.vg_target_bearing(vg_all) if vg_all else None
            except Exception:
                tb = None
            if tb is not None:
                ang = math.radians(tb - rot)
                tx, ty = cx + math.sin(ang) * (R - 2.0), cy - math.cos(ang) * (R - 2.0)
                p.setPen(QPen(QColor("#3a2600"), 1.0))
                p.setBrush(QColor("#ffd23c"))
                p.drawPolygon(QPolygonF([
                    QPointF(tx - math.sin(ang) * 10, ty + math.cos(ang) * 10),
                    QPointF(tx + math.cos(ang) * 5, ty + math.sin(ang) * 5),
                    QPointF(tx - math.cos(ang) * 5, ty - math.sin(ang) * 5)]))
            p.setPen(Qt.NoPen)
            p.setBrush(QColor("#28e0ff"))
            p.drawPolygon(QPolygonF([QPointF(cx - 6, cy - R - 1), QPointF(cx + 6, cy - R - 1), QPointF(cx, cy - R + 9)]))
            p.restore()

            p.setFont(QFont(nd.UI_FONT, 11, QFont.Bold))
            p.setPen(nd.C_CYAN)
            p.drawText(QRectF(8, 2, W * 0.55, 20), Qt.AlignLeft | Qt.AlignVCenter, (nd.L("MINIMAP") if getattr(self, "game_overlay", False) else nd.L("MINI RADAR") + "  ›  " + nd.L("NAV")))
            body = str(v.get("spot.body_name") or v.get("route.body_name") or "")
            right = body.upper()
            if hdg is not None:
                right = (right + "  " if right else "") + f"HDG {int(round(hdg)) % 360:03d}°"
            p.setFont(QFont(nd.MONO_FONT, 10, QFont.Bold))
            p.setPen(QColor("#bfe6ff"))
            p.drawText(QRectF(W * 0.45, 2, W * 0.55 - 8, 20), Qt.AlignRight | Qt.AlignVCenter, right)

            fy = H - foot_h
            if cue:
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(8, 24, 38, 230))
                p.drawRoundedRect(QRectF(6, fy + 1, W - 12, foot_h - 4), 4, 4)
                f = QFont(nd.UI_FONT, 13, QFont.Black)
                p.setFont(f)
                p.setPen(QColor(cue_col))
                txt = cue + (f"   ·   {dist}" if dist else "")
                p.drawText(QRectF(8, fy, W - 16, foot_h - 2), Qt.AlignCenter, txt)
            else:
                p.setFont(QFont(nd.UI_FONT, 9, QFont.Bold))
                p.setPen(nd.C_MUTED)
                p.drawText(QRectF(6, fy, W - 12, foot_h - 2), Qt.AlignCenter, (nd.L("Tap " + f"{self.range_km:g}" + " KM to change range") if getattr(self, "game_overlay", False) else nd.L("Tap map to open NAV")))
            p.setPen(QPen(QColor("#1b5c7d"), 1.0))
            p.setBrush(Qt.NoBrush)
            p.drawRect(QRectF(0.5, 0.5, W - 1, H - 1))
            self._draw_range_button(p, W, H)
            p.end()

    return MiniNavMap(dash)
