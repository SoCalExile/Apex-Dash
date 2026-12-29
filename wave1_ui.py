"""Apex Dash - Wave 1 UI pieces (Qt widgets), wired from nativedash.py.

  AtcBanner          departure reminder bar ("DEPARTING - Need to repair, rearm, or refuel?")
  AlertBanner        generic non-blocking banner (refinery done, ...)
  MiningToolsPanel   MINING TOOLS drawer: crack calculator, blueprint ore targets, refinery timers
  PanelsConfigPage   CONFIG -> PANELS: show/hide dashboard panels + ATC reminder toggle
  KeybindToolsBox    CONFIG -> CONTROLS / KEYBINDS: clash list, press-a-key inspector, adaptive controls
"""
from __future__ import annotations

import time

from PySide6.QtCore import Qt, QTimer, Signal, QEvent
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import (QWidget, QLabel, QHBoxLayout, QVBoxLayout, QGridLayout, QFrame, QLineEdit,
                               QScrollArea, QScroller, QSizePolicy)

import dash_tools as dt
import mining_tools as mt

try:
    import i18n
except Exception:                                   # pragma: no cover
    i18n = None


def L(text):
    """Translate through nativedash.L when available (same reverse-index lookup)."""
    try:
        import nativedash
        return nativedash.L(text)
    except Exception:
        return text


BTN_CSS = ("QPushButton{background:#0a2236;color:#dff6ff;border:1px solid #2a6a94;border-radius:4px;"
           "font-weight:800;font-size:15px;padding:4px 8px;}"
           "QPushButton:pressed{background:#1d5278;}"
           "QPushButton[on=\"1\"]{background:#0f4a3a;border-color:#3dff9a;color:#b8ffd9;}"
           "QPushButton[warn=\"1\"]{background:#4a3410;border-color:#ffb62e;color:#ffe3a8;}")
EDIT_CSS = ("QLineEdit{background:#050d18;color:#dff8ff;border:1px solid #2a6a94;padding:3px 6px;font-size:15px;}")


def _btn(text, parent=None, h=40):
    from PySide6.QtWidgets import QPushButton
    b = QPushButton(L(text), parent)
    b._src = text
    b.setFocusPolicy(Qt.NoFocus)
    b.setStyleSheet(BTN_CSS)
    b.setMinimumHeight(h)
    return b


def _set_flag(b, name, on):
    b.setProperty(name, "1" if on else "0")
    b.style().unpolish(b)
    b.style().polish(b)


def _lab(text="", css="color:#bfe9ff;font-size:14px;font-weight:700;", parent=None):
    l = QLabel(L(text) if text else "", parent)
    l._src = text
    l.setStyleSheet(css)
    l.setFocusPolicy(Qt.NoFocus)
    return l


def _retranslate_children(root):
    from PySide6.QtWidgets import QPushButton
    for w in root.findChildren(QWidget):
        src = getattr(w, "_src", None)
        if src and isinstance(w, (QLabel, QPushButton)):
            w.setText(L(src))


# --------------------------------------------------------------------------- banners
class _Banner(QFrame):
    def __init__(self, dash, name):
        super().__init__(dash)
        self.dash = dash
        self.setObjectName(name)
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setStyleSheet(f"#{name}{{background:#1a1406;border:2px solid #ffb62e;border-radius:6px;}}"
                           "QLabel{color:#ffe3a8;font-size:20px;font-weight:900;background:transparent;border:none;}")
        self.hide()
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.hide)

    def place(self):
        w = min(self.dash.width() - 40, max(720, int(self.dash.width() * 0.55)))
        self.adjustSize()
        h = max(64, self.sizeHint().height())
        self.setGeometry((self.dash.width() - w) // 2, 54, w, h)
        self.raise_()


class AtcBanner(_Banner):
    """Non-blocking departure reminder. SEND ATC fires the held ATC call; DISMISS cancels it."""

    def __init__(self, dash):
        super().__init__(dash, "atcbanner")
        h = QHBoxLayout(self)
        h.setContentsMargins(16, 8, 12, 8)
        h.setSpacing(12)
        self.text = _lab("DEPARTING — Need to repair, rearm, or refuel?",
                         "color:#ffe3a8;font-size:20px;font-weight:900;background:transparent;border:none;")
        h.addWidget(self.text, 1)
        self.sendBtn = _btn("SEND ATC", h=46)
        _set_flag(self.sendBtn, "on", True)
        self.sendBtn.clicked.connect(self._send)
        h.addWidget(self.sendBtn, 0)
        self.dismissBtn = _btn("DISMISS", h=46)
        self.dismissBtn.clicked.connect(self.hide)
        h.addWidget(self.dismissBtn, 0)
        self._on_send = None

    def ask(self, on_send):
        self._on_send = on_send
        self.text.setText(L("DEPARTING — Need to repair, rearm, or refuel?"))
        self.place()
        self.show()
        self._timer.start(20000)

    def _send(self):
        self.hide()
        cb = self._on_send
        self._on_send = None
        if callable(cb):
            cb()


class AlertBanner(_Banner):
    def __init__(self, dash):
        super().__init__(dash, "alertbanner")
        h = QHBoxLayout(self)
        h.setContentsMargins(16, 8, 12, 8)
        h.setSpacing(12)
        self.text = QLabel("")
        self.text.setWordWrap(True)
        h.addWidget(self.text, 1)
        self.okBtn = _btn("OK", h=44)
        self.okBtn.clicked.connect(self.hide)
        h.addWidget(self.okBtn, 0)

    def alert(self, text, ms=15000):
        self.text.setText(text)
        self.place()
        self.show()
        self._timer.start(ms)


# --------------------------------------------------------------------------- mining tools drawer
class MiningToolsPanel(QFrame):
    def __init__(self, dash):
        super().__init__(dash)
        self.dash = dash
        self.setObjectName("minetools")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setStyleSheet("#minetools{background:#06111d;border:2px solid #2a6a94;border-radius:6px;}")
        self.ship = "Prospector"
        self.head = None
        self.mass = 0.0
        self.res = 0.0
        self.jobs = mt.load_jobs()
        self.targets = mt.clean_targets(dt.load_section(dash_prefs_path()).get("ore_targets"))
        root = QVBoxLayout(self)
        root.setContentsMargins(10, 8, 10, 8)
        root.setSpacing(6)
        top = QHBoxLayout()
        self.title = _lab("MINING TOOLS", "color:#b8f6ff;font-size:18px;font-weight:900;letter-spacing:.08em;")
        top.addWidget(self.title)
        top.addStretch(1)
        self.tabs = {}
        for key, txt in (("crack", "CRACK CALC"), ("targets", "ORE TARGETS"), ("refinery", "REFINERY")):
            b = _btn(txt, h=36)
            b.clicked.connect(lambda _=False, k=key: self.show_tab(k))
            top.addWidget(b)
            self.tabs[key] = b
        close = _btn("✕  CLOSE", h=36)
        close.clicked.connect(self.hide)
        top.addWidget(close)
        root.addLayout(top)
        self.pages = {}
        body = QHBoxLayout()
        self._stack_host = body
        root.addLayout(body, 1)
        for key, page in (("crack", self._crack_page()), ("targets", self._targets_page()),
                          ("refinery", self._refinery_page())):
            body.addWidget(page, 1)
            self.pages[key] = page
        self.show_tab("crack")
        self.tick = QTimer(self)
        self.tick.timeout.connect(self.refresh_jobs)
        self.tick.start(1000)
        self.hide()

    # ---- placement
    def place(self):
        d = self.dash
        w = int(d.width() * 0.62)
        h = d.height() - 64
        self.setGeometry((d.width() - w) // 2, 54, w, h)
        self.raise_()

    def toggle(self):
        if self.isHidden():
            self.place()
            self.autofill(silent=True)
            self.refresh_jobs()
            self.show()
            self.raise_()
        else:
            self.hide()

    def show_tab(self, key):
        for k, p in self.pages.items():
            p.setVisible(k == key)
            _set_flag(self.tabs[k], "on", k == key)

    # ---- crack calculator
    def _crack_page(self):
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(6)
        srow = QHBoxLayout()
        srow.addWidget(_lab("SHIP"))
        self.shipBtns = {}
        for s in mt.SHIP_CHOICES:
            b = _btn(s.upper(), h=38)
            b.clicked.connect(lambda _=False, s=s: self.pick_ship(s))
            srow.addWidget(b, 1)
            self.shipBtns[s] = b
        v.addLayout(srow)
        hrow = QHBoxLayout()
        hrow.addWidget(_lab("HEAD"))
        self.headBtns = {}
        for hd in ("Helix I", "Hofstede-S1", "Klein-S1", "Lancet MH1", "Arbor MH1", "Helix II"):
            b = _btn(hd.replace("-S1", "").replace(" MH1", "").upper(), h=36)
            b.clicked.connect(lambda _=False, x=hd: self.pick_head(x))
            hrow.addWidget(b, 1)
            self.headBtns[hd] = b
        v.addLayout(hrow)

        grid = QGridLayout()
        grid.setSpacing(6)
        self.valLbls = {}
        for row, (key, name, step) in enumerate((("mass", "MASS (KG)", 500), ("res", "RESISTANCE %", 5))):
            grid.addWidget(_lab(name), row, 0)
            for col, (txt, delta) in enumerate((("−−", -step * 4), ("−", -step), ("+", step), ("++", step * 4)), start=1):
                b = _btn(txt, h=44)
                b.clicked.connect(lambda _=False, k=key, d=delta: self.bump(k, d))
                grid.addWidget(b, row, col)
            val = _lab("0", "color:#ffffff;font-size:24px;font-weight:900;font-family:Consolas;")
            val.setAlignment(Qt.AlignCenter)
            val.setMinimumWidth(120)
            grid.addWidget(val, row, 5)
            self.valLbls[key] = val
        v.addLayout(grid)
        arow = QHBoxLayout()
        self.scanBtn = _btn("USE LAST SCAN", h=38)
        self.scanBtn.clicked.connect(lambda: self.autofill(silent=False))
        arow.addWidget(self.scanBtn, 1)
        clr = _btn("RESET", h=38)
        clr.clicked.connect(self.reset_inputs)
        arow.addWidget(clr, 0)
        v.addLayout(arow)

        self.verdict = _lab("—", "color:#7fb4d4;font-size:28px;font-weight:900;")
        self.verdict.setAlignment(Qt.AlignCenter)
        v.addWidget(self.verdict)
        self.detail = _lab("", "color:#cfe7ff;font-size:16px;font-weight:700;")
        self.detail.setAlignment(Qt.AlignCenter)
        self.detail.setWordWrap(True)
        v.addWidget(self.detail)
        self.gadget = _lab("", "color:#ffe3a8;font-size:16px;font-weight:700;")
        self.gadget.setAlignment(Qt.AlignCenter)
        self.gadget.setWordWrap(True)
        v.addWidget(self.gadget)
        v.addStretch(1)
        self.pick_ship("Prospector")
        return w

    def pick_ship(self, s):
        self.ship = s
        self.head = None
        for k, b in self.shipBtns.items():
            _set_flag(b, "on", k == s)
        allowed = mt.SHIPS[s]["heads"]
        for k, b in self.headBtns.items():
            b.setVisible(k in allowed or (s == "MOLE" and k == "Helix II"))
            _set_flag(b, "on", k == mt.SHIPS[s]["head"])
        self.recalc()

    def pick_head(self, hd):
        self.head = hd
        for k, b in self.headBtns.items():
            _set_flag(b, "on", k == hd)
        self.recalc()

    def bump(self, key, delta):
        if key == "mass":
            self.mass = max(0.0, self.mass + delta)
        else:
            self.res = max(0.0, min(100.0, self.res + delta))
        self.recalc()

    def reset_inputs(self):
        self.mass, self.res = 0.0, 0.0
        self.recalc()

    def autofill(self, silent=True):
        inp = mt.scan_inputs(getattr(self.dash.m, "ORE", None))
        if inp.get("mass"):
            self.mass = float(inp["mass"])
        if inp.get("res") is not None:
            self.res = float(inp["res"])
        self._inst = inp.get("inst")
        if not silent and not inp.get("mass") and inp.get("res") is None:
            self.dash.toast(L("No rock scan yet"))
        self.recalc()

    def recalc(self):
        self.valLbls["mass"].setText(f"{self.mass:,.0f}")
        self.valLbls["res"].setText(f"{self.res:g}")
        r = mt.crack_calc(self.mass, self.res, self.ship, self.head, getattr(self, "_inst", None))
        if not r.get("verdict"):
            self.verdict.setText("—")
            self.verdict.setStyleSheet("color:#7fb4d4;font-size:28px;font-weight:900;")
            self.detail.setText(L("Enter rock mass and resistance"))
            self.gadget.setText("")
            self.result = r
            return
        col = {"CRACKABLE": "#3dff9a", "OVERPOWERED": "#5ad2ff", "TIGHT": "#ffcc33"}.get(r["verdict"], "#ff9a4a")
        self.verdict.setText(L(r["verdict"]))
        self.verdict.setStyleSheet(f"color:{col};font-size:28px;font-weight:900;")
        self.detail.setText(f"{r['setup']}  ·  {L('POWER RATIO')} {r['ratio']:.0%}  ·  "
                            f"{L('OPTIMUM POWER')} ~{r['optimum_pct']}%  ·  "
                            f"{L('MAX CRACKABLE')} ~{r['max_mass_kg']:,} kg")
        g = f"{L('GADGET')}: {r['gadget']} — " if r.get("gadget") else ""
        self.gadget.setText(g + r["reason"])
        self.result = r

    # ---- blueprint ore targets
    def _targets_page(self):
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(6)
        v.addWidget(_lab("Tap the ores you are hunting — matching ores get a ★ in the Ore Advisor.",
                         "color:#8fb8d4;font-size:14px;"))
        grid = QGridLayout()
        grid.setSpacing(6)
        self.targetBtns = {}
        for i, ore in enumerate(mt.COMMON_ORES):
            b = _btn(ore.upper(), h=46)
            b.clicked.connect(lambda _=False, o=ore: self.toggle_target(o))
            grid.addWidget(b, i // 4, i % 4)
            self.targetBtns[ore] = b
        v.addLayout(grid)
        row = QHBoxLayout()
        self.customEdit = QLineEdit()
        self.customEdit.setPlaceholderText(L("Other ore name"))
        self.customEdit.setStyleSheet(EDIT_CSS)
        self.customEdit.setMinimumHeight(38)
        self.customEdit.returnPressed.connect(self.add_custom)
        row.addWidget(self.customEdit, 2)
        self.goalEdit = QLineEdit()
        self.goalEdit.setPlaceholderText(L("Goal SCU (optional)"))
        self.goalEdit.setStyleSheet(EDIT_CSS)
        self.goalEdit.setMinimumHeight(38)
        row.addWidget(self.goalEdit, 1)
        add = _btn("ADD", h=38)
        add.clicked.connect(self.add_custom)
        row.addWidget(add, 0)
        clr = _btn("CLEAR ALL", h=38)
        clr.clicked.connect(self.clear_targets)
        row.addWidget(clr, 0)
        v.addLayout(row)
        self.targetSummary = _lab("", "color:#ffd24a;font-size:15px;font-weight:800;")
        self.targetSummary.setWordWrap(True)
        v.addWidget(self.targetSummary)
        v.addStretch(1)
        self._refresh_targets()
        return w

    def _save_targets(self):
        # go through the dash prefs dict so a later save_prefs (mode change) cannot drop the targets
        if hasattr(self.dash, "wave1_save"):
            self.dash.wave1_save({"ore_targets": self.targets})
        else:
            dt.save_section(dash_prefs_path(), {"ore_targets": self.targets})
        self.dash.dirty = True

    def toggle_target(self, ore):
        self.targets = mt.toggle_target(self.targets, ore)
        self._save_targets()
        self._refresh_targets()

    def add_custom(self):
        name = self.customEdit.text().strip()
        if not name:
            return
        self.targets = mt.set_goal(self.targets, name.title(), self.goalEdit.text().strip() or None)
        self.customEdit.clear()
        self.goalEdit.clear()
        self._save_targets()
        self._refresh_targets()

    def clear_targets(self):
        self.targets = {}
        self._save_targets()
        self._refresh_targets()

    def _refresh_targets(self):
        for ore, b in self.targetBtns.items():
            _set_flag(b, "warn", mt.is_target(ore, self.targets))
        if self.targets:
            bits = [f"★ {k}" + (f" ({g:g} SCU)" if g else "") for k, g in self.targets.items()]
            self.targetSummary.setText(L("TRACKING") + ": " + "   ".join(bits))
        else:
            self.targetSummary.setText(L("No ore targets — tap ores above to track them."))

    # ---- refinery timers
    def _refinery_page(self):
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(6)
        row = QHBoxLayout()
        self.jobLabel = QLineEdit()
        self.jobLabel.setPlaceholderText(L("Station / label"))
        self.jobNote = QLineEdit()
        self.jobNote.setPlaceholderText(L("Ore / yield note (optional)"))
        for e in (self.jobLabel, self.jobNote):
            e.setStyleSheet(EDIT_CSS)
            e.setMinimumHeight(38)
        row.addWidget(self.jobLabel, 2)
        row.addWidget(self.jobNote, 2)
        v.addLayout(row)
        drow = QHBoxLayout()
        drow.addWidget(_lab("DURATION"))
        self.dur_h, self.dur_m = 1, 0
        self.hLbl = _lab("1 h", "color:#ffffff;font-size:20px;font-weight:900;font-family:Consolas;")
        self.mLbl = _lab("0 m", "color:#ffffff;font-size:20px;font-weight:900;font-family:Consolas;")
        for txt, fn in (("−", lambda: self.bump_dur(-1, 0)), ("+", lambda: self.bump_dur(1, 0))):
            pass
        hm = _btn("−", h=38)
        hm.clicked.connect(lambda: self.bump_dur(-1, 0))
        hp = _btn("+", h=38)
        hp.clicked.connect(lambda: self.bump_dur(1, 0))
        mm = _btn("−", h=38)
        mm.clicked.connect(lambda: self.bump_dur(0, -15))
        mp = _btn("+", h=38)
        mp.clicked.connect(lambda: self.bump_dur(0, 15))
        for x in (hm, self.hLbl, hp, mm, self.mLbl, mp):
            drow.addWidget(x, 1)
        for hrs in (1, 2, 6, 12, 24):
            b = _btn(f"{hrs}H", h=38)
            b.clicked.connect(lambda _=False, x=hrs: self.set_dur(x, 0))
            drow.addWidget(b, 1)
        add = _btn("ADD JOB", h=38)
        _set_flag(add, "on", True)
        add.clicked.connect(self.add_job)
        drow.addWidget(add, 2)
        v.addLayout(drow)
        self.jobsBox = QVBoxLayout()
        self.jobsBox.setSpacing(4)
        host = QWidget()
        host.setLayout(self.jobsBox)
        sa = QScrollArea()
        sa.setWidgetResizable(True)
        sa.setFrameShape(QFrame.NoFrame)
        sa.setWidget(host)
        sa.setStyleSheet("QScrollArea{background:#050d18;border:1px solid #153a54;}")
        sa.viewport().setStyleSheet("background:#050d18;")
        host.setStyleSheet("background:#050d18;")
        QScroller.grabGesture(sa.viewport(), QScroller.TouchGesture)
        v.addWidget(sa, 1)
        self._job_rows = []
        self.refresh_jobs(force=True)
        return w

    def bump_dur(self, dh, dm_):
        total = self.dur_h * 60 + self.dur_m + dh * 60 + dm_
        total = max(15, min(7 * 24 * 60, total))
        self.dur_h, self.dur_m = divmod(total, 60)
        self._dur_text()

    def set_dur(self, h, m):
        self.dur_h, self.dur_m = h, m
        self._dur_text()

    def _dur_text(self):
        self.hLbl.setText(f"{self.dur_h} h")
        self.mLbl.setText(f"{self.dur_m} m")

    def add_job(self):
        before = len(self.jobs)
        self.jobs = mt.add_job(self.jobs, self.jobLabel.text(), self.dur_h, self.dur_m, self.jobNote.text())
        if len(self.jobs) != before:
            mt.save_jobs(self.jobs)
            self.jobLabel.clear()
            self.jobNote.clear()
        self.refresh_jobs(force=True)

    def remove_job(self, jid):
        self.jobs = mt.remove_job(self.jobs, jid)
        mt.save_jobs(self.jobs)
        self.refresh_jobs(force=True)

    def refresh_jobs(self, force=False):
        if not hasattr(self, "jobsBox"):
            return
        sig = [(j.get("id"), mt.fmt_countdown(mt.remaining_s(j))) for j in self.jobs]
        if not force and sig == getattr(self, "_jobs_sig", None):
            return
        self._jobs_sig = sig
        while self.jobsBox.count():
            it = self.jobsBox.takeAt(0)
            if it.widget():
                it.widget().deleteLater()
        if not self.jobs:
            self.jobsBox.addWidget(_lab("No refinery jobs — add one above.", "color:#6d8aa5;font-size:15px;"))
        for j in sorted(self.jobs, key=lambda x: x.get("ends_at", 0)):
            row = QFrame()
            h = QHBoxLayout(row)
            h.setContentsMargins(6, 2, 6, 2)
            left = mt.remaining_s(j)
            col = "#3dff9a" if left <= 0 else "#cfe7ff"
            name = j.get("label", "Refinery") + (f"  ·  {j['note']}" if j.get("note") else "")
            h.addWidget(_lab_raw(name, "color:#ffe3a8;font-size:16px;font-weight:800;"), 3)
            cd = mt.fmt_countdown(left)
            h.addWidget(_lab_raw(L("DONE") if cd == "DONE" else cd,
                                 f"color:{col};font-size:20px;font-weight:900;font-family:Consolas;"), 1)
            rm = _btn("REMOVE", h=34)
            rm.clicked.connect(lambda _=False, jid=j.get("id"): self.remove_job(jid))
            h.addWidget(rm, 0)
            self.jobsBox.addWidget(row)
        self.jobsBox.addStretch(1)

    def check_due(self) -> list:
        """Called by the dash once a second, even while the drawer is closed."""
        due = mt.due_jobs(self.jobs)
        if due:
            self.jobs = mt.mark_alerted(self.jobs, [j.get("id") for j in due])
            mt.save_jobs(self.jobs)
            self.refresh_jobs(force=True)
        return due

    def retranslate(self):
        _retranslate_children(self)
        self.recalc()
        self._refresh_targets()


def _lab_raw(text, css):
    l = QLabel(text)
    l.setStyleSheet(css)
    return l


def dash_prefs_path():
    try:
        import nativedash
        return nativedash.PREFS
    except Exception:
        return dt.HERE / "native_dash.json"


# --------------------------------------------------------------------------- CONFIG -> PANELS
class PanelsConfigPage(QWidget):
    def __init__(self, dash):
        super().__init__(dash)
        self.dash = dash
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(10)
        v.addWidget(_lab("DASHBOARD PANELS", "color:#b8f6ff;font-size:18px;font-weight:900;"))
        v.addWidget(_lab("Tap a panel to show or hide it. Hidden panels collapse and the rest fill the screen.",
                         "color:#8fb8d4;font-size:14px;"))
        g = QGridLayout()
        g.setSpacing(10)
        self.panelBtns = {}
        for i, (pid, name) in enumerate(dt.PANELS):
            b = _btn(name, h=64)
            b.clicked.connect(lambda _=False, p=pid: self.dash.wave1_toggle_panel(p))
            g.addWidget(b, i // 3, i % 3)
            self.panelBtns[pid] = b
        v.addLayout(g)
        row = QHBoxLayout()
        self.showAll = _btn("SHOW ALL PANELS", h=52)
        self.showAll.clicked.connect(lambda: self.dash.wave1_show_all_panels())
        row.addWidget(self.showAll, 1)
        self.atcBtn = _btn("ATC DEPARTURE REMINDER: ON", h=52)
        self.atcBtn.clicked.connect(lambda: self.dash.wave1_toggle_atc())
        row.addWidget(self.atcBtn, 1)
        v.addLayout(row)
        v.addWidget(_lab("ATC reminder: when you tap ATC while landed or gear down, Dash asks "
                         "\"Need to repair, rearm, or refuel?\" before calling ATC.", "color:#8fb8d4;font-size:14px;"))
        v.addStretch(1)
        self.refresh()

    def refresh(self):
        hidden = set(self.dash.wave1.get("hidden_panels") or [])
        for pid, b in self.panelBtns.items():
            name = dict(dt.PANELS)[pid]
            b.setText(L(name) + "  ·  " + (L("HIDDEN") if pid in hidden else L("SHOWN")))
            _set_flag(b, "on", pid not in hidden)
        on = bool(self.dash.wave1.get("atc_reminder", dt.ATC_REMINDER_DEFAULT))
        self.atcBtn.setText(L("ATC DEPARTURE REMINDER") + ": " + (L("ON") if on else L("OFF")))
        _set_flag(self.atcBtn, "on", on)

    def retranslate(self):
        _retranslate_children(self)
        self.refresh()


# --------------------------------------------------------------------------- CONFIG -> keybind tools
_QT_KEY_NAMES = {
    Qt.Key_Space: "space", Qt.Key_Escape: "esc", Qt.Key_Return: "enter", Qt.Key_Enter: "enter",
    Qt.Key_Tab: "tab", Qt.Key_Backspace: "backspace", Qt.Key_Delete: "delete", Qt.Key_Insert: "insert",
    Qt.Key_Home: "home", Qt.Key_End: "end", Qt.Key_PageUp: "pageup", Qt.Key_PageDown: "pagedown",
    Qt.Key_Left: "left", Qt.Key_Right: "right", Qt.Key_Up: "up", Qt.Key_Down: "down",
}


def qt_event_combo(e) -> str:
    k = e.key()
    if k in (Qt.Key_Control, Qt.Key_Alt, Qt.Key_Shift, Qt.Key_Meta, Qt.Key_AltGr):
        return ""
    if Qt.Key_F1 <= k <= Qt.Key_F24:
        name = f"f{k - Qt.Key_F1 + 1}"
    elif k in _QT_KEY_NAMES:
        name = _QT_KEY_NAMES[k]
    else:
        t = e.text() or QKeySequence(k).toString()
        name = t.lower()
    mods = e.modifiers()
    return dt.qt_combo(name, ctrl=bool(mods & Qt.ControlModifier), alt=bool(mods & Qt.AltModifier),
                       shift=bool(mods & Qt.ShiftModifier), altgr=bool(mods & Qt.GroupSwitchModifier))


class KeyCaptureEdit(QLineEdit):
    captured = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setReadOnly(True)
        self.setPlaceholderText(L("PRESS ANY KEY TO INSPECT"))
        self.setAlignment(Qt.AlignCenter)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setStyleSheet(EDIT_CSS + "QLineEdit{font-size:18px;font-weight:800;}")
        self.setMinimumHeight(46)

    def keyPressEvent(self, e):
        combo = qt_event_combo(e)
        if combo:
            self.captured.emit(combo)
        e.accept()


class KeybindToolsBox(QWidget):
    def __init__(self, dash):
        super().__init__(dash)
        self.dash = dash
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(6)
        row = QHBoxLayout()
        self.capture = KeyCaptureEdit()
        self.capture.captured.connect(self.inspect)
        row.addWidget(self.capture, 2)
        self.inspectLbl = _lab("", "color:#cfe7ff;font-size:15px;font-weight:700;")
        self.inspectLbl.setWordWrap(True)
        row.addWidget(self.inspectLbl, 3)
        v.addLayout(row)
        self.clashLbl = _lab("", "color:#cfe7ff;font-size:14px;font-weight:700;")
        self.clashLbl.setWordWrap(True)
        self.clashLbl.setTextFormat(Qt.RichText)
        v.addWidget(self.clashLbl)
        arow = QHBoxLayout()
        self.adaptBtn = _btn("ADAPTIVE CONTROLS: OFF", h=44)
        self.adaptBtn.clicked.connect(lambda: self.dash.wave1_toggle_adaptive())
        arow.addWidget(self.adaptBtn, 2)
        self.resetBtn = _btn("RESET ORDER", h=44)
        self.resetBtn.clicked.connect(lambda: self.dash.wave1_reset_adaptive())
        arow.addWidget(self.resetBtn, 1)
        v.addLayout(arow)
        v.addWidget(_lab("Adaptive controls float your most-tapped ship buttons to the front of the controls.",
                         "color:#8fb8d4;font-size:13px;"))
        self.refresh()

    def binds(self):
        return dt.load_keybinds()

    def inspect(self, combo):
        self.capture.setText(combo.upper())
        acts = dt.actions_for_key(self.binds(), combo)
        if not acts:
            self.inspectLbl.setText(f"{combo.upper()} — " + L("no Dash action uses this key"))
        else:
            self.inspectLbl.setText(f"{combo.upper()} → " + ", ".join(
                a["label"] + (" (" + L("hold") + ")" if a["hold"] else "") for a in acts))

    def refresh(self):
        groups = dt.find_clashes(self.binds())
        clashes = [g for g in groups if g["kind"] == "clash"]
        pairs = [g for g in groups if g["kind"] == "tap_hold"]
        lines = []
        if not clashes:
            lines.append("<span style='color:#3dff9a'>✓ " + L("No keybind clashes") + "</span>")
        for g in clashes:
            lines.append("<span style='color:#ffb62e'>⚠ " + g["combo"].upper() + "</span> — " +
                         ", ".join(g["actions"]))
        if pairs:
            lines.append("<span style='color:#6d8aa5'>" + L("Tap / hold pairs (normal)") + ": " +
                         "; ".join(g["combo"].upper() for g in pairs) + "</span>")
        self.clashLbl.setText("<br>".join(lines))
        on = bool(self.dash.wave1.get("adaptive", dt.ADAPTIVE_DEFAULT))
        self.adaptBtn.setText(L("ADAPTIVE CONTROLS") + ": " + (L("ON") if on else L("OFF")))
        _set_flag(self.adaptBtn, "on", on)

    def retranslate(self):
        _retranslate_children(self)
        self.capture.setPlaceholderText(L("PRESS ANY KEY TO INSPECT"))
        self.refresh()



# --------------------------------------------------------------------------- wiring
UTIL_IDS = ("lamp", "gear", "doors", "lights", "atc", "lock_doors")
TOGGLE_IDS = ("vtol", "coupled", "gsafe", "esp", "spd_lim", "cruise", "hail", "chat")


def install(dash):
    sec = dash.prefs.get("wave1") if isinstance(dash.prefs.get("wave1"), dict) else {}
    dash.wave1 = dict(sec)
    dash.wave1.setdefault("atc_reminder", dt.ATC_REMINDER_DEFAULT)
    dash.wave1.setdefault("adaptive", dt.ADAPTIVE_DEFAULT)
    dash.wave1["hidden_panels"] = dt.clean_hidden(dash.wave1.get("hidden_panels"))
    if not isinstance(dash.wave1.get("adaptive_counts"), dict):
        dash.wave1["adaptive_counts"] = {}
    dash.atcBanner = AtcBanner(dash)
    dash.alertBanner = AlertBanner(dash)
    dash.mineTools = MiningToolsPanel(dash)
    dash.poiIndex = dt.PoiIndex()
    dash._qt_hint_cache = (None, None)
    dash._adaptive_grids = []
    for ids, btns, cols in ((UTIL_IDS, dash.utilBtns, 3), (TOGGLE_IDS, dash.toggleBtns, 4)):
        first = btns.get(ids[0])
        grid = _grid_of(first)
        if grid is not None:
            dash._adaptive_grids.append((grid, [i for i in ids if i in btns], btns, cols))
    for ids, btns, _c in ((UTIL_IDS, dash.utilBtns, 3), (TOGGLE_IDS, dash.toggleBtns, 4)):
        for bid in ids:
            b = btns.get(bid)
            if b is not None:
                b.clicked.connect(lambda _=False, k=bid: _count_tap(dash, k))
    cfg = getattr(dash, "config", None)
    if cfg is not None:
        try:
            cfg.panelsPage = PanelsConfigPage(dash)
            cfg.add_section("panels", "PANELS", cfg.panelsPage)
        except Exception:
            pass
        try:
            page = cfg.stack.widget(cfg.navBtns["controls"][1])
            lay = page.layout()
            cfg.keyTools = KeybindToolsBox(dash)
            lay.insertWidget(max(0, lay.count() - 1), cfg.keyTools, 0)
        except Exception:
            pass
    dash._refineryTimer = QTimer(dash)
    dash._refineryTimer.timeout.connect(lambda: refinery_tick(dash))
    dash._refineryTimer.start(1000)
    apply_adaptive(dash)


def _grid_of(widget):
    if widget is None:
        return None
    parent = widget.parentWidget()
    lay = parent.layout() if parent is not None else None
    if lay is None:
        return None
    for i in range(lay.count()):
        sub = lay.itemAt(i).layout()
        if sub is not None and sub.indexOf(widget) >= 0 and hasattr(sub, "getItemPosition"):
            return sub
    return None


def _count_tap(dash, bid):
    if not dash.wave1.get("adaptive", False):
        return
    dash.wave1_save({"adaptive_counts": dt.record_tap(dash.wave1.get("adaptive_counts"), bid)})
    apply_adaptive(dash)


def apply_adaptive(dash):
    enabled = bool(dash.wave1.get("adaptive", False))
    counts = dash.wave1.get("adaptive_counts") or {}
    for grid, ids, btns, cols in getattr(dash, "_adaptive_grids", []):
        order = dt.adaptive_order(ids, counts, enabled)
        if order == getattr(grid, "_w1_order", None):
            continue
        for bid in ids:
            grid.removeWidget(btns[bid])
        for i, bid in enumerate(order):
            grid.addWidget(btns[bid], i // cols, i % cols)
        grid._w1_order = order
        grid.invalidate()


def _send_atc(dash):
    dash.action("v_atc_request")


def atc_tap(dash):
    M = dash.m
    loc = ""
    try:
        l = M.location() or {}
        loc = " ".join(str(x) for x in (l.get("hierarchy") or [])) + " " + str(l.get("jurisdiction") or "")
    except Exception:
        pass
    ground = dt.ship_on_ground(M.g(dm_V(dash) + "flight.state.isLanded"),
                               M.en(dm_V(dash) + "flight.state.gear"),
                               M.num(dm_I(dash) + "speed"), loc)
    decision = dt.atc_decision(bool(dash.wave1.get("atc_reminder", True)), ground)
    if decision == "remind":
        dash.atcBanner.ask(lambda: _send_atc(dash))
        return decision
    _send_atc(dash)
    if decision == "toast":
        dash.toast(L("ATC sent"))
    return decision


def dm_V(dash):
    import dashmodel
    return dashmodel.V


def dm_I(dash):
    import dashmodel
    return dashmodel.I


def refinery_tick(dash):
    mt_panel = getattr(dash, "mineTools", None)
    if mt_panel is None:
        return
    due = mt_panel.check_due()
    if not due:
        return
    names = ", ".join(j.get("label", "Refinery") + (f" ({j['note']})" if j.get("note") else "") for j in due)
    dash.alertBanner.alert(L("REFINERY JOB DONE") + " — " + names)
    try:
        if not bool(dash.m.APEX.get("muted")):
            from PySide6.QtWidgets import QApplication
            QApplication.beep()
    except Exception:
        pass


def N_qt_lines(dash):
    """(headline, detail) for the snapshot's nearest_qt (computed in verseguide.py), or ("", "")."""
    import nativedash as _nd
    return _nd.nav_qt_lines(getattr(dash, "vg", None))


def qt_hint_text(dash) -> str:
    vg = getattr(dash, "vg", None)
    route = (vg or {}).get("route") or {} if isinstance(vg, dict) else {}
    to = route.get("to") or {}
    key = (to.get("name"), to.get("lat_deg"), to.get("lon_deg"), route.get("body_name"))
    cached_key, cached = getattr(dash, "_qt_hint_cache", (None, None))
    if key != cached_key:
        try:
            cached = dt.nav_qt_hint(vg, dash.poiIndex)
        except Exception:
            cached = None
        dash._qt_hint_cache = (key, cached)
    return dt.fmt_qt_hint(cached)


def _layout_containing(lay, widget):
    if lay is None:
        return None
    for i in range(lay.count()):
        it = lay.itemAt(i)
        if it.widget() is widget:
            return lay
        sub = it.layout()
        if sub is not None:
            got = _layout_containing(sub, widget)
            if got is not None:
                return got
    return None


def _set_vis(w, visible):
    if w is not None and w.isHidden() == visible:
        w.setVisible(visible)


def apply_layout(dash, view):
    hidden = dash.wave1.get("hidden_panels") or []
    plan = dt.column_plan(hidden, view)
    cols = getattr(dash, "_columns", {})
    for name, col in cols.items():
        hide = plan["hidden_columns"].get(name, False)
        if hide and not col.isHidden():
            col.hide()
        elif not hide and col.isHidden():
            col.show()
        st = plan["stretch"].get(name)
        lay = getattr(dash, "bodyLayout", None)
        if lay is not None and st is not None and lay.stretch(lay.indexOf(col)) != st:
            lay.setStretch(lay.indexOf(col), st)
    ch = dt.center_hidden(hidden, view)
    if (view or "").upper() == "FLIGHT":
        _set_vis(dash.compass, "compass" not in ch)
        for lamp in dash.annCenter.values():
            _set_vis(lamp, "status" not in ch)
        _set_vis(dash.combatFlight, "combat" not in ch)
        _set_vis(dash.navCard, "navcard" not in ch)
    # nearest QT marker on NAV
    hint = ""
    try:
        hint = qt_hint_text(dash)
    except Exception:
        hint = ""
    np_ = getattr(dash, "navPanel", None)
    if np_ is not None:
        lbl = getattr(np_, "qtHint", None)
        if lbl is None:
            lbl = QLabel("")
            lbl.setAlignment(Qt.AlignCenter)
            lbl.setWordWrap(True)
            lbl.setStyleSheet("QLabel{color:#9fe3ff;font-size:15px;font-weight:800;font-family:Consolas;background:transparent;}")
            side = _layout_containing(np_.layout(), np_.stats) or np_.layout()
            side.insertWidget(side.indexOf(np_.stats) + 1, lbl)
            np_.qtHint = lbl
        try:
            head, detail = N_qt_lines(dash)
        except Exception:
            head, detail = "", ""
        if head:
            txt = head + ("\n" + detail if detail else "")
        else:
            txt = hint
        if lbl.text() != txt:
            lbl.setText(txt)
        lbl.setVisible(bool(txt))
        if head and not getattr(lbl, "_nd_qt_styled", False):
            lbl.setStyleSheet("QLabel{color:#9fe8ff;font-size:13px;font-weight:800;font-family:Consolas;"
                              "background:#061826;border:1px solid #1f6f96;border-radius:4px;padding:2px 6px;}")
            lbl._nd_qt_styled = True
    mgr = getattr(dash, "overlays", None)
    if mgr is not None:
        try:
            win = mgr.window("nav")
            if win is not None and win.data.get("qt_hint", "") != hint:
                win.data["qt_hint"] = hint
                win.update()
        except Exception:
            pass
    if getattr(dash, "mineTools", None) is not None and (view or "").upper() != "MINING"             and not dash.mineTools.isHidden():
        dash.mineTools.hide()


def place_all(dash):
    for name in ("atcBanner", "alertBanner"):
        b = getattr(dash, name, None)
        if b is not None and not b.isHidden():
            b.place()
    m = getattr(dash, "mineTools", None)
    if m is not None and not m.isHidden():
        m.place()
