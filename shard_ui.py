"""Apex Dash - SHARDS view (PySide6): live shard pill + Shard-Hop Checklist + Active Org Shards.

Wired from nativedash.py with shard_ui.install(dash). Data comes from the bridge:
  GET  /api/shards            current shard, repeat warning, personal checklist, active org shards
  POST /api/shards/tag        {shard_id, status: visited|good|avoid, note}
  POST /api/shards/clear      {shard_id?}  one entry, or the whole checklist (fresh shard-hop run)
Nothing to set up: the shard is read from Game.log automatically.
"""
from __future__ import annotations

import threading
import time

from PySide6.QtCore import Qt, QTimer, QObject, Signal
from PySide6.QtWidgets import (QWidget, QLabel, QPushButton, QHBoxLayout, QVBoxLayout, QFrame, QScrollArea,
                               QLineEdit, QSizePolicy)

POLL_MS = 4000
STATUS_NEXT = {"visited": "good", "good": "avoid", "avoid": "visited"}
STATUS_COLOR = {"visited": ("#bfe9ff", "#0a2236", "#2a6a94"),
                "good": ("#0b1a12", "#3dff9a", "#7dffbf"),
                "avoid": ("#ffffff", "#c8202f", "#ff6b78")}


def L(text):
    try:
        import nativedash
        return nativedash.L(text)
    except Exception:
        return text


def _btn(text, h=34, w=None):
    b = QPushButton(L(text))
    b._src = text
    b.setFocusPolicy(Qt.NoFocus)
    b.setMinimumHeight(h)
    if w:
        b.setFixedWidth(w)
    b.setStyleSheet(
        "QPushButton{background:#0a2236;color:#dff6ff;border:1px solid #2a6a94;border-radius:4px;"
        "font-size:14px;font-weight:800;padding:2px 10px;}"
        "QPushButton:pressed{background:#14405e;}"
        "QPushButton[on=\"1\"]{background:#1d5f86;border-color:#7fd4ff;}"
        "QPushButton[tone=\"good\"]{background:#0d3d26;border-color:#3dff9a;color:#b6ffcf;}"
        "QPushButton[tone=\"avoid\"]{background:#4a0d14;border-color:#ff5a68;color:#ffd0d4;}"
        "QPushButton[tone=\"warn\"]{background:#3d2a06;border-color:#ffb62e;color:#ffe0a0;}")
    return b


def _lab(text="", css="color:#bfe9ff;font-size:14px;font-weight:700;"):
    l = QLabel(L(text) if text else "")
    l._src = text
    l.setStyleSheet(css)
    return l


def _tone(b, tone):
    b.setProperty("tone", tone)
    b.style().unpolish(b)
    b.style().polish(b)


def ago_text(seconds) -> str:
    try:
        s = max(0, float(seconds))
    except Exception:
        return ""
    if s < 60:
        return L("just now")
    if s < 3600:
        return f"{int(s // 60)} " + L("min ago")
    if s < 86400:
        h = int(s // 3600)
        m = int((s % 3600) // 60)
        return f"{h}h {m:02d}m " + L("ago") if m else f"{h}h " + L("ago")
    return f"{int(s // 86400)}d " + L("ago")


def _friendly(d) -> str:
    """Friendly shard name (from the GAME SERVER QUEUE dialog) if the record carries one."""
    if not isinstance(d, dict):
        return ""
    return str(d.get("friendly_name") or "").strip()


def _loc_text(loc) -> str:
    if isinstance(loc, dict):
        return str(loc.get("text") or loc.get("body") or "")
    return str(loc or "")


class _Bridge(QObject):
    done = Signal(object, object)


class ShardsPanel(QFrame):
    def __init__(self, dash):
        super().__init__(dash)
        self.dash = dash
        self.setObjectName("shardsPanel")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setStyleSheet("#shardsPanel{background:#050c14;border:2px solid #2a6a94;border-radius:8px;}")
        self.data: dict = {}
        self.selected = ""
        self.confirm_clear = False

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 8, 14, 10)
        root.setSpacing(6)

        top = QHBoxLayout()
        top.addWidget(_lab("SHARDS", "color:#dff6ff;font-size:20px;font-weight:900;letter-spacing:.08em;"))
        self.hint = _lab("Shard-hop checklist: every shard you join is ticked automatically.",
                         "color:#8fc6e6;font-size:14px;font-weight:700;")
        top.addWidget(self.hint, 1)
        self.refreshBtn = _btn("REFRESH", 32)
        self.refreshBtn.clicked.connect(lambda: refresh(self.dash, org=True))
        top.addWidget(self.refreshBtn)
        close = _btn("✕  CLOSE", 32)
        close.clicked.connect(self.hide)
        top.addWidget(close)
        root.addLayout(top)

        cols = QHBoxLayout()
        cols.setSpacing(10)
        left = QVBoxLayout()
        left.setSpacing(6)

        # ---- current shard banner
        self.banner = QFrame()
        self.banner.setObjectName("shardBanner")
        self.banner.setAttribute(Qt.WA_StyledBackground, True)
        bl = QHBoxLayout(self.banner)
        bl.setContentsMargins(14, 8, 12, 8)
        bl.setSpacing(14)
        cur = QVBoxLayout()
        cur.setSpacing(0)
        self.curCap = _lab("CURRENT SHARD", "color:#8fc6e6;font-size:12px;font-weight:900;letter-spacing:.1em;")
        self.curBig = _lab("", "color:#7fe3ff;font-size:40px;font-weight:900;")
        self.curId = _lab("", "color:#9fb8c8;font-size:13px;font-weight:700;")
        self.curFriendly = _lab("", "color:#dff6ff;font-size:24px;font-weight:900;letter-spacing:.03em;")
        self.curFriendly.hide()
        cur.addWidget(self.curCap)
        cur.addWidget(self.curFriendly)
        cur.addWidget(self.curBig)
        cur.addWidget(self.curId)
        bl.addLayout(cur, 0)
        stats = QVBoxLayout()
        stats.setSpacing(2)
        self.curVisits = _lab("", "color:#dff6ff;font-size:16px;font-weight:800;")
        self.curHiccups = _lab("", "color:#dff6ff;font-size:16px;font-weight:800;")
        self.curStatus = _lab("", "font-size:14px;font-weight:900;")
        stats.addWidget(self.curVisits)
        stats.addWidget(self.curHiccups)
        stats.addWidget(self.curStatus)
        bl.addLayout(stats, 1)
        tags = QVBoxLayout()
        tags.setSpacing(4)
        self.goodBtn = _btn("✓ GOOD", 40, 130)
        _tone(self.goodBtn, "good")
        self.goodBtn.setToolTip("Mark this shard as a good one")
        self.avoidBtn = _btn("✕ AVOID", 40, 130)
        _tone(self.avoidBtn, "avoid")
        self.avoidBtn.setToolTip("Mark this shard to avoid next time")
        self.goodBtn.clicked.connect(lambda: self.tag_current("good"))
        self.avoidBtn.clicked.connect(lambda: self.tag_current("avoid"))
        tags.addWidget(self.goodBtn)
        tags.addWidget(self.avoidBtn)
        bl.addLayout(tags, 0)
        left.addWidget(self.banner)

        self.warn = _lab("", "font-size:18px;font-weight:900;padding:6px 12px;border-radius:4px;")
        self.warn.setAlignment(Qt.AlignCenter)
        self.warn.hide()
        left.addWidget(self.warn)

        # ---- checklist header
        ch = QHBoxLayout()
        ch.addWidget(_lab("SHARD-HOP CHECKLIST", "color:#dff6ff;font-size:15px;font-weight:900;letter-spacing:.08em;"))
        self.countLbl = _lab("", "color:#8fc6e6;font-size:13px;font-weight:700;")
        ch.addWidget(self.countLbl, 1)
        self.noteEdit = QLineEdit()
        self.noteEdit.setPlaceholderText(L("Note for selected shard"))
        self.noteEdit.setMaxLength(80)
        self.noteEdit.setFixedWidth(260)
        self.noteEdit.setStyleSheet("QLineEdit{background:#071a28;color:#dff6ff;border:1px solid #2a6a94;"
                                    "border-radius:4px;padding:3px 6px;font-size:13px;}")
        self.noteEdit.returnPressed.connect(self.save_note)
        ch.addWidget(self.noteEdit)
        self.noteBtn = _btn("SAVE NOTE", 30)
        self.noteBtn.clicked.connect(self.save_note)
        ch.addWidget(self.noteBtn)
        self.delBtn = _btn("DELETE", 30)
        self.delBtn.clicked.connect(self.delete_selected)
        ch.addWidget(self.delBtn)
        self.clearBtn = _btn("CLEAR LIST", 30)
        _tone(self.clearBtn, "warn")
        self.clearBtn.setToolTip("Start a fresh shard-hopping run")
        self.clearBtn.clicked.connect(self.clear_list)
        ch.addWidget(self.clearBtn)
        left.addLayout(ch)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.scroll.setStyleSheet("QScrollArea{background:transparent;} QScrollArea > QWidget > QWidget{background:transparent;}")
        self.listw = QWidget()
        self.listl = QVBoxLayout(self.listw)
        self.listl.setContentsMargins(0, 0, 4, 0)
        self.listl.setSpacing(4)
        self.listl.addStretch(1)
        self.scroll.setWidget(self.listw)
        left.addWidget(self.scroll, 1)
        cols.addLayout(left, 64)

        # ---- active org shards
        right = QFrame()
        right.setObjectName("orgShards")
        right.setAttribute(Qt.WA_StyledBackground, True)
        right.setStyleSheet("#orgShards{background:#07141f;border:1px solid #1f4f70;border-radius:6px;}")
        rl = QVBoxLayout(right)
        rl.setContentsMargins(12, 8, 12, 8)
        rl.setSpacing(6)
        rl.addWidget(_lab("ACTIVE ORG SHARDS", "color:#dff6ff;font-size:15px;font-weight:900;letter-spacing:.08em;"))
        self.orgNote = _lab("", "color:#8fc6e6;font-size:13px;font-weight:700;")
        self.orgNote.setWordWrap(True)
        rl.addWidget(self.orgNote)
        self.orgScroll = QScrollArea()
        self.orgScroll.setWidgetResizable(True)
        self.orgScroll.setFrameShape(QFrame.NoFrame)
        self.orgScroll.setStyleSheet("QScrollArea{background:transparent;} QScrollArea > QWidget > QWidget{background:transparent;}")
        self.orgw = QWidget()
        self.orgl = QVBoxLayout(self.orgw)
        self.orgl.setContentsMargins(0, 0, 4, 0)
        self.orgl.setSpacing(6)
        self.orgl.addStretch(1)
        self.orgScroll.setWidget(self.orgw)
        rl.addWidget(self.orgScroll, 1)
        cols.addWidget(right, 36)
        root.addLayout(cols, 1)
        self.hide()

    # ---- geometry
    def place(self):
        d = self.dash
        w = d.width() - 40
        h = d.height() - 64
        self.setGeometry(20, 52, w, h)
        self.raise_()

    def toggle(self):
        if self.isHidden():
            self.place()
            self.show()
            self.raise_()
            self.render_data(getattr(self.dash, "shardsData", None) or {})
            refresh(self.dash, org=True)
        else:
            self.hide()

    # ---- actions
    def _post(self, path, body):
        call = getattr(self.dash, "extras_call", None)
        if call is None:
            return

        def done(res):
            snap = (res or {}).get("shards") if isinstance(res, dict) else None
            if isinstance(snap, dict):
                apply_shards(self.dash, snap)
            else:
                refresh(self.dash)
        call(path, body, done=done)

    def tag_current(self, status):
        cur = (self.data or {}).get("current") or {}
        if cur.get("shard_id") and cur.get("in_checklist", True):
            new = "visited" if cur.get("status") == status else status
            self._post("/api/shards/tag", {"shard_id": cur["shard_id"], "status": new})

    def cycle(self, sid, status):
        self.selected = sid
        self._post("/api/shards/tag", {"shard_id": sid, "status": STATUS_NEXT.get(status, "good")})

    def select(self, sid):
        self.selected = sid
        for e in (self.data or {}).get("history") or []:
            if e.get("shard_id") == sid:
                self.noteEdit.setText(e.get("note") or "")
        self.render_data(self.data)

    def save_note(self):
        sid = self.selected or ((self.data or {}).get("current") or {}).get("shard_id")
        if sid:
            self._post("/api/shards/tag", {"shard_id": sid, "note": self.noteEdit.text()})

    def delete_selected(self):
        if self.selected:
            sid, self.selected = self.selected, ""
            self.noteEdit.clear()
            self._post("/api/shards/clear", {"shard_id": sid})

    def clear_list(self):
        if not self.confirm_clear:
            self.confirm_clear = True
            self.clearBtn.setText(L("TAP AGAIN TO CLEAR"))
            QTimer.singleShot(4000, self._reset_clear)
            return
        self._reset_clear()
        self.selected = ""
        self.noteEdit.clear()
        self._post("/api/shards/clear", {})

    def _reset_clear(self):
        self.confirm_clear = False
        self.clearBtn.setText(L("CLEAR LIST"))

    # ---- rendering
    @staticmethod
    def _clear_layout(lay):
        while lay.count() > 1:
            it = lay.takeAt(0)
            w = it.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()

    def render_data(self, data):
        self.data = data if isinstance(data, dict) else {}
        d = self.data
        now = float(d.get("now") or time.time())
        cur = d.get("current") or {}
        rw = d.get("repeat_warning") or None
        if cur:
            live = bool(cur.get("in_pu"))
            self.curCap.setText(L("CURRENT SHARD") if live else L("LAST SHARD") + "  ·  " + L("IN MENU"))
            self.curBig.setText(cur.get("short") or cur.get("shard_id") or "")
            fn = _friendly(cur)
            self.curFriendly.setText(fn)
            self.curFriendly.setVisible(bool(fn))
            bits = [cur.get("shard_id") or ""]
            if cur.get("region"):
                bits.append(L("Region") + " " + cur["region"])
            if cur.get("build"):
                bits.append(L("Build") + " " + str(cur["build"]))
            self.curId.setText("   ·   ".join(b for b in bits if b))
            self.curVisits.setText(L("Visits") + f":  {int(cur.get('visits') or 0)}×")
            hic = int(cur.get("hiccups") or 0)
            self.curHiccups.setText(L("Server hiccups") + f":  {hic}")
            self.curHiccups.setStyleSheet("color:%s;font-size:16px;font-weight:800;" % ("#ffb62e" if hic else "#dff6ff"))
            st = cur.get("status") or "visited"
            fg, bg, bd = STATUS_COLOR.get(st, STATUS_COLOR["visited"])
            self.curStatus.setText("  " + L(st.upper()) + "  ")
            self.curStatus.setStyleSheet(f"color:{fg};background:{bg};border:1px solid {bd};border-radius:3px;"
                                         "font-size:14px;font-weight:900;padding:1px 4px;")
            self.curStatus.setMaximumWidth(120)
        else:
            self.curCap.setText(L("CURRENT SHARD"))
            self.curBig.setText("—")
            pend = _friendly({"friendly_name": d.get("pending_friendly_name")})
            self.curFriendly.setText(pend)
            self.curFriendly.setVisible(bool(pend))
            self.curId.setText(L("Join the PU and your shard shows up here automatically."))
            self.curVisits.setText("")
            self.curHiccups.setText("")
            self.curStatus.setText("")
        if cur and not cur.get("in_pu") and not _friendly(cur) and d.get("pending_friendly_name"):
            self.curFriendly.setText(_friendly({"friendly_name": d.get("pending_friendly_name")}))
            self.curFriendly.show()
        avoid = bool(rw and rw.get("level") == "avoid")
        color = "#ff5a68" if avoid else "#ffb62e"
        self.banner.setStyleSheet("#shardBanner{background:#071a28;border:2px solid %s;border-radius:6px;}"
                                  % (color if rw else "#2a6a94"))
        self.curBig.setStyleSheet("color:%s;font-size:40px;font-weight:900;" % (color if rw else "#7fe3ff"))
        if rw:
            ago = ago_text(rw.get("prev_seen_ago_s"))
            if avoid:
                txt = "⛔  " + L("AVOID SHARD") + "  —  " + L("you tagged this shard AVOID")
            else:
                txt = "⚠  " + L("REPEAT SHARD") + "  —  " + L("visited") + f" {int(rw.get('visits') or 2)}×"
            if ago:
                txt += "   ·   " + L("last visit") + " " + ago
            txt += "   ·   " + L("hop again for a fresh shard")
            self.warn.setText(txt)
            self.warn.setStyleSheet("color:%s;background:%s;border:2px solid %s;font-size:18px;font-weight:900;"
                                    "padding:6px 12px;border-radius:4px;"
                                    % ("#ffffff" if avoid else "#1a1200", "#7a1420" if avoid else "#ffb62e",
                                       "#ff6b78" if avoid else "#ffd98a"))
            self.warn.show()
        else:
            self.warn.hide()

        # checklist
        hist = d.get("history") or []
        self.countLbl.setText(f"{len(hist)} " + L("visited"))
        self._clear_layout(self.listl)
        if not hist:
            self.listl.insertWidget(0, _lab("No shards recorded yet. Join the PU and it is added here.",
                                            "color:#8fc6e6;font-size:14px;font-weight:700;padding:8px;"))
        for i, e in enumerate(hist):
            self.listl.insertWidget(i, self._row(e, now))

        # org shards
        org = d.get("org_shards") or {}
        groups = org.get("shards") or []
        self._clear_layout(self.orgl)
        if not org.get("connected"):
            self.orgNote.setText(L("Org Relay is not connected yet. Connect it in CONFIG → ORG RELAY to see which shards your orgmates are on."))
        elif not groups:
            self.orgNote.setText(L("No orgmates are in a PU shard right now."))
        else:
            self.orgNote.setText(L("Where your orgmates are right now (updated every minute)."))
        visited = {e.get("shard_id"): e for e in hist}
        for i, g in enumerate(groups):
            self.orgl.insertWidget(i, self._org_card(g, visited.get(g.get("shard_id"))))

    def _row(self, e, now):
        sid = e.get("shard_id") or ""
        st = e.get("status") or "visited"
        row = QFrame()
        row.setObjectName("shardRow")
        row.setAttribute(Qt.WA_StyledBackground, True)
        sel = sid == self.selected
        border = "#7fd4ff" if sel else ("#3dff9a" if e.get("current") else "#1f4f70")
        row.setStyleSheet(f"#shardRow{{background:{'#0c2a3e' if sel else '#071a28'};border:1px solid {border};border-radius:4px;}}")
        h = QHBoxLayout(row)
        h.setContentsMargins(8, 3, 6, 3)
        h.setSpacing(10)
        chk = _btn("☑" if e.get("checked", True) else "☐", 32, 40)
        chk.setToolTip("Tick / untick")
        chk.clicked.connect(lambda _=False, s=sid, c=bool(e.get("checked", True)):
                            self._post("/api/shards/tag", {"shard_id": s, "checked": not c}))
        h.addWidget(chk)
        fn = _friendly(e)
        name = _btn(e.get("short") or sid, 32, 150)
        name.setStyleSheet(name.styleSheet() + "QPushButton{font-size:17px;text-align:left;padding-left:10px;}")
        name.clicked.connect(lambda _=False, s=sid: self.select(s))
        h.addWidget(name)
        if fn:
            fcol = QVBoxLayout()
            fcol.setSpacing(0)
            fcol.addWidget(_lab(fn, "color:#dff6ff;font-size:15px;font-weight:900;"))
            fcol.addWidget(_lab(sid, "color:#7f9db0;font-size:11px;font-weight:700;"))
            fw = QWidget()
            fw.setLayout(fcol)
            fw.setStyleSheet("background:transparent;")
            fw.setMinimumWidth(230)
            fw.setMinimumHeight(34)
            fcol.setContentsMargins(0, 0, 0, 0)
            name.setToolTip(fn + "  ·  " + sid)
            h.addWidget(fw)
        if e.get("current"):
            h.addWidget(_lab("● " + L("NOW"), "color:#3dff9a;font-size:12px;font-weight:900;"))
        last = _lab(ago_text(now - float(e.get("last_seen") or now)), "color:#bfe9ff;font-size:14px;font-weight:700;")
        last.setFixedWidth(120)
        h.addWidget(last)
        vis = _lab(f"{int(e.get('visits') or 1)}×", "color:%s;font-size:15px;font-weight:900;"
                   % ("#ffb62e" if int(e.get("visits") or 1) > 1 else "#dff6ff"))
        vis.setFixedWidth(44)
        h.addWidget(vis)
        hic = int(e.get("hiccups") or 0)
        hl = _lab(("⚠ %d" % hic) if hic else "—", "color:%s;font-size:14px;font-weight:800;" % ("#ffb62e" if hic else "#5f7f92"))
        hl.setToolTip("Server hiccups (lost authority) while on this shard")
        hl.setFixedWidth(50)
        h.addWidget(hl)
        note = _lab(e.get("note") or "", "color:#cfe6f2;font-size:13px;font-weight:600;")
        h.addWidget(note, 1)
        fg, bg, bd = STATUS_COLOR.get(st, STATUS_COLOR["visited"])
        tag = _btn(st.upper(), 32, 110)
        tag.setStyleSheet(f"QPushButton{{color:{fg};background:{bg};border:1px solid {bd};border-radius:4px;"
                          "font-size:13px;font-weight:900;}")
        tag.setToolTip("Tap to change: VISITED → GOOD → AVOID")
        tag.clicked.connect(lambda _=False, s=sid, x=st: self.cycle(s, x))
        h.addWidget(tag)
        row.setFixedHeight(42)
        return row

    def _org_card(self, g, mine_entry):
        card = QFrame()
        card.setObjectName("orgShardCard")
        card.setAttribute(Qt.WA_StyledBackground, True)
        card.setStyleSheet("#orgShardCard{background:#0a2236;border:1px solid #2a6a94;border-radius:5px;}")
        v = QVBoxLayout(card)
        v.setContentsMargins(10, 6, 10, 6)
        v.setSpacing(2)
        top = QHBoxLayout()
        top.addWidget(_lab(g.get("short") or g.get("shard_id") or "", "color:#7fe3ff;font-size:20px;font-weight:900;"))
        ofn = _friendly(g) or _friendly(mine_entry)
        if ofn:
            top.addWidget(_lab(ofn, "color:#dff6ff;font-size:16px;font-weight:900;"))
        top.addWidget(_lab(f"{int(g.get('count') or len(g.get('members') or []))} " + L("online"),
                           "color:#bfe9ff;font-size:13px;font-weight:700;"), 1)
        if mine_entry:
            st = mine_entry.get("status") or "visited"
            fg, bg, bd = STATUS_COLOR.get(st, STATUS_COLOR["visited"])
            txt = L("YOU VISITED") + (f" {int(mine_entry.get('visits') or 1)}×" if int(mine_entry.get("visits") or 1) > 1 else "")
            if st == "avoid":
                txt = L("AVOID") + " · " + txt
            p = QLabel("  " + txt + "  ")
            p.setStyleSheet(f"color:{fg};background:{bg};border:1px solid {bd};border-radius:3px;font-size:12px;font-weight:900;")
            top.addWidget(p)
        else:
            p = QLabel("  " + L("NEW TO YOU") + "  ")
            p.setStyleSheet("color:#0b1a12;background:#7fe3ff;border-radius:3px;font-size:12px;font-weight:900;")
            top.addWidget(p)
        v.addLayout(top)
        for m in g.get("members") or []:
            bits = [str(m.get("callsign") or "?")]
            if m.get("ship"):
                bits.append(str(m["ship"]))
            lt = _loc_text(m.get("location"))
            if lt:
                bits.append(lt)
            v.addWidget(_lab("   " + "  ·  ".join(bits), "color:#dff6ff;font-size:14px;font-weight:700;"))
        return card


# --------------------------------------------------------------------------- install / refresh
def install(dash):
    dash.shardsData = {}
    dash.shardsPanel = ShardsPanel(dash)
    pill = QPushButton("SHARD —", dash)
    pill.setObjectName("shardPill")
    pill.setFocusPolicy(Qt.NoFocus)
    pill.setFixedHeight(30)
    pill.setMinimumWidth(96)
    pill.setToolTip("Your current Star Citizen shard. Tap to open the shard-hop checklist.")
    pill.clicked.connect(dash.shardsPanel.toggle)
    dash.shardPill = pill
    anchor = getattr(dash, "repBtn", None) or getattr(dash, "statusl", None)
    placed = False
    if anchor is not None and anchor.parentWidget() is not None:
        lay = anchor.parentWidget().layout()
        idx = lay.indexOf(anchor) if lay is not None else -1
        if idx >= 0:
            lay.insertWidget(idx, pill, 0)
            placed = True
    if not placed:
        pill.move(8, 8)
    _pill_style(pill, "idle")
    dash._shardBridge = _Bridge()
    dash._shardBridge.done.connect(lambda res, d=None, _fb=dash: _refresh_done(d if d is not None else _fb, res))
    dash._shardTimer = QTimer(dash)
    dash._shardTimer.timeout.connect(lambda: refresh(dash))
    dash._shardTimer.start(POLL_MS)
    QTimer.singleShot(1500, lambda: refresh(dash))


def _pill_style(pill, tone):
    css = {"idle": "color:#8fc6e6;background:#07202e;border:1px solid #2f8fb3;",
           "live": "color:#b8f6ff;background:#07202e;border:1px solid #2f8fb3;",
           "repeat": "color:#1a1200;background:#ffb62e;border:1px solid #ffd98a;",
           "avoid": "color:#ffffff;background:#a3161f;border:1px solid #ff6b78;"}[tone]
    pill.setStyleSheet("QPushButton{" + css + "font-weight:900;font-size:13px;border-radius:3px;padding:0 8px;}")


def refresh(dash, org=False):
    base = getattr(dash, "api_base", "") or "http://127.0.0.1:8765"
    bridge = getattr(dash, "_shardBridge", None)
    if bridge is None:
        return

    def work():
        try:
            import nativedash
            res = nativedash.extras_http(base, "/api/shards?org=1" if org else "/api/shards")
        except Exception:
            res = {}
        try:
            bridge.done.emit(res, dash)   # the slot reads the dash from this arg (None crashed apply_shards)
        except RuntimeError:
            pass
    threading.Thread(target=work, daemon=True).start()


def _refresh_done(dash, res):
    if isinstance(res, dict) and "history" in res:
        apply_shards(dash, res)


def _qt_alive(obj):
    if obj is None:
        return False
    try:
        import shiboken6
        return bool(shiboken6.isValid(obj))
    except Exception:
        return True


def apply_shards(dash, snap):
    if dash is None or not isinstance(snap, dict) or not _qt_alive(dash):
        return
    dash.shardsData = snap
    pill = getattr(dash, "shardPill", None)
    if _qt_alive(pill):
        cur = snap.get("current") or {}
        rw = snap.get("repeat_warning") or None
        if cur and cur.get("in_pu"):
            txt = cur.get("short") or cur.get("shard_id") or ""
            if _friendly(cur):
                txt = _friendly(cur) + "  ·  " + txt
            tone = "avoid" if (rw and rw.get("level") == "avoid") else ("repeat" if rw else "live")
            if rw:
                txt = ("⛔ " if tone == "avoid" else "⚠ ") + txt
        elif cur:
            txt, tone = L("MENU"), "idle"
        else:
            txt, tone = "SHARD —", "idle"
        pill.setText(txt)
        _pill_style(pill, tone)
    panel = getattr(dash, "shardsPanel", None)
    if _qt_alive(panel) and not panel.isHidden():
        panel.render_data(snap)


def place_all(dash):
    p = getattr(dash, "shardsPanel", None)
    if p is not None and not p.isHidden():
        p.place()
