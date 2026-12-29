"""Apex Dash - Wave 2 ORG panel (PySide6), wired from nativedash.py with org_ui.install(dash).

  OrgPanel          drawer with 3 sub-tabs: BEACONS | INTERDICTIONS | FLEET / OPS
  OrgConfigPage     CONFIG -> ORG RELAY: relay status (same Discord sign-in as QRF), demo mode,
                    callsign, friends, interdiction alert lifetime
  InterdictNavBanner  non-intrusive heads-up line in the NAV view
  LiveInterdictBanner one-tap "FLAG FOR ORG" prompt when Game.log reports a quantum interdiction

Network calls run on a worker thread; results come back on the UI thread. Without a configured relay
the panel shows "Connect Relay in CONFIG" and runs in local DEMO mode so everything is usable offline.
"""
from __future__ import annotations

import threading
import time

from PySide6.QtCore import Qt, QObject, QTimer, Signal
from PySide6.QtWidgets import (QWidget, QLabel, QPushButton, QHBoxLayout, QVBoxLayout, QGridLayout, QFrame,
                               QLineEdit, QScrollArea, QStackedWidget, QSizePolicy)

import org_relay as org

try:
    import i18n
except Exception:                                   # pragma: no cover
    i18n = None

POLL_MS = 5000
LIVE_INTERDICT_WINDOW_S = 180.0


def L(text):
    try:
        import nativedash
        return nativedash.L(text)
    except Exception:
        return text


BTN_CSS = ("QPushButton{background:#0a2236;color:#dff6ff;border:1px solid #2a6a94;border-radius:4px;"
           "font-weight:800;font-size:15px;padding:4px 8px;}"
           "QPushButton:pressed{background:#1d5278;}"
           "QPushButton:disabled{color:#5d7a8c;border-color:#1d3a50;}"
           "QPushButton[on=\"1\"]{background:#0f4a3a;border-color:#3dff9a;color:#b8ffd9;}"
           "QPushButton[warn=\"1\"]{background:#4a3410;border-color:#ffb62e;color:#ffe3a8;}"
           "QPushButton[danger=\"1\"]{background:#4a1216;border-color:#ff5a3b;color:#ffd0c8;}")
EDIT_CSS = ("QLineEdit{background:#050d18;color:#dff8ff;border:1px solid #2a6a94;padding:3px 6px;font-size:15px;}")
CARD_CSS = "QFrame#orgCard{background:#07131f;border:1px solid #1e3a52;border-radius:5px;}"
TYPE_COLORS = {"MEDICAL": "#ff6b81", "REINFORCEMENTS": "#ffb62e", "MINING": "#c9a0ff", "FUEL": "#3dff9a"}


def _btn(text, h=38, parent=None):
    b = QPushButton(L(text), parent)
    b._src = text
    b.setFocusPolicy(Qt.NoFocus)
    b.setStyleSheet(BTN_CSS)
    b.setMinimumHeight(h)
    return b


def _flag(b, name, on):
    b.setProperty(name, "1" if on else "0")
    b.style().unpolish(b)
    b.style().polish(b)


def _lab(text="", css="color:#bfe9ff;font-size:14px;font-weight:700;", parent=None):
    l = QLabel(L(text) if text else "", parent)
    l._src = text
    l.setStyleSheet(css)
    return l


def _edit(placeholder, parent=None):
    e = QLineEdit(parent)
    e._ph = placeholder
    e.setPlaceholderText(L(placeholder))
    e.setStyleSheet(EDIT_CSS)
    e.setMinimumHeight(36)
    return e


def _clear(lay):
    while lay.count():
        it = lay.takeAt(0)
        w = it.widget()
        if w is not None:
            w.hide()
            w.setParent(None)
            w.deleteLater()
        elif it.layout() is not None:
            _clear(it.layout())


def _scroll(inner):
    sa = QScrollArea()
    sa.setWidgetResizable(True)
    sa.setFrameShape(QFrame.NoFrame)
    sa.setStyleSheet("QScrollArea{background:transparent;} QScrollArea > QWidget > QWidget{background:transparent;}")
    sa.setWidget(inner)
    return sa


def _card():
    f = QFrame()
    f.setObjectName("orgCard")
    f.setAttribute(Qt.WA_StyledBackground, True)
    f.setStyleSheet(CARD_CSS)
    v = QVBoxLayout(f)
    v.setContentsMargins(10, 6, 10, 6)
    v.setSpacing(4)
    return f, v


def _stars(avg):
    if avg is None:
        return L("no ratings yet")
    return "★ %.1f" % float(avg)


# --------------------------------------------------------------------------- background calls
class _Bridge(QObject):
    done = Signal(object)


def run_bg(owner, fn, done):
    """Run fn() on a daemon thread; call done(result) on the UI thread."""
    br = _Bridge(owner)

    def deliver(res):
        try:
            done(res)
        except RuntimeError:
            pass
    br.done.connect(deliver)

    def work():
        try:
            res = fn()
        except Exception as e:                       # never leak request details
            res = {"ok": False, "error": type(e).__name__}
        try:
            br.done.emit(res)
        except RuntimeError:
            pass
    threading.Thread(target=work, daemon=True).start()


# --------------------------------------------------------------------------- dash data helpers
def dash_snapshot(dash) -> dict:
    ship = ""
    try:
        ship = dash.current_ship_name() or ""
    except Exception:
        pass
    return org.telemetry_snapshot(getattr(dash, "m", None), getattr(dash, "vg", None),
                                  getattr(dash, "combat", None), ship)


def live_interdiction(dash):
    c = getattr(dash, "combat", None)
    itd = (c or {}).get("interdicted") if isinstance(c, dict) else None
    if not isinstance(itd, dict):
        return None
    ts = itd.get("ts_unix")
    try:
        if ts and time.time() - float(ts) > LIVE_INTERDICT_WINDOW_S:
            return None
    except (TypeError, ValueError):
        pass
    return itd


def guess_corridor(dash) -> tuple[str, str]:
    """Best guess of the QT corridor: current body/location -> quantum destination."""
    frm = to = ""
    try:
        q = dash.m.quantum() or {}
        to = str(q.get("destination") or q.get("dest") or "")
    except Exception:
        pass
    snap = dash_snapshot(dash)
    loc = snap.get("location") or {}
    frm = str(loc.get("body") or "")
    if not frm:
        try:
            h = (dash.m.location() or {}).get("hierarchy") or []
            frm = str(h[-1]) if h else ""
        except Exception:
            pass
    vg = getattr(dash, "vg", None)
    if not to and isinstance(vg, dict):
        to = str((((vg.get("route") or {}).get("to")) or {}).get("name") or "")
    return frm, to


# --------------------------------------------------------------------------- banners
class _TopBanner(QFrame):
    def __init__(self, dash, name, border="#ffb62e"):
        super().__init__(dash)
        self.dash = dash
        self.setObjectName(name)
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setStyleSheet("#%s{background:#1a1406;border:2px solid %s;border-radius:6px;}"
                           "QLabel{color:#ffe3a8;font-size:19px;font-weight:900;background:transparent;border:none;}"
                           % (name, border))
        self.hide()

    def place(self, y=54):
        w = min(self.dash.width() - 40, max(760, int(self.dash.width() * 0.6)))
        self.adjustSize()
        h = max(60, self.sizeHint().height())
        self.setGeometry((self.dash.width() - w) // 2, y, w, h)
        self.raise_()


class LiveInterdictBanner(_TopBanner):
    def __init__(self, dash):
        super().__init__(dash, "liveInterdictBanner", "#ff5a3b")
        h = QHBoxLayout(self)
        h.setContentsMargins(14, 8, 14, 8)
        self.text = QLabel("")
        self.text.setWordWrap(True)
        h.addWidget(self.text, 1)
        self.flagBtn = _btn("FLAG FOR ORG", 44)
        _flag(self.flagBtn, "danger", True)
        self.flagBtn.clicked.connect(self._flag)
        h.addWidget(self.flagBtn)
        self.hideBtn = _btn("DISMISS", 44)
        self.hideBtn.clicked.connect(self.hide)
        h.addWidget(self.hideBtn)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.hide)

    def ask(self, frm, to):
        route = (" " + frm + " ↔ " + to) if frm and to else ""
        self.text.setText(L("QUANTUM INTERDICTION DETECTED") + route + " — " + L("warn the org?"))
        self.show()
        self.place(124)
        self._timer.start(45000)

    def _flag(self):
        self.hide()
        panel = getattr(self.dash, "orgPanel", None)
        if panel is not None:
            panel.flag_live()


# --------------------------------------------------------------------------- ORG panel
class OrgPanel(QFrame):
    TABS = (("beacons", "BEACONS"), ("interdictions", "INTERDICTIONS"), ("fleet", "FLEET / OPS"))

    def __init__(self, dash, client: org.OrgClient):
        super().__init__(dash)
        self.dash = dash
        self.client = client
        self.setObjectName("orgPanel")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setStyleSheet("#orgPanel{background:#050c14;border:2px solid #2a6a94;border-radius:8px;}")
        self.data = {"beacons": [], "alerts": [], "party": None, "ops": []}
        self.busy = False
        self.rating_for = None
        self.rate_stars = 5
        self.rate_tag = ""
        self.btype = "MEDICAL"
        self.bvis = client.state.data.get("beacon_visibility", "ORG")
        self.threat = "MEDIUM"
        self.role = "PILOT"

        root = QVBoxLayout(self)
        root.setContentsMargins(12, 8, 12, 10)
        root.setSpacing(6)

        top = QHBoxLayout()
        title = _lab("ORG OPS", "color:#dff6ff;font-size:20px;font-weight:900;letter-spacing:.08em;")
        top.addWidget(title)
        self.status = _lab("", "color:#9fe3ff;font-size:14px;font-weight:800;")
        top.addWidget(self.status, 1)
        self.demoBtn = _btn("DEMO MODE", 34)
        self.demoBtn.setToolTip("Try the org features locally without the relay")
        self.demoBtn.clicked.connect(self.toggle_demo)
        top.addWidget(self.demoBtn)
        self.refreshBtn = _btn("REFRESH", 34)
        self.refreshBtn.clicked.connect(self.refresh)
        top.addWidget(self.refreshBtn)
        close = _btn("✕  CLOSE", 34)
        close.clicked.connect(self.hide)
        top.addWidget(close)
        root.addLayout(top)

        tabs = QHBoxLayout()
        self.tabBtns = {}
        for key, label in self.TABS:
            b = _btn(label, 40)
            b.clicked.connect(lambda _=False, k=key: self.show_tab(k))
            tabs.addWidget(b, 1)
            self.tabBtns[key] = b
        root.addLayout(tabs)

        self.msg = _lab("", "color:#ffb62e;font-size:14px;font-weight:800;")
        self.msg.setWordWrap(True)
        root.addWidget(self.msg)

        self.stack = QStackedWidget()
        self.stack.addWidget(self._beacons_page())
        self.stack.addWidget(self._interdictions_page())
        self.stack.addWidget(self._fleet_page())
        root.addWidget(self.stack, 1)
        self.show_tab("beacons")
        self.hide()

    # ---- geometry
    def place(self):
        d = self.dash
        w = min(d.width() - 60, 1500)
        h = d.height() - 70
        self.setGeometry((d.width() - w) // 2, 56, w, h)
        self.raise_()

    def toggle(self):
        if self.isHidden():
            self.place()
            self.show()
            self.raise_()
            self.refresh()
        else:
            self.hide()

    def show_tab(self, key):
        idx = [k for k, _ in self.TABS].index(key)
        self.stack.setCurrentIndex(idx)
        for k, b in self.tabBtns.items():
            _flag(b, "on", k == key)

    def say(self, text, ok=False):
        self.msg.setStyleSheet("color:%s;font-size:14px;font-weight:800;" % ("#3dff9a" if ok else "#ffb62e"))
        self.msg.setText(text)

    # ---- status / refresh
    def refresh_status(self):
        st = self.client.status()
        col = {"relay": "#3dff9a", "demo": "#ffb62e", "test": "#9fe3ff"}.get(st["mode"], "#ffb62e")
        txt = L(st["text"]) if st["mode"] != "offline" else L(org.OFFLINE_TEXT) + " · " + L("DEMO MODE (local only)")
        if st.get("last_error") and st["mode"] == "relay":
            txt += " · " + st["last_error"]
        self.status.setText(txt)
        self.status.setStyleSheet("color:%s;font-size:14px;font-weight:800;" % col)
        _flag(self.demoBtn, "on", bool(self.client.state.data.get("demo")))
        self.demoBtn.setVisible(st["mode"] != "offline")   # offline already runs the local demo
        cfg = getattr(self.dash, "config", None)
        page = getattr(cfg, "orgPage", None) if cfg is not None else None
        if page is not None and _alive(page):
            try:
                page.refresh()
            except RuntimeError:
                pass

    def toggle_demo(self):
        on = bool(self.client.state.data.get("demo"))
        self.client.state.update({"demo": not on})
        if not on:
            org.seed_demo(self.client.demo_store or org.demo_store())
        self.refresh()

    def refresh(self):
        if self.busy:
            return
        self.busy = True
        self.refresh_status()

        def work():
            if self.client.mode() in ("demo", "offline"):
                org.seed_demo(self.client.demo_store or org.demo_store())
            self._push_live()
            return self.client.snapshot_all()
        run_bg(self, work, self._refreshed)

    def _push_live(self):
        """Share my live snapshot with active beacon sessions and (if opted in) the party."""
        snap = dash_snapshot(self.dash)
        code = self.client.state.data.get("party_code")
        if code:
            body = {"ship": snap.get("ship") or ""}
            if self.client.state.data.get("share_fleet"):
                body.update({"shields": snap.get("shields"), "hull": snap.get("hull"), "mode": snap.get("mode"),
                             "location": snap.get("location")})
            self.client.party_push(body)
        for b in self.data.get("beacons") or []:
            if b.get("session"):
                self.client.beacon_telemetry(b["id"], snap.get("location"), snap.get("ship") or "")

    def _refreshed(self, res):
        self.busy = False
        if not isinstance(res, dict):
            return
        self.data = res
        if res.get("error"):
            self.say(str(res["error"]))
        self.refresh_status()
        self.render()
        update_nav_banner(self.dash)

    def render(self):
        self.render_beacons()
        self.render_interdictions()
        self.render_fleet()

    def _after(self, res, ok_text=""):
        if isinstance(res, dict) and res.get("ok"):
            self.say(L(ok_text) if ok_text else "", ok=True)
        else:
            self.say(str((res or {}).get("error") or L("Something went wrong")))
        self.busy = False
        self.refresh()

    def _do(self, fn, ok_text=""):
        if self.busy:
            return
        self.busy = True
        run_bg(self, fn, lambda res: self._after(res, ok_text))

    # ================================================================= BEACONS
    def _beacons_page(self):
        w = QWidget()
        h = QHBoxLayout(w)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(10)

        left = QFrame()
        lv = QVBoxLayout(left)
        lv.setContentsMargins(0, 0, 0, 0)
        lv.setSpacing(6)
        lv.addWidget(_lab("SEND A BEACON", "color:#9fe3ff;font-size:15px;font-weight:900;"))
        grid = QGridLayout()
        grid.setSpacing(6)
        self.typeBtns = {}
        for i, t in enumerate(org.BEACON_TYPES):
            b = _btn(t, 46)
            b.clicked.connect(lambda _=False, k=t: self.pick_type(k))
            grid.addWidget(b, i // 2, i % 2)
            self.typeBtns[t] = b
        lv.addLayout(grid)
        lv.addWidget(_lab("WHO CAN SEE IT"))
        vr = QHBoxLayout()
        self.visBtns = {}
        for v in org.VISIBILITIES:
            b = _btn(v, 38)
            b.clicked.connect(lambda _=False, k=v: self.pick_vis(k))
            vr.addWidget(b, 1)
            self.visBtns[v] = b
        lv.addLayout(vr)
        self.beaconNote = _edit("Short note (optional)")
        lv.addWidget(self.beaconNote)
        self.beaconWhere = _lab("", "color:#bfe9ff;font-size:13px;font-weight:700;")
        self.beaconWhere.setWordWrap(True)
        lv.addWidget(self.beaconWhere)
        send = _btn("BROADCAST BEACON", 52)
        _flag(send, "warn", True)
        send.clicked.connect(self.broadcast)
        lv.addWidget(send)
        lv.addStretch(1)
        left.setFixedWidth(380)
        h.addWidget(left)

        right = QWidget()
        rv = QVBoxLayout(right)
        rv.setContentsMargins(0, 0, 0, 0)
        rv.setSpacing(6)
        rv.addWidget(_lab("ACTIVE BEACONS", "color:#9fe3ff;font-size:15px;font-weight:900;"))
        self.beaconList = QVBoxLayout()
        self.beaconList.setSpacing(6)
        inner = QWidget()
        il = QVBoxLayout(inner)
        il.setContentsMargins(0, 0, 6, 0)
        il.addLayout(self.beaconList)
        il.addStretch(1)
        rv.addWidget(_scroll(inner), 1)
        h.addWidget(right, 1)
        self.pick_type(self.btype)
        self.pick_vis(self.bvis, save=False)
        return w

    def pick_type(self, t):
        self.btype = t
        for k, b in self.typeBtns.items():
            _flag(b, "on", k == t)

    def pick_vis(self, v, save=True):
        self.bvis = v
        for k, b in self.visBtns.items():
            _flag(b, "on", k == v)
        if save:
            self.client.state.update({"beacon_visibility": v})

    def _where_text(self):
        snap = dash_snapshot(self.dash)
        where = org.location_text(snap.get("location")) or L("no position fix")
        ship = snap.get("ship") or L("no ship")
        return L("Auto-filled") + ": " + ship + " · " + where

    def broadcast(self):
        snap = dash_snapshot(self.dash)
        note = self.beaconNote.text().strip()
        self._do(lambda: self.client.beacon_broadcast(self.btype, self.bvis, snap.get("location"),
                                                      snap.get("ship") or "", note), "Beacon sent")
        self.beaconNote.clear()

    def render_beacons(self):
        self.beaconWhere.setText(self._where_text())
        _clear(self.beaconList)
        rows = self.data.get("beacons") or []
        if not rows:
            self.beaconList.addWidget(_lab("No active beacons.", "color:#7fa6bf;font-size:14px;"))
            return
        for b in rows:
            self.beaconList.addWidget(self._beacon_card(b))

    def _beacon_card(self, b):
        f, v = _card()
        top = QHBoxLayout()
        t = str(b.get("type") or "")
        tl = QLabel(L(t))
        tl.setStyleSheet("color:%s;font-size:17px;font-weight:900;" % TYPE_COLORS.get(t, "#dff6ff"))
        top.addWidget(tl)
        who = str(b.get("owner_callsign") or "?")
        r = b.get("owner_rating") or {}
        meta = ("★ " + L("YOU")) if b.get("mine") else who
        if r.get("rating_count"):
            meta += "  " + _stars(r.get("rating_avg")) + " (%d)" % r["rating_count"]
        ml = QLabel(meta + "  ·  " + L(str(b.get("visibility") or "")) + "  ·  " + org.fmt_age(b.get("age_s")) + " " + L("ago"))
        ml.setStyleSheet("color:#bfe9ff;font-size:14px;font-weight:700;")
        top.addWidget(ml, 1)
        v.addLayout(top)
        bits = [x for x in (b.get("ship"), org.location_text(b.get("location")), b.get("note")) if x]
        if bits:
            d = QLabel(" · ".join(str(x) for x in bits))
            d.setWordWrap(True)
            d.setStyleSheet("color:#dff6ff;font-size:14px;")
            v.addWidget(d)

        sess = b.get("session")
        bid = b.get("id")
        if sess:
            line = (L("ACTIVE WITH") + " " + str(sess.get("partner_callsign") or "?")
                    + (" · " + str(sess.get("partner_ship")) if sess.get("partner_ship") else "")
                    + " · " + L("DISTANCE") + " " + org.fmt_distance(sess.get("distance_km")))
            sl = QLabel(line)
            sl.setStyleSheet("color:#3dff9a;font-size:15px;font-weight:900;")
            v.addWidget(sl)
            if self.rating_for == bid:
                v.addLayout(self._rating_row(bid))
            else:
                row = QHBoxLayout()
                row.addStretch(1)
                cb = _btn("CLOSE & RATE", 38)
                cb.clicked.connect(lambda _=False, k=bid: self.start_rating(k))
                row.addWidget(cb)
                v.addLayout(row)
            return f

        if b.get("mine"):
            apps = b.get("applicants") or []
            if not apps:
                v.addWidget(_lab("Waiting for responders…", "color:#7fa6bf;font-size:13px;"))
            for a in apps:
                row = QHBoxLayout()
                txt = str(a.get("callsign") or "?") + (" · " + a["ship"] if a.get("ship") else "")
                txt += "  " + _stars(a.get("rating_avg"))
                if a.get("rating_count"):
                    txt += " · %d " % a["rating_count"] + L("done")
                al = QLabel(txt)
                al.setStyleSheet("color:#dff6ff;font-size:14px;font-weight:700;")
                row.addWidget(al, 1)
                ab = _btn("ACCEPT", 36)
                _flag(ab, "on", True)
                uid = a.get("uid")
                ab.clicked.connect(lambda _=False, k=bid, u=uid: self._do(
                    lambda: self.client.beacon_accept(k, u), "Responder accepted"))
                row.addWidget(ab)
                v.addLayout(row)
            row = QHBoxLayout()
            row.addStretch(1)
            xb = _btn("CANCEL BEACON", 34)
            xb.clicked.connect(lambda _=False, k=bid: self._do(lambda: self.client.beacon_close(k), "Beacon cancelled"))
            row.addWidget(xb)
            v.addLayout(row)
        else:
            row = QHBoxLayout()
            n = int(b.get("applicants_count") or 0)
            row.addWidget(QLabel(("%d " % n + L("responders")) if n else ""), 1)
            if b.get("applied"):
                row.addWidget(_lab("APPLIED ✓", "color:#3dff9a;font-size:14px;font-weight:900;"))
            else:
                ap = _btn("APPLY", 38)
                _flag(ap, "on", True)
                ap.clicked.connect(lambda _=False, k=bid: self.apply(k))
                row.addWidget(ap)
            v.addLayout(row)
        return f

    def apply(self, bid):
        snap = dash_snapshot(self.dash)
        self._do(lambda: self.client.beacon_apply(bid, snap.get("ship") or "", snap.get("location")), "Applied")

    def start_rating(self, bid):
        self.rating_for = bid
        self.rate_stars = 5
        self.rate_tag = ""
        self.render_beacons()

    def _rating_row(self, bid):
        box = QVBoxLayout()
        sr = QHBoxLayout()
        sr.addWidget(_lab("RATE"))
        self._starBtns = []
        for n in range(1, 6):
            b = _btn("★", 36)
            b.setFixedWidth(48)
            _flag(b, "warn", n <= self.rate_stars)
            b.clicked.connect(lambda _=False, k=n: self._set_stars(k))
            sr.addWidget(b)
            self._starBtns.append(b)
        sr.addStretch(1)
        box.addLayout(sr)
        tr = QHBoxLayout()
        self._tagBtns = {}
        for tag in org.RATE_TAGS:
            b = _btn(tag, 34)
            _flag(b, "on", tag == self.rate_tag)
            b.clicked.connect(lambda _=False, k=tag: self._set_tag(k))
            tr.addWidget(b, 1)
            self._tagBtns[tag] = b
        box.addLayout(tr)
        br = QHBoxLayout()
        br.addStretch(1)
        skip = _btn("CLOSE WITHOUT RATING", 36)
        skip.clicked.connect(lambda _=False, k=bid: self.finish_close(k, None))
        br.addWidget(skip)
        ok = _btn("SUBMIT & CLOSE", 36)
        _flag(ok, "on", True)
        ok.clicked.connect(lambda _=False, k=bid: self.finish_close(k, self.rate_stars))
        br.addWidget(ok)
        box.addLayout(br)
        return box

    def _set_stars(self, n):
        self.rate_stars = n
        for i, b in enumerate(self._starBtns):
            _flag(b, "warn", i < n)

    def _set_tag(self, tag):
        self.rate_tag = "" if tag == self.rate_tag else tag
        for k, b in self._tagBtns.items():
            _flag(b, "on", k == self.rate_tag)

    def finish_close(self, bid, stars):
        tag = self.rate_tag if stars is not None else ""
        self.rating_for = None
        self._do(lambda: self.client.beacon_close(bid, stars, tag), "Beacon closed")

    # ================================================================= INTERDICTIONS
    def _interdictions_page(self):
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(6)
        v.addWidget(_lab("FLAG AN INTERDICTION BETWEEN TWO QT POINTS", "color:#9fe3ff;font-size:15px;font-weight:900;"))
        row = QHBoxLayout()
        row.setSpacing(6)
        self.fromEdit = _edit("FROM (e.g. Levski)")
        row.addWidget(self.fromEdit, 2)
        row.addWidget(_lab("↔", "color:#ffb62e;font-size:20px;font-weight:900;"))
        self.toEdit = _edit("TO (e.g. Nyx I)")
        row.addWidget(self.toEdit, 2)
        self.threatBtns = {}
        for t in org.THREATS:
            b = _btn(t, 36)
            b.clicked.connect(lambda _=False, k=t: self.pick_threat(k))
            row.addWidget(b, 1)
            self.threatBtns[t] = b
        v.addLayout(row)
        row2 = QHBoxLayout()
        row2.setSpacing(6)
        self.intNote = _edit("Note (optional, e.g. Mantis + fighters)")
        row2.addWidget(self.intNote, 3)
        self.liveBtn = _btn("FLAG LIVE INTERDICTION", 42)
        _flag(self.liveBtn, "danger", True)
        self.liveBtn.setToolTip("Fill FROM / TO from your current quantum route and flag it")
        self.liveBtn.clicked.connect(self.flag_live)
        row2.addWidget(self.liveBtn, 2)
        fb = _btn("FLAG INTERDICTION", 42)
        _flag(fb, "warn", True)
        fb.clicked.connect(self.flag_interdiction)
        row2.addWidget(fb, 2)
        v.addLayout(row2)
        self.pick_threat(self.threat)
        v.addWidget(_lab("ACTIVE ALERTS", "color:#9fe3ff;font-size:15px;font-weight:900;"))
        self.alertList = QVBoxLayout()
        self.alertList.setSpacing(6)
        inner = QWidget()
        il = QVBoxLayout(inner)
        il.setContentsMargins(0, 0, 6, 0)
        il.addLayout(self.alertList)
        il.addStretch(1)
        v.addWidget(_scroll(inner), 1)
        return w

    def pick_threat(self, t):
        self.threat = t
        for k, b in self.threatBtns.items():
            _flag(b, "warn", k == t)

    def flag_interdiction(self, live=False):
        frm, to = self.fromEdit.text().strip(), self.toEdit.text().strip()
        if not frm or not to:
            self.say(L("Enter both QT points (FROM and TO)"))
            self.show_tab("interdictions")
            if self.isHidden():
                self.toggle()
            return
        note = self.intNote.text().strip()
        self._do(lambda: self.client.interdiction_flag(frm, to, self.threat, note, live), "Interdiction flagged")
        self.intNote.clear()

    def flag_live(self):
        frm, to = guess_corridor(self.dash)
        if frm and not self.fromEdit.text().strip():
            self.fromEdit.setText(frm)
        if to and not self.toEdit.text().strip():
            self.toEdit.setText(to)
        if self.isHidden():
            self.place()
            self.show()
        self.show_tab("interdictions")
        if self.fromEdit.text().strip() and self.toEdit.text().strip():
            self.threat = "HIGH"
            self.pick_threat("HIGH")
            self.flag_interdiction(live=True)
        else:
            self.say(L("Check FROM / TO, then tap FLAG INTERDICTION"))

    def render_interdictions(self):
        _clear(self.alertList)
        rows = self.data.get("alerts") or []
        if not rows:
            self.alertList.addWidget(_lab("No active interdiction alerts.", "color:#7fa6bf;font-size:14px;"))
            return
        now = time.time()
        for a in rows:
            f, v = _card()
            row = QHBoxLayout()
            t = QLabel(org.interdiction_banner_text(a, now).replace("⚠ INTERDICTION · ", "⚠ "))
            t.setStyleSheet("color:#ffb62e;font-size:16px;font-weight:900;")
            t.setWordWrap(True)
            row.addWidget(t, 1)
            cb = _btn("CLEAR", 32)
            aid = a.get("id")
            cb.clicked.connect(lambda _=False, k=aid: self._do(lambda: self.client.interdiction_clear(k), "Alert cleared"))
            row.addWidget(cb)
            v.addLayout(row)
            bits = [x for x in (a.get("note"), (L("by") + " " + a["by"]) if a.get("by") else "",
                                L("expires in") + " " + org.fmt_age(a.get("expires_in_s"))) if x]
            d = QLabel(" · ".join(bits))
            d.setStyleSheet("color:#bfe9ff;font-size:13px;")
            v.addWidget(d)
            self.alertList.addWidget(f)

    # ================================================================= FLEET / OPS
    def _fleet_page(self):
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(6)
        row = QHBoxLayout()
        row.setSpacing(6)
        row.addWidget(_lab("PARTY", "color:#9fe3ff;font-size:15px;font-weight:900;"))
        self.partyEdit = _edit("Party code (e.g. APEX-42)")
        self.partyEdit.setFixedWidth(240)
        row.addWidget(self.partyEdit)
        jb = _btn("JOIN", 38)
        jb.clicked.connect(self.party_join)
        row.addWidget(jb)
        cb = _btn("CREATE PARTY", 38)
        _flag(cb, "on", True)
        cb.clicked.connect(lambda: self._do(lambda: self.client.party_create(), "Party created"))
        row.addWidget(cb)
        self.shareBtn = _btn("SHARE MY SHIP: OFF", 38)
        self.shareBtn.clicked.connect(self.toggle_share)
        row.addWidget(self.shareBtn)
        self.leaveBtn = _btn("LEAVE", 38)
        self.leaveBtn.clicked.connect(lambda: self._do(lambda: self.client.party_leave(), "Left party"))
        row.addWidget(self.leaveBtn)
        self.partyLbl = _lab("", "color:#3dff9a;font-size:15px;font-weight:900;")
        row.addWidget(self.partyLbl, 1)
        v.addLayout(row)

        self.wingRow = QHBoxLayout()
        self.wingRow.setSpacing(6)
        ww = QWidget()
        ww.setLayout(self.wingRow)
        ww.setFixedHeight(118)
        v.addWidget(ww)

        v.addWidget(_lab("ORG OPS", "color:#9fe3ff;font-size:15px;font-weight:900;"))
        orow = QHBoxLayout()
        orow.setSpacing(6)
        self.opTitle = _edit("Op title")
        orow.addWidget(self.opTitle, 3)
        self.opTime = _edit("Time (e.g. Sat 20:00)")
        orow.addWidget(self.opTime, 2)
        self.opRally = _edit("Rally point")
        orow.addWidget(self.opRally, 2)
        ob = _btn("CREATE OP", 38)
        _flag(ob, "on", True)
        ob.clicked.connect(self.op_create)
        orow.addWidget(ob, 1)
        v.addLayout(orow)
        rrow = QHBoxLayout()
        rrow.setSpacing(4)
        rrow.addWidget(_lab("MY ROLE"))
        self.roleBtns = {}
        for r in org.OP_ROLES:
            b = _btn(r, 34)
            b.clicked.connect(lambda _=False, k=r: self.pick_role(k))
            rrow.addWidget(b, 1)
            self.roleBtns[r] = b
        self.opShip = _edit("Ship (optional)")
        rrow.addWidget(self.opShip, 2)
        v.addLayout(rrow)
        self.pick_role(self.role)

        self.opList = QVBoxLayout()
        self.opList.setSpacing(6)
        inner = QWidget()
        il = QVBoxLayout(inner)
        il.setContentsMargins(0, 0, 6, 0)
        il.addLayout(self.opList)
        il.addStretch(1)
        v.addWidget(_scroll(inner), 1)
        return w

    def pick_role(self, r):
        self.role = r
        for k, b in self.roleBtns.items():
            _flag(b, "on", k == r)

    def party_join(self):
        code = self.partyEdit.text().strip()
        if not code:
            self.say(L("Enter a party code"))
            return
        self._do(lambda: self.client.party_join(code), "Joined party")

    def toggle_share(self):
        on = bool(self.client.state.data.get("share_fleet"))
        self.client.state.update({"share_fleet": not on})
        self.refresh()

    def op_create(self):
        title = self.opTitle.text().strip()
        if not title:
            self.say(L("Give the op a title"))
            return
        when, rally, role = self.opTime.text().strip(), self.opRally.text().strip(), self.role
        ship = self.opShip.text().strip() or dash_snapshot(self.dash).get("ship") or ""
        self._do(lambda: self.client.op_create(title, when, rally, "", role, ship), "Op created")
        self.opTitle.clear()

    def render_fleet(self):
        st = self.client.state.data
        code = st.get("party_code") or ""
        self.partyLbl.setText((L("PARTY") + " " + code) if code else L("Not in a party"))
        share = bool(st.get("share_fleet"))
        self.shareBtn.setText(L("SHARE MY SHIP: ON") if share else L("SHARE MY SHIP: OFF"))
        _flag(self.shareBtn, "on", share)
        self.shareBtn.setEnabled(bool(code))
        self.leaveBtn.setVisible(bool(code))
        _clear(self.wingRow)
        party = self.data.get("party") or {}
        members = party.get("members") or []
        if not code:
            self.wingRow.addWidget(_lab("Create or join a party to see wingman ship health.",
                                        "color:#7fa6bf;font-size:14px;"))
        elif not members:
            self.wingRow.addWidget(_lab("Waiting for wingmen…", "color:#7fa6bf;font-size:14px;"))
        for m in members[:8]:
            self.wingRow.addWidget(self._wing_card(m), 1)
        self.wingRow.addStretch(0)

        _clear(self.opList)
        ops = self.data.get("ops") or []
        if not ops:
            self.opList.addWidget(_lab("No ops yet.", "color:#7fa6bf;font-size:14px;"))
        for o in ops:
            self.opList.addWidget(self._op_card(o))

    def _wing_card(self, m):
        f, v = _card()
        name = str(m.get("callsign") or "?") + (" (" + L("YOU") + ")" if m.get("me") else "")
        n = QLabel(name + ("  · " + m["ship"] if m.get("ship") else ""))
        n.setStyleSheet("color:#dff6ff;font-size:15px;font-weight:900;")
        v.addWidget(n)
        sh, hu = m.get("shields"), m.get("hull")
        s = QLabel(L("SHD") + " " + ("—" if sh is None else "%d%%" % sh) + "   " + L("HULL") + " "
                   + ("—" if hu is None else "%d%%" % hu))
        bad = (sh is not None and sh < 25) or (hu is not None and hu < 50)
        s.setStyleSheet("color:%s;font-size:15px;font-weight:800;font-family:Consolas;" % ("#ff6b6b" if bad else "#3dff9a"))
        v.addWidget(s)
        loc = org.location_text(m.get("location"))
        mode = str(m.get("mode") or "")
        d = QLabel(" · ".join(x for x in (mode, loc) if x) or "—")
        d.setStyleSheet("color:#bfe9ff;font-size:13px;")
        v.addWidget(d)
        return f

    def _op_card(self, o):
        f, v = _card()
        oid = o.get("id")
        top = QHBoxLayout()
        head = str(o.get("title") or "")
        bits = [x for x in (o.get("time"), (L("rally") + " " + o["rally"]) if o.get("rally") else "",
                            (L("leader") + " " + o["leader"]) if o.get("leader") else "") if x]
        t = QLabel(head + ("   ·   " + " · ".join(bits) if bits else ""))
        t.setStyleSheet("color:#ffe3a8;font-size:16px;font-weight:900;")
        top.addWidget(t, 1)
        members = o.get("members") or []
        me = next((m for m in members if m.get("me")), None)
        ship = self.opShip.text().strip()
        if me is None:
            jb = _btn("JOIN AS", 34)
            role = self.role
            jb.setText(L("JOIN AS") + " " + L(role))
            jb.clicked.connect(lambda _=False, k=oid, r=role, s=ship: self._do(
                lambda: self.client.op_join(k, r, s), "Joined op"))
            top.addWidget(jb)
        else:
            if me.get("role") != self.role:
                cb = _btn("CHANGE ROLE", 34)
                role = self.role
                cb.setText(L("CHANGE ROLE") + " → " + L(role))
                cb.clicked.connect(lambda _=False, k=oid, r=role, s=ship or me.get("ship", ""): self._do(
                    lambda: self.client.op_join(k, r, s), "Role changed"))
                top.addWidget(cb)
            rb = _btn("READY ✓" if me.get("ready") else "NOT READY", 34)
            _flag(rb, "on", bool(me.get("ready")))
            rb.clicked.connect(lambda _=False, k=oid, r=not me.get("ready"): self._do(
                lambda: self.client.op_ready(k, r)))
            top.addWidget(rb)
            lb = _btn("LEAVE", 34)
            lb.clicked.connect(lambda _=False, k=oid: self._do(lambda: self.client.op_leave(k), "Left op"))
            top.addWidget(lb)
        if o.get("mine"):
            db = _btn("REMOVE OP", 34)
            db.clicked.connect(lambda _=False, k=oid: self._do(lambda: self.client.op_delete(k), "Op removed"))
            top.addWidget(db)
        v.addLayout(top)
        if members:
            parts = []
            for m in members:
                s = str(m.get("callsign") or "?") + " — " + L(str(m.get("role") or ""))
                if m.get("ship"):
                    s += " (" + m["ship"] + ")"
                s += " ✓" if m.get("ready") else ""
                parts.append(s)
            ml = QLabel("    ".join(parts))
            ml.setWordWrap(True)
            ml.setStyleSheet("color:#dff6ff;font-size:14px;")
            v.addWidget(ml)
        else:
            v.addWidget(_lab("No one signed up yet.", "color:#7fa6bf;font-size:13px;"))
        return f


# --------------------------------------------------------------------------- CONFIG -> ORG RELAY
class OrgConfigPage(QWidget):
    def __init__(self, dash, client: org.OrgClient):
        super().__init__()
        self.dash = dash
        self.client = client
        v = QVBoxLayout(self)
        v.setContentsMargins(8, 4, 8, 4)
        v.setSpacing(8)
        v.addWidget(_lab("ORG RELAY", "color:#dff6ff;font-size:18px;font-weight:900;"))
        hint = _lab("Org features use the same Org Relay URL and Discord sign-in as DISCORD QRF (CONFIG → ADD-ONS).",
                    "color:#9fbdd1;font-size:13px;")
        hint.setWordWrap(True)
        v.addWidget(hint)
        self.status = _lab("", "color:#9fe3ff;font-size:15px;font-weight:900;")
        self.status.setWordWrap(True)
        v.addWidget(self.status)
        row = QHBoxLayout()
        ob = _btn("OPEN ADD-ONS (CONNECT DISCORD)", 40)
        ob.clicked.connect(self.open_addons)
        row.addWidget(ob, 2)
        self.demoBtn = _btn("DEMO MODE", 40)
        self.demoBtn.clicked.connect(self.toggle_demo)
        row.addWidget(self.demoBtn, 1)
        op = _btn("OPEN ORG PANEL", 40)
        _flag(op, "on", True)
        op.clicked.connect(self.open_panel)
        row.addWidget(op, 1)
        v.addLayout(row)

        row2 = QHBoxLayout()
        row2.addWidget(_lab("CALLSIGN"))
        self.callEdit = _edit("Callsign shown to the org (optional)")
        self.callEdit.setText(client.state.data.get("callsign") or "")
        row2.addWidget(self.callEdit, 2)
        row2.addWidget(_lab("FRIENDS"))
        self.friendsEdit = _edit("Friends' callsigns, separated by commas")
        self.friendsEdit.setText(", ".join(client.state.data.get("friends") or []))
        row2.addWidget(self.friendsEdit, 3)
        sb = _btn("SAVE", 38)
        sb.clicked.connect(self.save)
        row2.addWidget(sb)
        v.addLayout(row2)

        row3 = QHBoxLayout()
        row3.addWidget(_lab("INTERDICTION ALERT LIFETIME"))
        self.ttlLbl = _lab("", "color:#ffe3a8;font-size:16px;font-weight:900;")
        minus = _btn("−", 36)
        minus.setFixedWidth(48)
        minus.clicked.connect(lambda: self.bump_ttl(-5))
        plus = _btn("+", 36)
        plus.setFixedWidth(48)
        plus.clicked.connect(lambda: self.bump_ttl(5))
        row3.addWidget(minus)
        row3.addWidget(self.ttlLbl)
        row3.addWidget(plus)
        row3.addStretch(1)
        v.addLayout(row3)
        self.saved = _lab("", "color:#3dff9a;font-size:13px;font-weight:800;")
        v.addWidget(self.saved)
        v.addStretch(1)
        self.refresh()

    def refresh(self):
        st = self.client.status()
        txt = L(st["text"]) if st["mode"] != "offline" else L(org.OFFLINE_TEXT) + " · " + L("DEMO MODE (local only)")
        if st["mode"] == "relay" and st.get("relay_url"):
            txt += " · " + st["relay_url"]
        self.status.setText(txt)
        _flag(self.demoBtn, "on", bool(self.client.state.data.get("demo")))
        self.ttlLbl.setText("%d min" % int(self.client.state.data.get("interdict_ttl_min", 30)))

    def open_addons(self):
        cfg = getattr(self.dash, "config", None)
        if cfg is not None and "addons" in getattr(cfg, "navBtns", {}):
            cfg.show_section("addons")

    def open_panel(self):
        p = getattr(self.dash, "orgPanel", None)
        if p is not None:
            if not self.dash.config.isHidden():
                self.dash.config.close_panel()
            if p.isHidden():
                p.toggle()

    def toggle_demo(self):
        p = getattr(self.dash, "orgPanel", None)
        if p is not None:
            p.toggle_demo()
        else:
            self.client.state.update({"demo": not self.client.state.data.get("demo")})
        self.refresh()

    def save(self):
        self.client.state.update({"callsign": self.callEdit.text(), "friends": self.friendsEdit.text()})
        self.saved.setText(L("Saved."))

    def bump_ttl(self, d):
        cur = int(self.client.state.data.get("interdict_ttl_min", 30))
        self.client.state.update({"interdict_ttl_min": cur + d})
        self.refresh()


# --------------------------------------------------------------------------- NAV heads-up
def update_nav_banner(dash):
    np_ = getattr(dash, "navPanel", None)
    if np_ is None:
        return
    panel = getattr(dash, "orgPanel", None)
    alerts = (getattr(panel, "data", None) or {}).get("alerts") or [] if panel is not None else []
    lbl = getattr(np_, "orgAlert", None)
    if lbl is None:
        if not alerts:
            return
        lbl = QLabel("")
        lbl.setObjectName("orgNavAlert")
        lbl.setAlignment(Qt.AlignCenter)
        lbl.setWordWrap(True)
        lbl.setStyleSheet("QLabel#orgNavAlert{color:#ffe3a8;background:#1a1406;border:1px solid #ffb62e;"
                          "border-radius:4px;font-size:14px;font-weight:900;padding:3px 6px;}")
        lay = np_.layout()
        mapcol = None
        # put it right under the zoom toolbar, above the map
        try:
            mapcol = lay.itemAt(0).layout()
        except Exception:
            mapcol = None
        (mapcol or lay).insertWidget(1, lbl)
        np_.orgAlert = lbl
    if alerts:
        now = time.time()
        txt = org.interdiction_banner_text(alerts[0], now)
        if len(alerts) > 1:
            txt += "   (+%d)" % (len(alerts) - 1)
        if lbl.text() != txt:
            lbl.setText(txt)
        lbl.show()
    else:
        lbl.hide()


# --------------------------------------------------------------------------- install / ticks
def install(dash, client: org.OrgClient | None = None):
    dash.orgClient = client or org.OrgClient()
    dash.orgPanel = OrgPanel(dash, dash.orgClient)
    dash.liveInterdictBanner = LiveInterdictBanner(dash)
    dash._org_seen_interdict = None
    hdr = getattr(dash, "ovlBtn", None) or getattr(dash, "cfgBtn", None)
    dash.orgBtn = _btn("ORG", 30)
    dash.orgBtn.setObjectName("orgBtn")
    dash.orgBtn.setFixedSize(64, 30)
    dash.orgBtn.setToolTip("Org ops: player beacons, interdiction alerts, party fleet health, op rosters")
    dash.orgBtn.clicked.connect(dash.orgPanel.toggle)
    placed = False
    if hdr is not None and hdr.parentWidget() is not None:
        lay = hdr.parentWidget().layout()
        idx = lay.indexOf(hdr) if lay is not None else -1
        if idx >= 0:
            lay.insertWidget(idx + 1, dash.orgBtn, 0)
            placed = True
    if not placed:
        dash.orgBtn.setParent(dash)
    cfg = getattr(dash, "config", None)
    if cfg is not None:
        try:
            cfg.orgPage = OrgConfigPage(dash, dash.orgClient)
            cfg.add_section("orgrelay", "ORG RELAY", cfg.orgPage)
        except Exception:
            pass
    dash._orgTimer = QTimer(dash)
    dash._orgTimer.timeout.connect(lambda: tick(dash))
    dash._orgTimer.start(POLL_MS)
    QTimer.singleShot(2500, lambda: tick(dash))


def _alive(obj) -> bool:
    """False when the Qt C++ object behind a widget was already deleted (Dash shutting down)."""
    if obj is None:
        return False
    try:
        import shiboken6
        return bool(shiboken6.isValid(obj))
    except Exception:
        return True


def tick(dash):
    panel = getattr(dash, "orgPanel", None)
    if not _alive(panel) or not _alive(dash):
        return
    try:
        panel.refresh()
    except RuntimeError:          # libshiboken: Internal C++ object already deleted
        return
    check_live_interdiction(dash)


def check_live_interdiction(dash):
    itd = live_interdiction(dash)
    if not itd:
        return
    key = itd.get("ts_unix") or itd.get("text")
    if key == getattr(dash, "_org_seen_interdict", None):
        return
    dash._org_seen_interdict = key
    frm, to = guess_corridor(dash)
    dash.liveInterdictBanner.ask(frm, to)


def place_all(dash):
    p = getattr(dash, "orgPanel", None)
    if p is not None and not p.isHidden():
        p.place()
    b = getattr(dash, "liveInterdictBanner", None)
    if b is not None and not b.isHidden():
        b.place(124)
