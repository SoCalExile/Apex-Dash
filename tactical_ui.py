"""Apex Dash - Tactical suite UI (PySide6), wired from nativedash.py with tactical_ui.install(dash).

  TacPanel   header TAC drawer with 3 tabs:
             TACTICAL    Shield Auto-Balancer | Target Intel & Range Delta Audio | Planetary Autopilot
             UEX PROFIT  live UEX route / commodity scanner + terminal text lookup
             SHIP INTEL  quick ship lookup + Target Intel overlay toggle

Shield Auto-Balancer, Range Delta Audio and Planetary Autopilot are OFF / DISARMED on every launch.
Game actions go through the dash's existing 5.0 TriggerGameAction path (dash.action).
"""
from __future__ import annotations

import threading
from pathlib import Path
import time

from PySide6.QtCore import Qt, QObject, QTimer, Signal
from PySide6.QtWidgets import (QApplication, QWidget, QLabel, QPushButton, QHBoxLayout, QVBoxLayout,
                               QGridLayout, QFrame, QLineEdit, QScrollArea, QStackedWidget, QSizePolicy,
                               QComboBox)

import tactical_tools as tt
import autopilot as ap
import uex_profit as uex
import target_ocr as tocr

try:
    import overlays as ov
except Exception:                                   # pragma: no cover
    ov = None

TICK_MS = 500
AP_TICK_MS = 700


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
EDIT_CSS = "QLineEdit,QComboBox{background:#050d18;color:#dff8ff;border:1px solid #2a6a94;padding:3px 6px;font-size:15px;}"
CARD_CSS = "QFrame#tacCard{background:#07131f;border:1px solid #1e3a52;border-radius:5px;}"


def _btn(text, h=38):
    b = QPushButton(text)
    b.setStyleSheet(BTN_CSS)
    b.setMinimumHeight(h)
    b.setFocusPolicy(Qt.NoFocus)
    b.setProperty("src", text)
    return b


def _flag(b, name, on):
    if b.property(name) != ("1" if on else "0"):
        b.setProperty(name, "1" if on else "0")
        b.style().unpolish(b)
        b.style().polish(b)


def _lab(text="", css="color:#bfe9ff;font-size:14px;font-weight:700;"):
    l = QLabel(L(text) if text else "")
    l.setStyleSheet(css)
    l.setProperty("src", text)
    l.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
    return l


def _edit(ph=""):
    e = QLineEdit()
    e.setPlaceholderText(L(ph) if ph else "")
    e.setStyleSheet(EDIT_CSS)
    e.setMinimumHeight(36)
    return e


def _card(title):
    f = QFrame()
    f.setObjectName("tacCard")
    f.setStyleSheet(CARD_CSS)
    v = QVBoxLayout(f)
    v.setContentsMargins(10, 6, 10, 8)
    v.setSpacing(5)
    v.addWidget(_lab(title, "color:#7fe6ff;font-size:16px;font-weight:900;letter-spacing:.06em;"))
    return f, v


def _scroll(inner):
    sa = QScrollArea()
    sa.setWidgetResizable(True)
    sa.setFrameShape(QFrame.NoFrame)
    sa.setWidget(inner)
    sa.setStyleSheet("QScrollArea{background:transparent;} QScrollArea > QWidget > QWidget{background:transparent;}")
    return sa


class _Bridge(QObject):
    done = Signal(object)


_BG_BRIDGES = []          # keep signal bridges alive until the GUI thread has delivered the result


def run_bg(owner, fn, done):
    """Run fn() on a daemon thread and deliver its result to done() on the GUI thread.

    The bridge is parented to owner AND held in _BG_BRIDGES so it cannot be garbage-collected while
    the worker thread is about to emit. Delivery uses an explicit queued connection, so done() always
    runs on the thread that owns the bridge (the GUI thread), never on the worker thread."""
    br = _Bridge(owner)
    _BG_BRIDGES.append(br)

    def deliver(res):
        try:
            done(res)
        except RuntimeError:
            pass
        finally:
            try:
                _BG_BRIDGES.remove(br)
            except ValueError:
                pass
    br.done.connect(deliver, Qt.QueuedConnection)

    def work():
        try:
            res = fn()
        except Exception as e:
            res = {"ok": False, "error": type(e).__name__}
        try:
            br.done.emit(res)
        except RuntimeError:
            pass
    threading.Thread(target=work, daemon=True).start()
    return br


def betty_muted(dash) -> bool:
    try:
        return bool((getattr(dash.m, "APEX", None) or {}).get("muted"))
    except Exception:
        return False


def nav_bearing(dash):
    vg = getattr(dash, "vg", None)
    if ov is not None and isinstance(vg, dict):
        try:
            return ov.nav_target(vg).get("target_bearing")
        except Exception:
            return None
    return None


def nav_target_name(dash) -> str:
    vg = getattr(dash, "vg", None)
    if ov is not None and isinstance(vg, dict):
        try:
            return ov.nav_target(vg).get("target_name") or ""
        except Exception:
            return ""
    return ""


class TacPanel(QFrame):
    TABS = (("tactical", "TACTICAL"), ("uex", "UEX PROFIT"), ("intel", "SHIP INTEL"))

    def __init__(self, dash):
        super().__init__(dash)
        self.dash = dash
        self.setObjectName("tacPanel")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setStyleSheet("#tacPanel{background:#050c14;border:2px solid #2a6a94;border-radius:8px;}")
        self.cfg = tt.load_config()
        self.balancer = tt.ShieldBalancer(self.cfg["shield_drop_pct"], self.cfg["shield_window_s"],
                                          self.cfg["shield_cooldown_s"], self.cfg["shield_quiet_s"])
        self.tracker = tt.RangeDeltaTracker(deadband_ms=self.cfg["range_deadband_ms"])
        self.audio = tt.RangeAudioGate(self.cfg["range_audio_cooldown_s"])
        self.autopilot = ap.PlanetaryAutopilot()
        self.autopilot.set_altitude(self.cfg.get("ap_target_alt_m") or 1500)
        self.manual_target = ""
        self.manual_distance = None
        self.last_intel = None
        self.range_state = tt.UNKNOWN
        self.sent_actions: list[str] = []
        self.spoken: list[str] = []
        self.speaker = tt.speak_async
        self.focus_check = ap.game_focused
        self.uex = uex.UexClient(api_key=self.cfg.get("uex_api_key", ""))
        self.uex_data = None
        self.uex_routes = None
        self.uex_sort = "profit"
        self.scu = 96
        # Target HUD OCR (read-only). Settings persist; the worker only captures while gated.
        self.ocr_enabled = bool(self.cfg.get("target_ocr_enabled", True))
        self.ocr_region = tocr.clean_region(self.cfg.get("target_ocr_region"))
        self.ocr_custom = tocr.clean_custom(self.cfg.get("target_ocr_custom"))
        self._ocr_gate_ok = False
        self._ocr_lock = threading.Lock()
        self._ocr_latest = None
        self._ocr_seen_seq = 0
        self.ocr_snap = None
        self.ocr_live_ship = ""
        self.ocr_live_display = ""
        self.ocr_live_pilot = ""
        self.ocr_locked = False
        self.closure = tocr.ClosureTracker()
        self._closure_beep_t = None
        self.ocr_status = ""
        self.ocr_focus_check = ap.game_focused
        self.ocr_worker = tocr.TargetOcrWorker(gate=self._ocr_gate, on_result=self._ocr_result,
                                               hz=self.cfg.get("target_ocr_hz", 2.0),
                                               region=self.ocr_region, custom=self.ocr_custom)
        self.ocr_worker.start()
        self.destroyed.connect(lambda *_: self.ocr_worker.stop())

        root = QVBoxLayout(self)
        root.setContentsMargins(12, 8, 12, 10)
        root.setSpacing(6)
        top = QHBoxLayout()
        top.addWidget(_lab("TACTICAL", "color:#dff6ff;font-size:20px;font-weight:900;letter-spacing:.08em;"))
        self.hdrStatus = _lab("", "color:#9fe3ff;font-size:14px;font-weight:800;")
        top.addWidget(self.hdrStatus, 1)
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
        self.stack = QStackedWidget()
        self.stack.addWidget(_scroll(self._tactical_page()))
        self.stack.addWidget(self._uex_page())
        self.stack.addWidget(_scroll(self._intel_page()))
        root.addWidget(self.stack, 1)
        self.show_tab("tactical")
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
            self.refresh_ui()
            if self.uex_data is None:
                self.uex_load(False)
        else:
            self.hide()

    def show_tab(self, key):
        idx = [k for k, _ in self.TABS].index(key)
        self.stack.setCurrentIndex(idx)
        for k, b in self.tabBtns.items():
            _flag(b, "on", k == key)
        if key == "uex" and self.uex_data is None:
            self.uex_load(False)

    # ------------------------------------------------------------------ TACTICAL tab
    def _tactical_page(self):
        page = QWidget()
        g = QGridLayout(page)
        g.setContentsMargins(0, 0, 0, 0)
        g.setSpacing(8)

        # shield balancer
        c, v = _card("SHIELD AUTO-BALANCER")
        row = QHBoxLayout()
        self.shBtn = _btn("SHIELD BALANCER: OFF", 46)
        self.shBtn.clicked.connect(self.toggle_balancer)
        row.addWidget(self.shBtn, 2)
        self.shStatus = _lab("OFF", "color:#9fe3ff;font-size:15px;font-weight:900;")
        row.addWidget(self.shStatus, 2)
        v.addLayout(row)
        row = QHBoxLayout()
        row.addWidget(_lab("Trigger drop %"), 2)
        for d in (-1, 1):
            b = _btn("−" if d < 0 else "+", 36)
            b.setFixedWidth(52)
            b.clicked.connect(lambda _=False, dd=d: self.adjust_drop(dd))
            row.addWidget(b)
            if d < 0:
                self.shDrop = _lab("3%", "color:#dff6ff;font-size:16px;font-weight:900;")
                self.shDrop.setAlignment(Qt.AlignCenter)
                row.addWidget(self.shDrop, 1)
        v.addLayout(row)
        self.shFaces = _lab("Faces: —", "color:#bfe9ff;font-size:14px;font-weight:700;font-family:Consolas;")
        v.addWidget(self.shFaces)
        v.addWidget(_lab("Opt-in. Only acts while you are in the pilot seat, ship power and shields on, and airborne. "
                         "Shunts are rate-limited and shields re-balance after 6 s without hits.",
                         "color:#7fa6c4;font-size:12px;font-weight:600;"))
        v.addStretch(1)
        g.addWidget(c, 0, 0)

        # target intel + range audio
        c, v = _card("TARGET INTEL & RANGE AUDIO")
        row = QHBoxLayout()
        self.tgtEdit = _edit("Target ship (e.g. RSI_Perseus)")
        self.tgtEdit.returnPressed.connect(self.apply_manual_target)
        row.addWidget(self.tgtEdit, 3)
        b = _btn("SET", 36)
        b.clicked.connect(self.apply_manual_target)
        row.addWidget(b)
        b = _btn("CLEAR", 36)
        b.clicked.connect(self.clear_manual_target)
        row.addWidget(b)
        v.addLayout(row)
        row = QHBoxLayout()
        row.addWidget(_lab("Distance"), 1)
        self.distEdit = _edit("metres, e.g. 2500")
        self.distEdit.returnPressed.connect(self.add_manual_distance)
        row.addWidget(self.distEdit, 2)
        b = _btn("ADD SAMPLE", 36)
        b.clicked.connect(self.add_manual_distance)
        row.addWidget(b)
        v.addLayout(row)
        self.tgtInfo = _lab("No target", "color:#dff6ff;font-size:15px;font-weight:800;")
        self.tgtInfo.setWordWrap(True)
        v.addWidget(self.tgtInfo)
        self.rangeLbl = _lab("RANGE: —", "color:#9fe3ff;font-size:18px;font-weight:900;font-family:Consolas;")
        v.addWidget(self.rangeLbl)
        row = QHBoxLayout()
        self.audioBtn = _btn("RANGE AUDIO: OFF", 42)
        self.audioBtn.clicked.connect(self.toggle_audio)
        row.addWidget(self.audioBtn, 2)
        self.ovlBtn = _btn("TARGET INTEL OVERLAY", 42)
        self.ovlBtn.clicked.connect(self.toggle_target_overlay)
        row.addWidget(self.ovlBtn, 2)
        v.addLayout(row)
        v.addWidget(_lab("Says “Target closing” / “Target opening” on a change, at most once every 9 s, "
                         "and stays silent while Betty is muted.", "color:#7fa6c4;font-size:12px;font-weight:600;"))
        # Target HUD OCR
        row = QHBoxLayout()
        self.ocrBtn = _btn("TARGET OCR: ON", 38)
        self.ocrBtn.clicked.connect(self.toggle_ocr)
        row.addWidget(self.ocrBtn, 2)
        self.ocrRegion = QComboBox()
        self.ocrRegion.setStyleSheet(EDIT_CSS)
        self.ocrRegion.setMinimumHeight(38)
        self.ocrRegion.setFocusPolicy(Qt.NoFocus)
        for key in tocr.REGION_ORDER:
            if key == "custom" and self.ocr_region != "custom":
                continue
            self.ocrRegion.addItem(L(tocr.REGION_LABELS[key]), key)
        self.ocrRegion.setCurrentIndex(max(0, self.ocrRegion.findData(self.ocr_region)))
        self.ocrRegion.currentIndexChanged.connect(self.change_ocr_region)
        row.addWidget(self.ocrRegion, 2)
        self.ocrSnapBtn = _btn("TEST SNAP", 38)
        self.ocrSnapBtn.clicked.connect(self.test_ocr_snap)
        row.addWidget(self.ocrSnapBtn, 1)
        v.addLayout(row)
        self.ocrLbl = _lab("OCR: idle", "color:#9fe3ff;font-size:14px;font-weight:800;font-family:Consolas;")
        v.addWidget(self.ocrLbl)
        note = _lab("Reads your locked target from the HUD (read-only). Runs while the Target Intel overlay "
                    "is open, Star Citizen is focused and you are seated in a ship.",
                    "color:#7fa6c4;font-size:12px;font-weight:600;")
        note.setWordWrap(True)
        v.addWidget(note)
        v.addStretch(1)
        g.addWidget(c, 0, 1)

        # autopilot
        c, v = _card("PLANETARY AUTOPILOT · HEADING & ALTITUDE HOLD")
        self.apStatus = _lab("AP: OFF", "color:#9fe3ff;font-size:20px;font-weight:900;")
        v.addWidget(self.apStatus)
        row = QHBoxLayout()
        row.addWidget(_lab("Heading"), 1)
        self.hdgEdit = _edit("0–359")
        self.hdgEdit.setFixedWidth(110)
        row.addWidget(self.hdgEdit)
        b = _btn("SET HDG", 36)
        b.clicked.connect(self.set_heading_from_edit)
        row.addWidget(b)
        self.navLockBtn = _btn("NAV TARGET LOCK", 36)
        self.navLockBtn.clicked.connect(self.toggle_nav_lock)
        row.addWidget(self.navLockBtn, 1)
        v.addLayout(row)
        row = QHBoxLayout()
        row.addWidget(_lab("Altitude"), 1)
        for txt, delta in (("−500", -500), ("−100", -100), ("+100", 100), ("+500", 500)):
            b = _btn(txt, 36)
            b.clicked.connect(lambda _=False, dd=delta: self.adjust_alt(dd))
            row.addWidget(b)
        for alt in (1500, 3000, 5000):
            b = _btn(f"{alt}m", 36)
            b.clicked.connect(lambda _=False, a=alt: self.set_alt(a))
            row.addWidget(b)
        v.addLayout(row)
        self.apTargets = _lab("", "color:#dff6ff;font-size:15px;font-weight:800;font-family:Consolas;")
        v.addWidget(self.apTargets)
        row = QHBoxLayout()
        self.engageBtn = _btn("ENGAGE", 56)
        self.engageBtn.clicked.connect(self.engage_ap)
        row.addWidget(self.engageBtn, 1)
        self.disengageBtn = _btn("DISENGAGE", 56)
        _flag(self.disengageBtn, "danger", True)
        self.disengageBtn.clicked.connect(lambda: self.disengage_ap("manual"))
        row.addWidget(self.disengageBtn, 1)
        v.addLayout(row)
        self.apMsg = _lab("", "color:#ffb62e;font-size:14px;font-weight:800;")
        self.apMsg.setWordWrap(True)
        v.addWidget(self.apMsg)
        v.addWidget(_lab("Opt-in. Only nudges while Star Citizen is focused, you are in the pilot seat, power is on "
                         "and you are airborne. Disengages instantly on seat exit, landing / gear down, damage, "
                         "interdiction or DISENGAGE. Needs keyboard pitch / yaw binds for nudges.",
                         "color:#7fa6c4;font-size:12px;font-weight:600;"))
        g.addWidget(c, 1, 0, 1, 2)
        g.setColumnStretch(0, 1)
        g.setColumnStretch(1, 1)
        return page

    # ------------------------------------------------------------------ UEX tab
    def _uex_page(self):
        page = QWidget()
        v = QVBoxLayout(page)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(6)
        row = QHBoxLayout()
        row.addWidget(_lab("Ship SCU"))
        self.scuEdit = _edit("SCU")
        self.scuEdit.setText(str(self.scu))
        self.scuEdit.setFixedWidth(80)
        row.addWidget(self.scuEdit)
        for s in uex.SCU_PRESETS:
            b = _btn(str(s), 34)
            b.setFixedWidth(64)
            b.clicked.connect(lambda _=False, x=s: self.set_scu(x))
            row.addWidget(b)
        row.addWidget(_lab("Budget aUEC"))
        self.budgetEdit = _edit("any")
        self.budgetEdit.setFixedWidth(120)
        row.addWidget(self.budgetEdit)
        row.addWidget(_lab("System"))
        self.sysBox = QComboBox()
        self.sysBox.addItems(list(uex.SYSTEMS))
        self.sysBox.setStyleSheet(EDIT_CSS)
        self.sysBox.setMinimumHeight(34)
        row.addWidget(self.sysBox)
        v.addLayout(row)
        row = QHBoxLayout()
        row.addWidget(_lab("From terminal"))
        self.originEdit = _edit("optional, e.g. Area 18")
        row.addWidget(self.originEdit, 2)
        row.addWidget(_lab("Sort"))
        self.sortBtns = {}
        for key, label in uex.SORTS:
            b = _btn(label, 34)
            b.clicked.connect(lambda _=False, k=key: self.set_sort(k))
            row.addWidget(b)
            self.sortBtns[key] = b
        b = _btn("SCAN", 34)
        _flag(b, "on", True)
        b.clicked.connect(self.rank_uex)
        row.addWidget(b)
        self.uexRefresh = _btn("↻ UEX", 34)
        self.uexRefresh.clicked.connect(lambda: self.uex_load(True))
        row.addWidget(self.uexRefresh)
        v.addLayout(row)
        self.uexStatus = _lab("UEX: loading…", "color:#9fe3ff;font-size:13px;font-weight:800;")
        v.addWidget(self.uexStatus)
        self.uexResults = _lab("", "color:#dff6ff;font-size:14px;font-weight:700;font-family:Consolas;")
        self.uexResults.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        self.uexResults.setTextFormat(Qt.RichText)
        v.addWidget(_scroll(self.uexResults), 1)
        row = QHBoxLayout()
        row.addWidget(_lab("Terminal / contract text"))
        self.termEdit = _edit("paste or type terminal / contract text")
        row.addWidget(self.termEdit, 3)
        b = _btn("PASTE CLIPBOARD", 34)
        b.clicked.connect(self.paste_terminal)
        row.addWidget(b)
        b = _btn("LOOK UP", 34)
        b.clicked.connect(self.lookup_terminal)
        row.addWidget(b)
        v.addLayout(row)
        self.termResult = _lab("", "color:#ffe3a8;font-size:14px;font-weight:800;")
        self.termResult.setWordWrap(True)
        v.addWidget(self.termResult)
        return page

    # ------------------------------------------------------------------ SHIP INTEL tab
    def _intel_page(self):
        page = QWidget()
        v = QVBoxLayout(page)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(6)
        row = QHBoxLayout()
        self.intelEdit = _edit("Ship name, e.g. AEGS_Gladius")
        self.intelEdit.returnPressed.connect(self.lookup_intel)
        row.addWidget(self.intelEdit, 3)
        b = _btn("LOOK UP", 36)
        b.clicked.connect(self.lookup_intel)
        row.addWidget(b)
        b = _btn("USE AS TARGET", 36)
        b.clicked.connect(self.intel_as_target)
        row.addWidget(b)
        self.intelOvlBtn = _btn("TARGET INTEL OVERLAY", 36)
        self.intelOvlBtn.clicked.connect(self.toggle_target_overlay)
        row.addWidget(self.intelOvlBtn)
        v.addLayout(row)
        self.intelResult = _lab("Pick a ship below or type a name.", "color:#dff6ff;font-size:16px;font-weight:800;")
        self.intelResult.setWordWrap(True)
        self.intelResult.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        v.addWidget(self.intelResult)
        grid = QGridLayout()
        grid.setSpacing(5)
        for i, name in enumerate(tt.ship_names()):
            b = _btn(name, 34)
            b.clicked.connect(lambda _=False, n=name: self.show_intel(n))
            grid.addWidget(b, i // 6, i % 6)
        v.addLayout(grid)
        v.addStretch(1)
        return page

    # ------------------------------------------------------------------ actions
    def _send(self, action, hold_ms=None, fallback=None):
        self.sent_actions.append(action)
        try:
            self.dash.action(action, hold_ms=hold_ms, fallback_bind=fallback)
        except Exception:
            pass

    def snap(self):
        return tt.snapshot_from_model(self.dash.m, getattr(self.dash, "combat", None))

    # shield
    def toggle_balancer(self):
        self.balancer.set_enabled(not self.balancer.enabled)
        self.refresh_ui()

    def adjust_drop(self, d):
        self.balancer.drop = max(0.01, min(0.25, self.balancer.drop + d / 100.0))
        tt.save_config({"shield_drop_pct": round(self.balancer.drop * 100, 1)})
        self.refresh_ui()

    # target
    def apply_manual_target(self):
        self.manual_target = self.tgtEdit.text().strip()
        self.tracker.reset()
        self.refresh_ui()

    def clear_manual_target(self):
        self.manual_target = ""
        self.manual_distance = None
        self.tgtEdit.clear()
        self.tracker.reset()
        self.refresh_ui()

    def add_manual_distance(self):
        txt = self.distEdit.text().strip().lower().replace(",", "")
        mult = 1.0
        if txt.endswith("km"):
            mult, txt = 1000.0, txt[:-2]
        elif txt.endswith("m"):
            txt = txt[:-1]
        try:
            d = float(txt) * mult
        except ValueError:
            return
        self.manual_distance = d
        # manual samples are typed one at a time; space them 1 s apart so a rate can be estimated
        self._manual_t = getattr(self, "_manual_t", 0.0) + 1.0
        self.tracker.add(self._manual_t, d, self.current_target_name())
        self.distEdit.clear()
        self.after_range_sample()
        self.refresh_ui()

    def toggle_audio(self):
        self.audio.set_enabled(not self.audio.enabled)
        self.refresh_ui()

    def toggle_target_overlay(self):
        mgr = getattr(self.dash, "overlays", None)
        if mgr is None or ov is None or "target" not in ov.KINDS:
            return
        mgr.toggle("target")
        self.refresh_ui()

    # ---- Target HUD OCR
    def target_overlay_open(self) -> bool:
        mgr = getattr(self.dash, "overlays", None)
        try:
            return bool(mgr is not None and ov is not None and "target" in ov.KINDS and mgr.is_enabled("target"))
        except Exception:
            return False

    def _ocr_gate(self) -> bool:
        """Called from the OCR worker thread: only reads cached flags + the foreground window."""
        if not self._ocr_gate_ok:
            return False
        try:
            return bool(self.ocr_focus_check())
        except Exception:
            return False

    def _ocr_result(self, snap, res):
        with self._ocr_lock:
            self._ocr_latest = (dict(snap), res)

    def refresh_ocr_gate(self):
        try:
            ship = tocr.in_ship_mode(getattr(self.dash.m, "S", {}) or {})
        except Exception:
            ship = False
        self._ocr_gate_ok = bool(self.ocr_enabled and self.target_overlay_open() and ship)

    def toggle_ocr(self):
        self.ocr_enabled = not self.ocr_enabled
        tt.save_config({"target_ocr_enabled": self.ocr_enabled})
        if not self.ocr_enabled:
            self.ocr_worker.lock.clear()
            self._clear_ocr_live()
            stop_proc = getattr(self.ocr_worker, "stop_process", None)
            if callable(stop_proc):
                stop_proc()
        self.refresh_ocr_gate()
        self.refresh_ui()

    def change_ocr_region(self, idx):
        key = self.ocrRegion.itemData(idx)
        if not key or key == self.ocr_region:
            return
        self.ocr_region = tocr.clean_region(key)
        self.ocr_worker.set_region(self.ocr_region, self.ocr_custom)
        tt.save_config({"target_ocr_region": self.ocr_region})
        self._clear_ocr_live()
        self.ocr_status = ""
        self.refresh_ui()

    def test_ocr_snap(self):
        self.ocrLbl.setText(L("OCR: reading…"))
        run_bg(self, self.ocr_worker.snap_once, self._ocr_snap_done)

    def _ocr_snap_done(self, res):
        self.ocr_snap = res if isinstance(res, dict) else {"ok": False, "error": "snap failed"}
        self.ocr_status = "SNAP " + tocr.status_text(self.ocr_snap)
        self.refresh_ui()

    def _clear_ocr_live(self):
        if self.ocr_live_ship or self.ocr_live_display:
            self.ocr_live_ship = ""
            self.ocr_live_display = ""
            if not self.manual_target:
                self.tracker.reset()
        self.ocr_live_pilot = ""
        self.ocr_locked = False
        self.closure.reset()

    def apply_ocr(self):
        """UI thread: fold the newest OCR lock snapshot into the target state + range tracker."""
        with self._ocr_lock:
            latest = self._ocr_latest
        if not self.ocr_enabled or latest is None:
            return
        snap, res = latest
        if snap.get("seq") == self._ocr_seen_seq:
            return
        self._ocr_seen_seq = snap.get("seq")
        if not snap.get("locked"):
            self._clear_ocr_live()
        else:
            self.ocr_locked = True
            ship = snap.get("ship") or ""
            if ship and ship != self.ocr_live_ship:
                self.tracker.reset()
                self.closure.reset()
            if snap.get("pilot"):
                self.ocr_live_pilot = str(snap.get("pilot"))
            if ship:
                self.ocr_live_ship = ship
                self.ocr_live_display = snap.get("display") or ship
            fresh = ((res or {}).get("parsed") or {}).get("distance_m") is not None
            if fresh and snap.get("distance_m") is not None and self.manual_distance is None:
                self.tracker.add(time.monotonic(), snap["distance_m"],
                                 self.manual_target or self.ocr_live_ship or None)
                self.closure.add(time.monotonic(), snap["distance_m"],
                                 self.manual_target or self.ocr_live_ship or None)
                self.after_range_sample()
                self._maybe_closing_beep()
        if res is not None:
            if self.ocr_snap is not None and snap.get("locked"):
                self.ocr_snap = None
            if self.ocr_snap is None:
                self.ocr_status = tocr.status_text(res)

    def ocr_status_display(self) -> str:
        if not self.ocr_enabled and self.ocr_snap is None:
            return L("OCR: off")
        txt = self.ocr_status
        if not txt:
            if self.ocr_enabled and not self._ocr_gate_ok:
                return L("OCR: waiting for Target Intel overlay + Star Citizen in focus, seated in ship")
            return L("OCR: idle")
        pre = ""
        if txt.startswith("SNAP "):
            pre, txt = "SNAP ", txt[5:]
        if txt.startswith("OCR unavailable"):
            txt = L("OCR unavailable")
        elif txt.startswith("OCR: no target text found"):
            txt = L("OCR: no target text found") + txt[len("OCR: no target text found"):]
        elif txt == "OCR: idle":
            txt = L(txt)
        return pre + txt

    def current_target_name(self) -> str:
        if self.manual_target:
            return self.manual_target
        if self.ocr_enabled and self.ocr_live_ship:
            return self.ocr_live_display or self.ocr_live_ship
        try:
            t = tt.target_from_state(getattr(self.dash.m, "S", {}) or {})
            return t.get("name") or ""
        except Exception:
            return ""

    def after_range_sample(self):
        st = self.tracker.state()
        self.range_state = st
        phrase = self.audio.check(st, self.tracker.rate(), time.monotonic(), betty_muted(self.dash))
        if phrase:
            self.spoken.append(phrase)
            try:
                self.speaker(phrase)
            except Exception:
                pass

    def _closing_beep_enabled(self) -> bool:
        try:
            import json
            prefs = json.loads((Path(__file__).resolve().parent / "native_dash.json").read_text())
            return bool(prefs.get("closing_beep", True))
        except Exception:
            return True

    def _maybe_closing_beep(self):
        """Rate-limited soft beep while closing on a locked target inside combat range."""
        try:
            now = time.monotonic()
            if tocr.closing_beep_due(self.closure.closure_mps(), self.closure.distance(), self.ocr_locked,
                                    self._closure_beep_t, now, enabled=self._closing_beep_enabled()):
                self._closure_beep_t = now
                import bfs
                bfs.play(bfs.closing_wav())
        except Exception:
            pass

    def target_overlay_data(self) -> dict:
        name = self.current_target_name()
        info = tt.ship_intel(name) if name else None
        rate = self.tracker.rate()
        clo = self.closure.readout() if self.ocr_locked else {"closure_mps": None, "closure_state": "—"}
        return {"name": name, "intel": info, "distance_m": self.tracker.distance(),
                "pilot": self.ocr_live_pilot, "locked": self.ocr_locked,
                "closure_mps": clo.get("closure_mps"), "closure_state": clo.get("closure_state"),
                "state": self.tracker.state(), "rate": rate, "audio_on": self.audio.enabled,
                "balancer": self.balancer.status if self.balancer.enabled else "",
                "autopilot": self.autopilot.status_text() if self.autopilot.state != ap.OFF else ""}

    # autopilot
    def set_heading_from_edit(self):
        try:
            h = float(self.hdgEdit.text().strip())
        except ValueError:
            return
        self.autopilot.set_target_heading(h, False)
        self.refresh_ui()

    def toggle_nav_lock(self):
        b = nav_bearing(self.dash)
        if self.autopilot.nav_lock:
            self.autopilot.nav_lock = False
        elif b is not None:
            self.autopilot.set_target_heading(b, True)
        else:
            self.apMsg.setText(L("No NAV target - pick one in NAV first"))
        self.refresh_ui()

    def adjust_alt(self, d):
        self.autopilot.adjust_altitude(d)
        self.refresh_ui()

    def set_alt(self, a):
        self.autopilot.set_altitude(a)
        self.refresh_ui()

    def engage_ap(self):
        ok, why = self.autopilot.engage(self.snap(), nav_bearing(self.dash), self.focus_check())
        self.apMsg.setText("" if ok else L("Cannot engage") + ": " + why)
        self.refresh_ui()

    def disengage_ap(self, reason="manual"):
        msg = self.autopilot.disengage(reason)
        if msg:
            self.apMsg.setText(msg)
        self.refresh_ui()

    # ------------------------------------------------------------------ ticks
    def tick(self):
        try:
            snap = self.snap()
        except Exception:
            return
        if self.balancer.enabled:
            for a in self.balancer.update(snap):
                self._send(a)
        # telemetry target distance, if the game build exposes it
        t = snap.get("target") or {}
        if not self.manual_target and t.get("name"):
            pass
        if t.get("distance_m") is not None and self.manual_distance is None:
            self.tracker.add(time.monotonic(), t["distance_m"], t.get("name") or self.manual_target)
            self.after_range_sample()
        self.refresh_ocr_gate()
        self.apply_ocr()
        if self.autopilot.state != ap.OFF:
            res = self.autopilot.step(snap, nav_bearing(self.dash), self.focus_check())
            if res.get("message"):
                self.apMsg.setText(res["message"])
            for n in res.get("nudges") or []:
                self._send(n["action"], hold_ms=n.get("hold_ms"), fallback="ap_" + n["action"][2:])
        if ov is not None:
            ov.TARGET_DATA = self.target_overlay_data()
        if not self.isHidden():
            self.refresh_ui()
        self.update_header_button()

    def update_header_button(self):
        b = getattr(self.dash, "tacBtn", None)
        if b is None:
            return
        active = self.balancer.enabled or self.audio.enabled or self.autopilot.state != ap.OFF
        try:
            b.set_base("on" if active else "")
        except Exception:
            pass

    def refresh_ui(self):
        try:
            snap = self.snap()
        except Exception:
            snap = {}
        on = self.balancer.enabled
        self.shBtn.setText(L("SHIELD BALANCER: ON") if on else L("SHIELD BALANCER: OFF"))
        _flag(self.shBtn, "on", on)
        self.shStatus.setText(L(self.balancer.status) if self.balancer.status in ("OFF", "WATCHING") else self.balancer.status)
        self.shDrop.setText(f"{self.balancer.drop * 100:.0f}%")
        faces = snap.get("faces") or []
        names = tt.FACE_LAYOUTS.get(len(faces), ())
        self.shFaces.setText("Faces: " + ("  ".join(f"{n} {int(round(f * 100))}%" for n, f in zip(names, faces))
                                         if names else ("—" if not faces else "single bubble")))
        name = self.current_target_name()
        info = tt.ship_intel(name) if name else None
        if not name:
            self.tgtInfo.setText(L("No target"))
        elif info:
            self.tgtInfo.setText(f"{info['name']} · {info['class']} · {L('Shields')} {info['shields']} · "
                                 f"SCM {info['scm']} / NAV {info['nav']} m/s\n{info['note']}")
        else:
            self.tgtInfo.setText(f"{name} · " + L("no intel for this ship"))
        st = self.tracker.state()
        rate = self.tracker.rate()
        col = {tt.CLOSING: "#ff6a3b", tt.OPENING: "#28e0ff", tt.HOLDING: "#9fe3ff"}.get(st, "#5d84a6")
        rt = "" if rate is None else f"  {rate:+.0f} m/s"
        self.rangeLbl.setText(f"{L('RANGE')}: {tt.fmt_distance(self.tracker.distance())}  {L(st)}{rt}")
        self.rangeLbl.setStyleSheet(f"color:{col};font-size:18px;font-weight:900;font-family:Consolas;")
        self.audioBtn.setText(L("RANGE AUDIO: ON") if self.audio.enabled else L("RANGE AUDIO: OFF"))
        _flag(self.audioBtn, "on", self.audio.enabled)
        a = self.autopilot
        self.apStatus.setText(a.status_text())
        self.apStatus.setStyleSheet("color:%s;font-size:20px;font-weight:900;" % (
            "#3dff9a" if a.state == ap.HOLDING else ("#ffb62e" if a.state == ap.ARMED else "#9fe3ff")))
        _flag(self.navLockBtn, "on", a.nav_lock)
        ht = "—" if a.target_heading is None else f"{int(round(a.target_heading)) % 360:03d}°"
        nav = nav_target_name(self.dash)
        self.apTargets.setText(f"HDG {ht}" + (f" ({nav})" if a.nav_lock and nav else "") +
                               f"   ALT {int(a.target_alt_m)} m" +
                               (f"   NOW {int(snap['heading']) % 360:03d}°" if snap.get("heading") is not None else ""))
        mgr = getattr(self.dash, "overlays", None)
        if mgr is not None and ov is not None and "target" in ov.KINDS:
            for b in (self.ovlBtn, self.intelOvlBtn):
                _flag(b, "on", mgr.is_enabled("target"))
        self.ocrBtn.setText(L("TARGET OCR: ON") if self.ocr_enabled else L("TARGET OCR: OFF"))
        _flag(self.ocrBtn, "on", self.ocr_enabled)
        self.ocrLbl.setText(self.ocr_status_display())
        bits = []
        if on:
            bits.append("SHLD")
        if a.state != ap.OFF:
            bits.append("AP")
        self.hdrStatus.setText(" · ".join(bits))

    # ------------------------------------------------------------------ UEX logic
    def set_scu(self, s):
        self.scu = int(s)
        self.scuEdit.setText(str(self.scu))
        self.rank_uex()

    def set_sort(self, k):
        self.uex_sort = k
        self.rank_uex()

    def uex_load(self, force=False):
        self.uexStatus.setText(L("UEX: loading…"))

        def work():
            d = self.uex.load(force=force)
            return {"data": d, "source": self.uex.source, "routes": uex.build_routes(d)}

        def done(res):
            if not isinstance(res, dict) or "data" not in res:
                self.uexStatus.setText(L("UEX: unavailable"))
                return
            self.uex_data, self.uex_routes = res["data"], res["routes"]
            self._auto_scu()
            self.rank_uex(res["source"])
        run_bg(self, work, done)

    def _auto_scu(self):
        try:
            ship = self.dash.current_ship_name() or ""
        except Exception:
            ship = ""
        scu = tt.ship_cargo_scu(ship) if ship else None
        if scu:
            self.scu = int(scu)
            self.scuEdit.setText(str(self.scu))

    def rank_uex(self, source=None):
        if self.uex_data is None:
            return
        try:
            scu = float(self.scuEdit.text().strip() or self.scu)
        except ValueError:
            scu = self.scu
        budget = self.budgetEdit.text().strip().replace(",", "") or None
        rows = uex.rank_routes(self.uex_data, scu=scu, budget=budget, system=self.sysBox.currentText(),
                               origin=self.originEdit.text(), sort=self.uex_sort, limit=20,
                               routes=self.uex_routes)
        for k, b in self.sortBtns.items():
            _flag(b, "on", k == self.uex_sort)
        src = source if isinstance(source, str) else self.uex.source
        self.uexStatus.setText(f"UEX: {src} · {len(rows)} " + L("routes") + f" · {int(scu)} SCU")
        head = (f"<tr style='color:#7fe6ff'><th align='left'>#</th><th align='left'>{L('COMMODITY')}</th>"
                f"<th align='left'>{L('FROM')} → {L('TO')}</th><th align='right'>SCU</th>"
                f"<th align='right'>{L('PROFIT')}</th><th align='right'>/SCU</th><th align='right'>ROI</th></tr>")
        body = []
        for i, r in enumerate(rows, 1):
            body.append(f"<tr><td>{i}</td><td>{_esc(r['commodity'])}</td>"
                        f"<td>{_esc(r['from'])} → {_esc(r['to'])}</td><td align='right'>{r['scu']}</td>"
                        f"<td align='right' style='color:#3dff9a'>{int(round(r['profit'])):,}</td>"
                        f"<td align='right'>{int(round(r['profit_scu'])):,}</td>"
                        f"<td align='right'>{r['roi']:.1f}%</td></tr>")
        if not body:
            body.append(f"<tr><td colspan='7' style='color:#5d84a6'>{L('No profitable routes for these filters')}</td></tr>")
        self.uexResults.setText("<table width='100%' cellspacing='3'>" + head + "".join(body) + "</table>")

    def paste_terminal(self):
        try:
            self.termEdit.setText(QApplication.clipboard().text()[:4000])
        except Exception:
            pass
        self.lookup_terminal()

    def lookup_terminal(self):
        if self.uex_data is None:
            self.uex_data = self.uex.load(allow_network=False)
        res = uex.scan_terminal_text(self.termEdit.text(), uex.commodity_names(self.uex_data))
        lines = []
        for c in res["commodities"][:5]:
            p = uex.commodity_prices(self.uex_data, c)
            bits = [c]
            if p["best_buy"] is not None:
                bits.append(f"{L('best buy')} {int(p['best_buy']):,} @ {p['best_buy_at']}")
            if p["best_sell"] is not None:
                bits.append(f"{L('best sell')} {int(p['best_sell']):,} @ {p['best_sell_at']}")
            lines.append(" · ".join(bits))
        if res["scu"]:
            lines.append("SCU: " + ", ".join(f"{int(x)}" for x in res["scu"]))
        if res["auec"]:
            lines.append("aUEC: " + ", ".join(f"{int(x):,}" for x in res["auec"]))
        self.termResult.setText("\n".join(lines) if lines else L("No commodities or amounts found in that text"))

    # ------------------------------------------------------------------ ship intel
    def show_intel(self, name):
        info = tt.ship_intel(name)
        self.intelEdit.setText(name)
        if not info:
            self.intelResult.setText(f"{name}: " + L("no intel for this ship"))
            return
        cargo = f" · {L('Cargo')} {info['cargo_scu']} SCU" if info.get("cargo_scu") else ""
        self.intelResult.setText(
            f"<b style='color:#7fe6ff;font-size:20px'>{_esc(info['name'])}</b> · {_esc(info['class'])}<br>"
            f"{L('Shields')}: {_esc(info['shields'])} · SCM {info['scm']} m/s · NAV {info['nav']} m/s · "
            f"{_esc(info['profile'])}{cargo}<br><span style='color:#ffe3a8'>{_esc(info['note'])}</span>")
        self.intelResult.setTextFormat(Qt.RichText)

    def lookup_intel(self):
        self.show_intel(self.intelEdit.text().strip())

    def intel_as_target(self):
        n = self.intelEdit.text().strip()
        if n:
            self.manual_target = n
            self.tgtEdit.setText(n)
            self.tracker.reset()
            self.show_tab("tactical")
            self.refresh_ui()


def _esc(t) -> str:
    return str(t or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _alive(obj) -> bool:
    try:
        import shiboken6
        return obj is not None and shiboken6.isValid(obj)
    except Exception:
        return obj is not None


def tick(dash):
    panel = getattr(dash, "tacPanel", None)
    if not _alive(panel):
        return
    try:
        panel.tick()
    except RuntimeError:
        pass


def install(dash):
    dash.tacPanel = TacPanel(dash)
    hdr = getattr(dash, "orgBtn", None) or getattr(dash, "ovlBtn", None) or getattr(dash, "cfgBtn", None)
    dash.tacBtn = _btn("TAC", 30)
    dash.tacBtn.setObjectName("tacBtn")
    dash.tacBtn.setFixedSize(64, 30)
    dash.tacBtn.setToolTip("Tactical: shield auto-balancer, target intel, planetary autopilot, UEX profit scanner")
    dash.tacBtn.clicked.connect(dash.tacPanel.toggle)
    placed = False
    if hdr is not None and hdr.parentWidget() is not None:
        lay = hdr.parentWidget().layout()
        idx = lay.indexOf(hdr) if lay is not None else -1
        if idx >= 0:
            lay.insertWidget(idx + 1, dash.tacBtn, 0)
            placed = True
    if not placed:
        dash.tacBtn.setParent(dash)
    dash._tacTimer = QTimer(dash)
    dash._tacTimer.timeout.connect(lambda: tick(dash))
    dash._tacTimer.start(TICK_MS)


def place_all(dash):
    p = getattr(dash, "tacPanel", None)
    if _alive(p) and not p.isHidden():
        p.place()
