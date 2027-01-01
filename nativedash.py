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
                               QGridLayout, QFrame, QScrollArea, QScroller, QSizePolicy, QStackedWidget, QLineEdit)

import shiboken6
import dashmodel as dm
import dash_theme as THM
import fps_panels as FP
import power_presets as pp
import bfs as bfsm
try:
    import dash_tools as dt
    import mining_tools as mt
    import wave1_ui as w1
except Exception as _w1_err:                # Wave 1 extras are optional: never stop the dash from starting
    dt = mt = w1 = None
try:
    import overlays as ov
except Exception as _ov_err:                # overlays are optional: never stop the dash from starting
    ov = None
try:
    import org_relay as orgm
    import org_ui
except Exception as _org_err:               # Wave 2 org features are optional: never stop the dash from starting
    orgm = org_ui = None
try:
    import tactical_ui
except Exception as _tac_err:               # tactical suite is optional: never stop the dash from starting
    tactical_ui = None

# ---- UI language packs (locales/*.json, shared with web/apex.html) ----
try:
    import i18n
except Exception:                                   # pragma: no cover - keep the dash usable without i18n.py
    i18n = None

_I18N_PREFIXES = ("✕  ", "⟳  ")
_I18N_REV: dict = {}
_I18N_REV_LANG = None


def _i18n_rev():
    """{displayed text in the current language: key}; cached per language."""
    global _I18N_REV, _I18N_REV_LANG
    if i18n is None:
        return {}
    if _I18N_REV_LANG != "all":
        rev = dict(i18n.en_index())
        for code in i18n.load_all():                 # every language, so switching back and forth works
            for k, v in i18n.load_pack(code).items():
                if k != "_meta" and isinstance(v, str) and v:
                    rev.setdefault(v, k)
        _I18N_REV, _I18N_REV_LANG = rev, "all"
    return _I18N_REV


def L(text):
    """Translate a UI label given in English (known pack strings only; anything else is returned unchanged)."""
    if i18n is None or not isinstance(text, str) or not text:
        return text
    pre = ""
    core = text
    for px in _I18N_PREFIXES:
        if core.startswith(px):
            pre, core = px, core[len(px):]
            break
    key = _i18n_rev().get(core)
    if not key:
        return text
    return pre + i18n.tr(key, core)


def L_split(label):
    """Ribbon-style label 'RAD ALT  m' -> translated name + unit."""
    if not isinstance(label, str) or "  " not in label:
        return L(label)
    name, unit = label.split("  ", 1)
    return L(name) + "  " + unit


def _i18n_saved_pref() -> str:
    try:
        d = json.loads((Path(__file__).resolve().parent / "dash_extras.json").read_text(encoding="utf-8"))
        return str(d.get("language") or "auto")
    except Exception:
        return "auto"

HERE = Path(__file__).resolve().parent
TITLE = "Apex Dynamics Flight Dash"
PREFS = HERE / "native_dash.json"          # MODE toggle memory (the page uses localStorage)
LOG = Path(os.environ["APEX_NATIVEDASH_LOG"]) if os.environ.get("APEX_NATIVEDASH_LOG") else HERE / "nativedash.log"

WM_MOUSEACTIVATE, MA_NOACTIVATE = 0x0021, 3
WM_POINTERACTIVATE, PA_NOACTIVATE = 0x024B, 3
WM_POINTERUPDATE, WM_POINTERDOWN, WM_POINTERUP, WM_POINTERCAPTURECHANGED = 0x0245, 0x0246, 0x0247, 0x024C
PT_TOUCH = 2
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

    def __init__(self, url: str, autostart: bool = True):
        super().__init__()
        self.url = url
        self.loop = asyncio.new_event_loop()
        self.q: asyncio.Queue | None = None
        self.up = False
        self._started = False
        if autostart:
            self.start()

    def start(self):
        if self._started:
            return
        self._started = True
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
        if THM.on():
            THM.paint_panel(p, self, self.cut, header=getattr(self, "_fx_header", False))
            p.end()
            return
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
        self._group = ""       # Edge redesign: "util" (blue) | "flight" (cyan/white) | "weapon" (amber)
        self.set_st(st)
        self.pressed.connect(self._hit)

    def set_group(self, group: str):
        if self._group != group:
            self._group = group
            self.update()

    def setText(self, text):
        super().setText(L(text))

    def set_st(self, st):
        if not shiboken6.isValid(self):
            return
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
            grp = getattr(self, "_group", "")
            if grp == "util":            # landing / lights / doors: blue
                bg, border, fg = QColor("#0a1a33"), QColor("#3d7fe0"), QColor("#cfe0ff")
            elif grp == "flight":        # flight modes: cyan / white
                bg, border, fg = QColor("#0a2027"), QColor("#7fdde8"), QColor("#e6fbff")
            elif grp == "weapon":        # weapons / missiles / countermeasures: amber
                bg, border, fg = QColor("#1e1408"), QColor("#c08a2a"), QColor("#ffe2ad")

        p.fillPath(path, bg)
        # Subtle top sheen for active states
        if st in ("on", "cyan", "warn", "mining"):
            sheen = QLinearGradient(r.topLeft(), r.bottomLeft())
            sheen.setColorAt(0.0, QColor(border.red(), border.green(), border.blue(), 48))
            sheen.setColorAt(0.45, QColor(border.red(), border.green(), border.blue(), 0))
            p.fillPath(path, sheen)

        p.setPen(QPen(border, 1.6 if (st or getattr(self, "_group", "")) else 1.2))
        p.drawPath(path)
        if THM.on():
            THM.btn_fx(p, path, r, border, st)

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


# ---------------------------------------------------------------------------
# 5.0 batch (native port): bridge extras HTTP, gold change-flash, 5.0 readouts
# ---------------------------------------------------------------------------
def extras_http(base: str, path: str, body=None, timeout: float = 3.0, method: str | None = None) -> dict:
    """GET (body=None) / POST JSON to the bridge's extras endpoints. Never raises."""
    import urllib.request
    import urllib.error
    try:
        data = None if body is None else json.dumps(body).encode("utf-8")
        req = urllib.request.Request(base.rstrip("/") + path, data=data,
                                     method=method or ("GET" if body is None else "POST"),
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as e:      # 4xx with a JSON error body (e.g. NAV POI errors)
        try:
            j = json.loads(e.read().decode("utf-8") or "{}")
            if isinstance(j, dict):
                j.setdefault("ok", False)
                return j
        except Exception:
            pass
        return {"ok": False, "message": f"HTTP {e.code}"}
    except Exception as e:
        return {"ok": False, "message": f"bridge not reachable ({type(e).__name__})"}


class _FlashMixin:
    """Gold flash (~0.6 s) on readout tiles whose displayed value changed (after the first paint)."""
    FLASH_S = 0.6

    def _flash_init(self):
        self._fl_prev: dict = {}
        self._fl_until: dict = {}
        self._fl_ready = False
        self._fl_timer = QTimer(self)
        self._fl_timer.setSingleShot(True)
        self._fl_timer.timeout.connect(self.update)

    def _flash_track(self, values: dict, skip=()):
        now = time.monotonic()
        for k, v in values.items():
            v = str(v)
            prev = self._fl_prev.get(k)
            self._fl_prev[k] = v
            if self._fl_ready and prev is not None and prev != v and k not in skip and v not in ("", "—"):
                self._fl_until[k] = now + self.FLASH_S
        self._fl_ready = True
        if any(t > now for t in self._fl_until.values()):
            self._fl_timer.start(int(self.FLASH_S * 1000) + 40)

    def _flash_on(self, k) -> bool:
        return self._fl_until.get(k, 0.0) > time.monotonic()

    def _flash_draw(self, p, rect, k, cut=6.0):
        if not self._flash_on(k):
            return
        left = max(0.0, self._fl_until[k] - time.monotonic()) / self.FLASH_S
        p.save()
        path = chamfer_path(QRectF(rect).adjusted(1.5, 1.5, -1.5, -1.5), cut)
        p.fillPath(path, QColor(255, 196, 74, int(70 * left)))
        p.setPen(QPen(QColor(255, 210, 122, int(120 + 135 * left)), 2.5))
        p.setBrush(Qt.NoBrush)
        p.drawPath(path)
        p.restore()


def tele5_parts(s: dict) -> list:
    """[(text, colour)] for the native 5.0 summary line."""
    out = []
    if s.get("is_landed") is True:
        out.append(("LANDED", C_GREEN))
    ct = s.get("contract") or {}
    if ct.get("title"):
        t = "MISSION " + str(ct["title"]) + (f" ({ct['progress']})" if ct.get("progress") else "")
        if ct.get("objective"):
            t += " — " + str(ct["objective"])
        out.append((t, C_AMBER))
    loc = s.get("location") or {}
    if loc.get("jurisdiction"):
        out.append(("JURIS " + str(loc["jurisdiction"]), C_TEXT))
    cs = s.get("crimestat")
    if cs is not None:
        out.append((f"CS {cs}", C_RED if isinstance(cs, (int, float)) and cs > 0 else C_MUTED))
    o2 = s.get("o2_frac")
    if isinstance(o2, (int, float)):
        out.append((f"O2 {round(o2 * 100)}%", C_RED if o2 < 0.25 else C_CYAN))
    return out



# Edge redesign: systems row lamps that turn RED (pulsing) when a critical system is powered off.
# Telemetry power flags are the source of truth: e.g. the COOL annunciator reads OFF while the coolers
# are powered, so a plain annunciator OFF only counts for SHLD (where it tracks the shield generators).
CRITICAL_POWER = {"pwr": ("powerplants",), "thr": ("engines",),
                  "shld": ("shield_generators", "shieldGenerators"), "cool": ("coolers",)}


def critical_system_off(M, key: str) -> bool:
    fields = CRITICAL_POWER.get(key)
    if not fields:
        return False
    pw = None
    for f in fields:
        v = M.power(f)
        if v is not None:
            pw = v
            break
    if pw is not None:
        return pw is False
    return key == "shld" and M.en(dm.V + "annunciators.shld").endswith("_OFF")


class AnnLamp(_FlashMixin, QWidget):
    """Fighter-style illuminated chamfered cockpit caution/status lamp."""

    def __init__(self, label: str, parent=None, compact: bool = False):
        super().__init__(parent)
        self.label = label
        self.text = label
        self.compact = compact
        self._state = ""  # "", "nom", "minor", "major", "dim"
        self.setFocusPolicy(Qt.NoFocus)
        self._flash_init()
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setMinimumHeight(34)
        # Edge redesign: a critical system that is powered OFF glows red with a slow pulse (not grey)
        self._pulse = QTimer(self)
        self._pulse.setInterval(80)
        self._pulse.timeout.connect(self.update)

    def set_state(self, st: str):
        if self._state != st:
            self._flash_track({"lamp": st})
            self._state = st
            if st == "off":
                self._pulse.start()
            else:
                self._pulse.stop()
            self.update()

    def pulse_phase(self) -> float:
        """0..1 slow sine (1.6 s period) used by the red OFF pulse."""
        return 0.5 + 0.5 * math.sin(time.monotonic() * 2.0 * math.pi / 1.6)

    def set_text(self, txt: str):
        if self.text != txt:
            self.text = txt
            self.update()

    def paintEvent(self, e):
        self._paint_lamp(e)
        if self._flash_on("lamp"):
            p = QPainter(self)
            p.setRenderHint(QPainter.Antialiasing, True)
            self._flash_draw(p, QRectF(self.rect()), "lamp", 4.0)
            p.end()

    def _paint_lamp(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        r = QRectF(self.rect()).adjusted(1.0, 1.0, -1.0, -1.0)
        path = chamfer_path(r, 6.0)
        st = self._state
        if st == "major":
            bg, bd, fg, led = QColor("#4d0b14"), C_RED, QColor("#ffb8bf"), C_RED
        elif st == "off":
            ph = self.pulse_phase()
            bg = QColor(int(40 + 46 * ph), int(5 + 6 * ph), int(12 + 10 * ph))
            bd = QColor(255, int(59 + 60 * ph), int(78 + 50 * ph))
            fg, led = QColor("#ffd0d5"), C_RED
        elif st == "minor":
            bg, bd, fg, led = QColor("#422b04"), C_AMBER, QColor("#ffe29a"), C_AMBER
        elif st == "nom":
            bg, bd, fg, led = QColor("#08291d"), QColor("#25b874"), QColor("#7dffbe"), C_GREEN
        else:
            bg, bd, fg, led = QColor("#07121e"), QColor("#153047"), QColor("#3c5d78"), QColor("#13283a")

        p.fillPath(path, bg)
        p.setPen(QPen(bd, 2.0 if st == "off" else (1.5 if st in ("major", "minor", "nom") else 1.0)))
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
    def _draw_heading_tape(self, p: QPainter, rect: QRectF, hdg: float | None, k: float = 1.0):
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
        f_card = QFont(UI_FONT, int(round(10 * k)), QFont.Bold)
        f_deg = QFont(MONO_FONT, int(round(8 * k)), QFont.Bold)

        for d_off in range(-65, 70, 5):
            deg_val = (base_deg + d_off) % 360
            delta = ((deg_val - cur + 540.0) % 360.0) - 180.0
            x = cx + delta * px_per_deg
            if x < rect.left() + 6 or x > rect.right() - 6:
                continue
            is_card = deg_val in cardinals
            is_major = (deg_val % 15 == 0)
            tick_h = (11.0 if is_card else (8.0 if is_major else 4.5)) * k
            col = C_CYAN if is_card else (QColor("#7fb4d4") if is_major else QColor("#2a5573"))
            p.setPen(QPen(col, 1.4 if is_card else 1.0))
            p.drawLine(QPointF(x, rect.bottom() - 1.0), QPointF(x, rect.bottom() - 1.0 - tick_h))
            if is_card:
                p.setFont(f_card)
                p.setPen(C_CYAN)
                p.drawText(QRectF(x - 18 * k, rect.top() + 3 * k, 36 * k, 18 * k), Qt.AlignCenter, cardinals[deg_val])
            elif is_major:
                p.setFont(f_deg)
                p.setPen(QColor("#8cb3cc"))
                p.drawText(QRectF(x - 18 * k, rect.top() + 4 * k, 36 * k, 16 * k), Qt.AlignCenter, f"{deg_val:03d}")

        bw, bh = 68.0 * k, 24.0 * k
        box = QRectF(cx - bw / 2.0, rect.top() + 3.0 * k, bw, bh)
        p.fillPath(chamfer_path(box, 5.0), QColor("#040b14"))
        p.setPen(QPen(C_CYAN, 1.8))
        p.drawPath(chamfer_path(box, 5.0))
        p.setFont(QFont(MONO_FONT, int(round(12 * k)), QFont.Bold))
        p.setPen(C_CYAN if hdg is not None else C_MUTED)
        htxt = f"{int(round(cur)) % 360:03d}°" if hdg is not None else "---°"
        p.drawText(box, Qt.AlignCenter, htxt)

        tri = QPolygonF([
            QPointF(cx, rect.bottom() - 1.0),
            QPointF(cx - 5.5 * k, rect.bottom() - 8.0 * k),
            QPointF(cx + 5.5 * k, rect.bottom() - 8.0 * k),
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

        THM.fill_bg(p, self.rect(), self, QColor("#040a12"))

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
                           L("BOOST"), None if bpct is None else bpct / 100.0,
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
                           L("SPEED WALL"), w_pct / 100.0 if w_pct else 0.0,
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
                   Qt.AlignLeft | Qt.AlignVCenter, f"{L('QUANTUM')}  ·  {qst}")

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


class I18nLabel(QLabel):
    """QLabel whose text is translated on every set (only known English UI strings change)."""

    def setText(self, text):
        super().setText(L(text))


def lab(text="", cls="", parent=None):
    l = I18nLabel(L(text), parent)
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
        self.add_section("pair", "PAIRING & DEMO", self._pairing_page())
        self.add_section("addons", "ADD-ONS", self._addons_page())
        self.shipPage = self._ship_page()
        self.add_section("ship", "SHIP TOGGLES", self.shipPage)
        self.add_section("controls", "CONTROLS / KEYBINDS", self._controls_page())
        self.add_section("batch", "5.0 FEATURES", self._batch_page())
        if getattr(self.d, "overlays", None) is not None:
            self.overlayPage = ov.OverlayConfigPage(self.d.overlays, self.d)
            self.add_section("overlays", "OVERLAYS", self.overlayPage)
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
        self.sectionPages = getattr(self, "sectionPages", {})
        self.sectionPages[key] = page   # widget reference: stack indices shift when pages are removed

    def show_section(self, key):
        if getattr(self, "_regrouped", False):
            import config_layout
            self._user_picked = True
            config_layout.show(self, key)
            self._last_section = self._current_new
            return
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
        r4 = QHBoxLayout()
        r4.setSpacing(8)
        r4.addWidget(lab("VOICE FX", "h3f"))
        self.fxBtns = {}
        for name, text in dm.BETTY_FX:
            b = Btn(text)
            b.setObjectName("cfgvoice")
            b.clicked.connect(lambda _=False, n=name: self.d.send({"type": "apex", "cmd": "betty_fx", "toggle": n}))
            r4.addWidget(b, 2)
            self.fxBtns[name] = b
        self.fxClear = Btn("CLEAR")
        self.fxClear.setObjectName("cfgvoice")
        self.fxClear.clicked.connect(lambda: self.d.send({"type": "apex", "cmd": "betty_fx", "fx": [], "test": False}))
        r4.addWidget(self.fxClear, 1)
        self.fxTest = Btn("TEST")
        self.fxTest.setObjectName("cfgvoice")
        self.fxTest.clicked.connect(lambda: self.d.send({"type": "apex", "cmd": "test_voice", "id": "calibrated"}))
        r4.addWidget(self.fxTest, 1)
        r4.addStretch(4)
        v.addLayout(r4, 3)
        r5 = QHBoxLayout()
        r5.setSpacing(8)
        r5.addWidget(lab("TIMBRE", "h3f"))
        self.timbre = QSlider(Qt.Horizontal)
        self.timbre.setObjectName("mp")
        self.timbre.setRange(-12, 4)
        self.timbre.setSingleStep(1)
        self.timbre.setPageStep(1)
        self.timbre.setTickInterval(1)
        self.timbre.setFocusPolicy(Qt.NoFocus)
        self.timbre.setValue(0)
        self.timbre.valueChanged.connect(self._timbre_moved)
        self.timbre.sliderReleased.connect(self._timbre_send)
        r5.addWidget(self.timbre, 8)
        self.timbreV = lab("0 st", "cfgvol")
        r5.addWidget(self.timbreV, 1)
        self.timbreReset = Btn("0")
        self.timbreReset.setObjectName("cfgvoice")
        self.timbreReset.clicked.connect(self._timbre_reset)
        r5.addWidget(self.timbreReset, 1)
        r5.addStretch(4)
        v.addLayout(r5, 3)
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
        # Yellow RADR chime (rising whoop, not a voice callout): separate betty.json key, default on
        self.radrChimeBtn = Btn("RADR CHIME: ON", "on")
        self.radrChimeBtn.setObjectName("cfgradrchime")
        self.radrChimeBtn.clicked.connect(self.toggle_radr_chime)
        rc = QHBoxLayout()
        rc.addWidget(self.radrChimeBtn, 2)
        # Style picker (betty.json "radr_chime_style"): F-18 RWR (default) or WHOOP-RWR, plus TEST yellow / red
        self.radrStyleBtns = {}
        for sid, text in (("f18_rwr", "F-18 RWR"), ("whoop_rwr", "WHOOP-RWR")):
            b = Btn(text, "")
            b.setObjectName("cfgradrstyle")
            b.clicked.connect(lambda _=False, s_=sid: self.d.send({"type": "apex", "cmd": "radr_chime_style", "name": s_, "test": True}))
            rc.addWidget(b, 2)
            self.radrStyleBtns[sid] = b
        self.radrTestYBtn = Btn("TEST YELLOW", "warn")
        self.radrTestRBtn = Btn("TEST RED", "off")
        self.radrTestYBtn.clicked.connect(lambda: self.d.send({"type": "apex", "cmd": "radr_chime_test", "kind": "yellow"}))
        self.radrTestRBtn.clicked.connect(lambda: self.d.send({"type": "apex", "cmd": "radr_chime_test", "kind": "red"}))
        rc.addWidget(self.radrTestYBtn, 2)
        rc.addWidget(self.radrTestRBtn, 2)
        v.addLayout(rc, 2)
        return w

    def _wm(self):
        return getattr(self.d, "wingman", None) or {}

    def wm_config(self, body):
        self.d.extras_call("/api/wingman/config", body, done=lambda res: self.d.apply_wingman((res or {}).get("wingman")))

    def launch_starcomms(self):
        def done(res):
            res = res or {}
            self.d.toast(L("STAR COMMS LAUNCHED") if res.get("ok") else (res.get("error") or L("STAR COMMS NOT AVAILABLE")))
        self.d.extras_call("/api/launch/starcomms", {}, done=done)

    def refresh_wingman(self):
        if not hasattr(self, "wmBtn"):
            return
        wm = self._wm()
        en = bool(wm.get("enabled", True))
        self.wmBtn.setText(L("ON") if en else L("OFF"))
        self.wmBtn.set_base("on" if en else "off")
        am = bool(wm.get("auto_mute_betty", True))
        self.wmMuteBtn.setText(L("AUTO-MUTE BETTY") + ": " + (L("ON") if am else L("OFF")))
        self.wmMuteBtn.set_base("on" if am else "")
        on = bool(wm.get("connected"))
        self.wmPill.setText(L("WINGMAN ONLINE") if on else L("WINGMAN OFFLINE"))
        if hasattr(self, "wmDot"):
            self._set_dot(self.wmDot, on, L("CONNECTED") if on else L("OFFLINE"))
        if hasattr(self, "wmSkillBtn"):
            inst = bool(getattr(self, "_skill_installed", False) or wm.get("skill_installed"))
            self.wmSkillBtn.setText(L("SKILL INSTALLED ✓") if inst else L("INSTALL SKILL"))
            self.wmSkillBtn.set_base("on" if inst else "cyan")
        self.wmPill.setStyleSheet("color:%s;" % ("#98ffca" if on else "#6d8aa5"))
        if on:
            who = str(wm.get("last_wingman") or "")
            line = str(wm.get("last_line") or "")
            txt = "WINGMAN" + (f" · {who}" if who else "") + ("  ●" if wm.get("speaking") else "") + (f"  {line}" if line else "")
            self.wmTick.setText(txt[:160])
        self.wmTick.setVisible(on)


    # ------------------------------------------------------------ ADD-ONS (Wingman AI, Discord QRF, Star Comms, PlanetFab maps)
    def eventFilter(self, obj, ev):
        """CONFIG text fields: a tap / click on one lets the dash window take keyboard focus."""
        try:
            if obj in getattr(self, "_typing_fields", ()):
                t = ev.type()
                if t in (QEvent.MouseButtonPress, QEvent.TouchBegin):
                    self.d.set_typing_mode(True, obj)
                elif t == QEvent.FocusIn:
                    self.d.set_typing_mode(True, obj)
                elif t == QEvent.FocusOut:
                    QTimer.singleShot(0, self.d.end_typing_if_idle)
                elif t == QEvent.KeyPress and ev.key() in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Escape):
                    obj.clearFocus()
                    QTimer.singleShot(0, lambda: self.d.set_typing_mode(False))
        except Exception:
            pass
        return super().eventFilter(obj, ev)

    def _addons_page(self):
        outer = QWidget()
        ov = QVBoxLayout(outer)
        ov.setContentsMargins(0, 0, 0, 0)
        sa = QScrollArea()
        sa.setWidgetResizable(True)
        sa.setFrameShape(QFrame.NoFrame)
        sa.setStyleSheet("QScrollArea{background:transparent;border:0;} QScrollArea > QWidget > QWidget{background:transparent;}")
        try:
            QScroller.grabGesture(sa.viewport(), QScroller.ScrollerGestureType.LeftMouseButtonGesture)
        except Exception:
            pass
        w = QWidget()
        w.setStyleSheet("background:transparent;")
        sa.setWidget(w)
        sa.viewport().setStyleSheet("background:transparent;")
        ov.addWidget(sa)
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 0, 8, 0)
        v.setSpacing(6)
        card_css = "QFrame#addoncard{border:1px solid #1f4a6b;background:#071625;}"
        dot_css = "font-weight:900;font-size:14px;letter-spacing:1px;border:0;background:transparent;"

        def card(title):
            f = QFrame()
            f.setObjectName("addoncard")
            f.setStyleSheet(card_css)
            cv = QVBoxLayout(f)
            cv.setContentsMargins(12, 6, 12, 8)
            cv.setSpacing(4)
            h = QHBoxLayout()
            t = lab(L(title), "h3f")
            h.addWidget(t, 0)
            h.addStretch(1)
            dot = QLabel("")
            dot.setStyleSheet(dot_css)
            h.addWidget(dot, 0)
            cv.addLayout(h)
            v.addWidget(f, 0)
            return cv, dot

        def hint(text):
            x = lab(text, "cfghint")
            x.setWordWrap(True)
            return x

        def btn(text, st=""):
            b = Btn(text, st)
            b.setObjectName("cfgpreset")
            b.setMinimumHeight(38)
            return b

        def edit(placeholder, pw=False):
            e = QLineEdit()
            e.setPlaceholderText(placeholder)
            e.setMinimumHeight(36)
            if pw:
                e.setEchoMode(QLineEdit.Password)
            e.setStyleSheet("QLineEdit{background:#050d18;color:#e8fbff;border:1px solid #1f4a6b;font-size:15px;padding:3px 8px;}")
            return e

        # top: prominent setup guide
        top = QHBoxLayout()
        _t = lab(L("ADD-ONS"), "h3f")
        _t.setMinimumWidth(_t.fontMetrics().horizontalAdvance(L("ADD-ONS")) + 16)
        top.addWidget(_t, 0)
        self.addonsGuideBtn = btn(L("SETUP GUIDE"), "cyan")
        self.addonsGuideBtn.clicked.connect(self.open_guide)
        top.addWidget(self.addonsGuideBtn, 1)
        top.addWidget(hint(L("Optional extras. Anything you don't set up stays hidden on the dash.")), 4)
        v.addLayout(top)

        # 1) Wingman AI plugin
        cv, self.wmDot = card("WINGMAN AI PLUGIN")
        cv.addWidget(hint(L("Talk to a voice copilot that can read Dash and switch views.")))
        wr = QHBoxLayout()
        wr.setSpacing(8)
        self.wmBtn = btn("ON", "on")
        self.wmBtn.clicked.connect(lambda: self.wm_config({"enabled": not self._wm().get("enabled", True)}))
        wr.addWidget(self.wmBtn, 1)
        self.wmMuteBtn = btn("AUTO-MUTE BETTY: ON")
        self.wmMuteBtn.clicked.connect(lambda: self.wm_config({"auto_mute_betty": not self._wm().get("auto_mute_betty", True)}))
        wr.addWidget(self.wmMuteBtn, 2)
        self.wmPill = lab(L("WINGMAN OFFLINE"), "cfghint")
        self.wmPill.hide()
        self.wmSkillBtn = btn(L("INSTALL SKILL"), "cyan")
        self.wmSkillBtn.clicked.connect(self.install_skill)
        wr.addWidget(self.wmSkillBtn, 2)
        cv.addLayout(wr)
        self.wmTick = lab("", "cfghint")
        self.wmTick.setVisible(False)
        cv.addWidget(self.wmTick)
        self.wmSkillStat = hint("")
        cv.addWidget(self.wmSkillStat)

        # 2) Discord QRF / MAYDAY
        cv, self.qrfDot = card("DISCORD QRF / MAYDAY")
        cv.addWidget(hint(L("Connect Discord once through your org relay. A red QRF button then appears on the dash to call for help with your location.")))
        # Org Relay (recommended): 1-click Connect Discord, access follows org membership
        rl = QLabel(L("ORG RELAY (RECOMMENDED)"))
        rl.setStyleSheet("font-weight:900;letter-spacing:1px;color:#9fd8ff;border:0;background:transparent;")
        cv.addWidget(rl)
        rr = QHBoxLayout()
        rr.setSpacing(8)
        if not hasattr(self, "_typing_fields"):
            self._typing_fields = []
        self.qrfRelay = edit(L("Org Relay URL (from your Discord admin)"))
        self.qrfRelay.setFocusPolicy(Qt.StrongFocus)
        self.qrfRelay.setReadOnly(False)
        rr.addWidget(self.qrfRelay, 5)
        self.qrfRelayPaste = btn(L("PASTE"), "cyan")
        self.qrfRelayPaste.setToolTip(L("Paste the Org Relay URL from the clipboard"))
        self.qrfRelayPaste.clicked.connect(self.paste_qrf_relay)
        rr.addWidget(self.qrfRelayPaste, 1)
        self.qrfRelaySave = btn(L("SAVE"), "on")
        self.qrfRelaySave.clicked.connect(self.save_qrf_relay)
        rr.addWidget(self.qrfRelaySave, 1)
        self.qrfRelayDefault = btn(L("USE APEX DEFAULT"))
        self.qrfRelayDefault.clicked.connect(self.reset_qrf_relay)
        rr.addWidget(self.qrfRelayDefault, 2)
        self.qrfConnect = btn(L("CONNECT DISCORD"), "cyan")
        self.qrfConnect.clicked.connect(self.connect_qrf)
        rr.addWidget(self.qrfConnect, 2)
        self.qrfDisconnect = btn(L("DISCONNECT"))
        self.qrfDisconnect.clicked.connect(self.disconnect_qrf)
        rr.addWidget(self.qrfDisconnect, 1)
        cv.addLayout(rr)
        self.qrfRelayStat = hint("")
        self.qrfRelayStat.setWordWrap(True)
        self.qrfRelayStat.setTextInteractionFlags(Qt.TextSelectableByMouse)
        cv.addWidget(self.qrfRelayStat)
        dl = QLabel(L("DIRECT WEBHOOK (TESTING / SOLO)"))
        dl.setStyleSheet("font-weight:900;letter-spacing:1px;color:#6d8aa5;border:0;background:transparent;")
        cv.addWidget(dl)
        qr = QHBoxLayout()
        qr.setSpacing(8)
        self.qrfUrl = edit(L("Discord webhook URL"), pw=True)
        qr.addWidget(self.qrfUrl, 5)
        self.qrfRole = edit(L("@QRF Role ID (optional)"))
        qr.addWidget(self.qrfRole, 2)
        self.qrfCall = edit(L("Callsign (optional)"))
        qr.addWidget(self.qrfCall, 2)
        # Text fields that need the keyboard: the dash window is normally never activated (so Star Citizen
        # keeps focus), which also stops these fields from receiving keystrokes. Tapping one lets the
        # window take focus until the field is done (see NativeDash.set_typing_mode).
        for _e in (self.qrfRelay, self.qrfUrl, self.qrfRole, self.qrfCall):
            _e.setFocusPolicy(Qt.StrongFocus)
            _e.setAttribute(Qt.WA_InputMethodEnabled, True)
            _e.installEventFilter(self)
            self._typing_fields.append(_e)
        cv.addLayout(qr)
        qb = QHBoxLayout()
        qb.setSpacing(8)
        self.qrfSave = btn(L("SAVE"), "on")
        self.qrfSave.clicked.connect(self.save_qrf)
        qb.addWidget(self.qrfSave, 1)
        qb.addStretch(3)
        self.qrfClear = btn(L("REMOVE"))
        self.qrfClear.clicked.connect(self.clear_qrf)
        qb.addWidget(self.qrfClear, 1)
        self.qrfStat = hint("")
        qb.addWidget(self.qrfStat, 4)
        cv.addLayout(qb)
        tb = QHBoxLayout()
        self.qrfTest = btn(L("SEND TEST ALERT"), "cyan")
        self.qrfTest.clicked.connect(self.test_qrf)
        tb.addWidget(self.qrfTest, 2)
        tb.addStretch(5)
        cv.addLayout(tb)
        ap = QHBoxLayout()
        ap.setSpacing(8)
        self.qrfAutoping = btn(L("AUTO-PING LOCATION ON MAYDAY") + ": " + L("ON"), "on")
        self.qrfAutoping.setToolTip(L("After a MAYDAY is posted, paste /showlocation into game chat (only while Star Citizen is focused) and add the position + PIN ON MY DASH link to the same alert."))
        self.qrfAutoping.clicked.connect(self.toggle_qrf_autoping)
        ap.addWidget(self.qrfAutoping, 3)
        ap.addStretch(4)
        cv.addLayout(ap)

        # 3) Star Comms
        cv, self.scDot = card("STAR COMMS")
        cv.addWidget(hint(L("Org voice chat app. Start it from here, or have it open together with Dash.")))
        sr = QHBoxLayout()
        sr.setSpacing(8)
        self.scBtn = btn(L("LAUNCH STAR COMMS"), "cyan")
        self.scBtn.clicked.connect(self.launch_starcomms)
        sr.addWidget(self.scBtn, 2)
        self.scAutoBtn = btn(L("AUTO-LAUNCH WITH DASH") + ": " + L("OFF"))
        self.scAutoBtn.clicked.connect(self.toggle_sc_auto)
        sr.addWidget(self.scAutoBtn, 2)
        sr.addStretch(2)
        cv.addLayout(sr)

        # 4) PlanetFab terrain maps
        cv, self.mapsDot = card("PLANETFAB TERRAIN MAPS")
        mr = QHBoxLayout()
        mr.setSpacing(8)
        self.mapsCount = hint(L("Put PlanetFab map PNGs in the maps folder to see terrain on NAV."))
        mr.addWidget(self.mapsCount, 4)
        self.mapsBtn = btn(L("OPEN MAPS FOLDER"), "cyan")
        self.mapsBtn.clicked.connect(self.open_maps)
        mr.addWidget(self.mapsBtn, 2)
        cv.addLayout(mr)
        v.addStretch(1)

        self._skill_installed = False
        self._sc_auto = False
        self.refresh_wingman()
        self.refresh_qrf()
        self.refresh_addons()
        return outer

    def refresh_addons(self):
        if not hasattr(self, "wmSkillBtn"):
            return

        def done_wm(res):
            if isinstance(res, dict) and "skill_installed" in res:
                self._skill_installed = bool(res.get("skill_installed"))
                self.d.wingman = {**(getattr(self.d, "wingman", None) or {}), **res}
            self.refresh_wingman()

        def done_launch(res):
            res = res or {}
            self._sc_auto = bool(res.get("auto_launch_starcomms", res.get("auto_launch", False)))
            self.scAutoBtn.setText(L("AUTO-LAUNCH WITH DASH") + ": " + (L("ON") if self._sc_auto else L("OFF")))
            self.scAutoBtn.set_base("on" if self._sc_auto else "")
            n = res.get("map_count")
            if isinstance(n, int):
                self.mapsCount.setText(f"{n} " + L("maps") + " · " + L("Put PlanetFab map PNGs in the maps folder to see terrain on NAV."))
                self._set_dot(self.mapsDot, n > 0, L("READY") if n > 0 else L("NOT SET UP"))
            sc_ok = bool(res.get("exe_found")) or self._sc_auto
            self._set_dot(self.scDot, sc_ok or bool(res.get("ok")), L("READY") if res.get("ok") else L("NOT SET UP"))

        def done_qrf(res):
            if isinstance(res, dict) and "configured" in res:
                self.d.qrf = {**(getattr(self.d, "qrf", None) or {}), **res}
                if res.get("role_id") is not None and not self.qrfRole.hasFocus():
                    self.qrfRole.setText(str(res.get("role_id") or ""))
                if res.get("callsign") is not None and not self.qrfCall.hasFocus():
                    self.qrfCall.setText(str(res.get("callsign") or ""))
                if res.get("webhook_masked") and not self.qrfUrl.text():
                    self.qrfUrl.setPlaceholderText(L("Saved webhook") + " " + str(res["webhook_masked"]) + " — " + L("paste a new one to replace it"))
                if res.get("relay_url") and not self.qrfRelay.text() and not self.qrfRelay.hasFocus():
                    self.qrfRelay.setText(str(res["relay_url"]))
                if hasattr(self, "qrfRelayDefault"):
                    self.qrfRelayDefault.setVisible(not res.get("relay_is_default", True))
            self.refresh_qrf()
            self.d.apply_qrf(getattr(self.d, "qrf", None))

        self.d.extras_call("/api/wingman/status", done=done_wm)
        self.d.extras_call("/api/launch/status", done=done_launch)
        self.d.extras_call("/api/qrf/status", done=done_qrf)

    @staticmethod
    def _set_dot(dot, ok, text):
        dot.setText(("● " if ok else "○ ") + text)
        dot.setStyleSheet("font-weight:900;font-size:14px;letter-spacing:1px;border:0;background:transparent;color:%s;"
                          % ("#3dff9a" if ok else "#6d8aa5"))

    def install_skill(self):
        self.wmSkillStat.setText(L("Installing…"))

        def done(res):
            res = res or {}
            self.wmSkillStat.setText(str(res.get("message") or res.get("error") or ""))
            if res.get("ok"):
                self._skill_installed = True
            self.refresh_wingman()
        self.d.extras_call("/api/wingman/install-skill", {}, done=done)

    def save_qrf(self):
        body = {"role_id": self.qrfRole.text().strip(), "callsign": self.qrfCall.text().strip(), "enabled": True}
        url = self.qrfUrl.text().strip()
        if url:
            body["webhook_url"] = url

        def done(res):
            res = res or {}
            if res.get("ok"):
                self.qrfUrl.clear()
                self.qrfStat.setText(L("Saved."))
            else:
                self.qrfStat.setText(str(res.get("error") or res.get("message") or L("Save failed")))
            q = res.get("qrf")
            if isinstance(q, dict):
                self.d.qrf = {**(getattr(self.d, "qrf", None) or {}), **q}
                if q.get("webhook_masked"):
                    self.qrfUrl.setPlaceholderText(L("Saved webhook") + " " + str(q["webhook_masked"]) + " — " + L("paste a new one to replace it"))
            self.refresh_qrf()
            self.d.apply_qrf(getattr(self.d, "qrf", None))
        self.d.extras_call("/api/qrf/config", body, done=done)

    def _qrf_merge(self, res):
        q = (res or {}).get("qrf")
        if isinstance(q, dict):
            self.d.qrf = {**(getattr(self.d, "qrf", None) or {}), **q}
        self.refresh_qrf()
        self.d.apply_qrf(getattr(self.d, "qrf", None))

    def paste_qrf_relay(self):
        """PASTE: put the clipboard text into the Org Relay URL field (works without keyboard focus)."""
        txt = ""
        try:
            txt = (QGuiApplication.clipboard().text() or "").strip()
        except Exception:
            txt = ""
        txt = txt.splitlines()[0].strip() if txt else ""
        if not txt:
            self.qrfRelayStat.setText(L("Clipboard is empty."))
            return
        self.qrfRelay.setText(txt)
        self.qrfRelayStat.setText(L("Pasted. Tap SAVE."))

    def toggle_qrf_autoping(self):
        cur = bool((getattr(self.d, "qrf", None) or {}).get("mayday_autoping", True))

        def done(res):
            self._qrf_merge(res or {})
        self.d.extras_call("/api/qrf/config", {"mayday_autoping": not cur}, done=done)

    def save_qrf_relay(self):
        def done(res):
            res = res or {}
            self.qrfRelayStat.setText(L("Saved.") if res.get("ok") else str(res.get("error") or L("Save failed")))
            self._qrf_merge(res)
        self.d.extras_call("/api/qrf/config", {"relay_url": self.qrfRelay.text().strip()}, done=done)

    def reset_qrf_relay(self):
        def done(res):
            res = res or {}
            self._qrf_merge(res)
            q = (res.get("qrf") or {}) if isinstance(res, dict) else {}
            if q.get("relay_url"):
                self.qrfRelay.setText(str(q["relay_url"]))
            self.qrfRelayStat.setText(L("Using the Apex Org Relay. Tap CONNECT DISCORD.") if res.get("ok")
                                      else str(res.get("error") or L("Save failed")))
        self.d.extras_call("/api/qrf/config", {"relay_url": ""}, done=done)

    def connect_qrf(self):
        typed = self.qrfRelay.text().strip()
        saved = str((getattr(self.d, "qrf", None) or {}).get("relay_url") or "")

        def start(_res=None):
            def done(res):
                res = res or {}
                if res.get("ok"):
                    self.qrfRelayStat.setText(L("Finish signing in with Discord in your browser, then come back here."))
                else:
                    self.qrfRelayStat.setText(str(res.get("error") or L("Could not start the Discord login.")))
                self._qrf_merge(res)
            self.d.extras_call("/api/qrf/login", {"open_browser": True}, done=done)

        if typed and typed.rstrip("/") != saved:
            def saved_then(res):
                res = res or {}
                if res.get("ok"):
                    start()
                else:
                    self.qrfRelayStat.setText(str(res.get("error") or L("Save failed")))
            self.d.extras_call("/api/qrf/config", {"relay_url": typed}, done=saved_then)
        else:
            start()

    def disconnect_qrf(self):
        def done(res):
            self.qrfRelayStat.setText(L("Disconnected from Discord."))
            self._qrf_merge(res)
        self.d.extras_call("/api/qrf/config", {"disconnect_relay": True}, done=done)

    def clear_qrf(self):
        def done(res):
            res = res or {}
            self.qrfUrl.clear()
            self.qrfUrl.setPlaceholderText(L("Discord webhook URL"))
            self.qrfStat.setText(L("Removed. The QRF button is hidden again."))
            q = res.get("qrf")
            if isinstance(q, dict):
                self.d.qrf = {**(getattr(self.d, "qrf", None) or {}), **q}
            self.refresh_qrf()
            self.d.apply_qrf(getattr(self.d, "qrf", None))
        self.d.extras_call("/api/qrf/config", {"webhook_url": ""}, done=done)

    def test_qrf(self):
        self.qrfStat.setText(L("Sending test…"))

        def done(res):
            res = res or {}
            self.qrfStat.setText(L("Test alert sent to Discord ✓") if res.get("ok")
                                 else str(res.get("error") or res.get("message") or L("Test alert failed")))
        self.d.extras_call("/api/qrf/send", {"test": True}, done=done)

    def toggle_sc_auto(self):
        def done(res):
            res = res or {}
            self._sc_auto = bool(res.get("auto_launch_starcomms", res.get("auto_launch", False)))
            self.scAutoBtn.setText(L("AUTO-LAUNCH WITH DASH") + ": " + (L("ON") if self._sc_auto else L("OFF")))
            self.scAutoBtn.set_base("on" if self._sc_auto else "")
            if not res.get("ok", True) and res.get("error"):
                self.d.toast(str(res["error"]))
        self.d.extras_call("/api/launch/config", {"auto_launch_starcomms": not self._sc_auto}, done=done)

    def open_maps(self):
        def done(res):
            res = res or {}
            n = res.get("map_count")
            if isinstance(n, int):
                self.mapsCount.setText(f"{n} " + L("maps") + " · " + L("Put PlanetFab map PNGs in the maps folder to see terrain on NAV."))
            if res.get("message"):
                self.d.toast(str(res["message"]))
            elif not res.get("ok"):
                self.d.toast(str(res.get("error") or res.get("message") or ""))
        self.d.extras_call("/api/open-folder/maps", {}, done=done)

    def refresh_qrf(self):
        if not hasattr(self, "qrfDot"):
            return
        q = getattr(self.d, "qrf", None) or {}
        ok = bool(q.get("configured")) and bool(q.get("enabled", True))
        self._set_dot(self.qrfDot, ok, L("READY") if ok else L("NOT SET UP"))
        self.qrfTest.setEnabled(bool(q.get("configured")))
        if hasattr(self, "qrfAutoping"):
            ap_on = bool(q.get("mayday_autoping", True))
            self.qrfAutoping.setText(L("AUTO-PING LOCATION ON MAYDAY") + ": " + (L("ON") if ap_on else L("OFF")))
            self.qrfAutoping.set_base("on" if ap_on else "")
        self.qrfClear.setVisible(bool(q.get("webhook_masked")))
        conn = bool(q.get("relay_connected"))
        self.qrfDisconnect.setVisible(conn)
        self.qrfConnect.setText(L("CONNECT DISCORD"))
        if conn:
            self.qrfRelayStat.setStyleSheet("color:#3dff9a;font-weight:900;border:0;background:transparent;")
            if not self.qrfRelayStat.text().startswith(L("Finish")):
                self.qrfRelayStat.setText(L("CONNECTED AS") + " " + str(q.get("discord_user") or "Discord") + " ✓")
        else:
            self.qrfRelayStat.setStyleSheet("")
            if self.qrfRelayStat.text().startswith(L("CONNECTED AS")):
                self.qrfRelayStat.setText("")

    def _pairing_page(self):
        """PAIRING & OVERLAY (LAN QR + OBS URL), AUTOMATION & DEMO (auto-view, demo mode), SETUP GUIDE."""
        w = QWidget()
        h = QHBoxLayout(w)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(18)
        # left: pairing QR
        left = QVBoxLayout()
        left.setSpacing(6)
        left.addWidget(lab(L("PAIRING & OVERLAY"), "h3f"))
        self.qr = QrWidget(300)
        qrrow = QHBoxLayout()
        qrrow.addStretch(1)
        qrrow.addWidget(self.qr)
        qrrow.addStretch(1)
        left.addLayout(qrrow)
        hint = lab(L("Scan with a tablet or phone to open Dash"), "cfghint")
        hint.setAlignment(Qt.AlignCenter)
        left.addWidget(hint)
        self.lanPortNote = lab("", "cfghint")
        self.lanPortNote.setWordWrap(True)
        self.lanPortNote.setAlignment(Qt.AlignCenter)
        self.lanPortNote.setStyleSheet("color:#ffb62e;")
        self.lanPortNote.hide()
        left.addWidget(self.lanPortNote)
        self.lanUrl = QLabel("—")
        self.lanUrl.setAlignment(Qt.AlignCenter)
        self.lanUrl.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.lanUrl.setStyleSheet("color:#e8fbff;font-weight:800;font-size:20px;font-family:Consolas,'DejaVu Sans Mono',monospace;")
        left.addWidget(self.lanUrl)
        left.addStretch(1)
        h.addLayout(left, 4)
        # right: OBS + automation
        right = QVBoxLayout()
        right.setSpacing(6)
        right.addWidget(lab(L("OBS Browser Source (transparent overlay)"), "h3f"))
        orow = QHBoxLayout()
        self.obsUrl = QLineEdit("—")
        self.obsUrl.setReadOnly(True)
        self.obsUrl.setFocusPolicy(Qt.ClickFocus)
        self.obsUrl.setStyleSheet("QLineEdit{background:#050d18;color:#e8fbff;border:1px solid #1f4a6b;font-size:16px;padding:4px 8px;font-family:Consolas,'DejaVu Sans Mono',monospace;}")
        self.obsUrl.setMinimumHeight(40)
        orow.addWidget(self.obsUrl, 1)
        self.obsCopy = Btn(L("COPY"), "cyan")
        self.obsCopy.setObjectName("cfgpreset")
        self.obsCopy.setFixedWidth(120)
        self.obsCopy.clicked.connect(self.copy_obs_url)
        orow.addWidget(self.obsCopy)
        right.addLayout(orow)
        oh = lab("Add a Browser Source in OBS and paste this URL. Add &view=flight or &panel=shields to show just one view.", "cfghint")
        oh.setWordWrap(True)
        right.addWidget(oh)
        right.addSpacing(6)
        right.addWidget(lab(L("AUTOMATION & DEMO"), "h3f"))
        arow = QHBoxLayout()
        self.avBtn = Btn("AUTO-VIEW: OFF")
        self.avBtn.setObjectName("cfgpreset")
        self.avBtn.setMinimumHeight(44)
        self.avBtn.clicked.connect(self.toggle_auto_view)
        arow.addWidget(self.avBtn, 2)
        ah = lab("Switch views automatically by flight state: on foot, combat, quantum, landing gear (pauses 15 s after a manual tap)", "cfghint")
        ah.setWordWrap(True)
        arow.addWidget(ah, 5)
        right.addLayout(arow)
        amrow = QHBoxLayout()
        self.amtBtn = Btn("AUTO MINING TAB: ON")
        self.amtBtn.setObjectName("cfgpreset")
        self.amtBtn.setMinimumHeight(44)
        self.amtBtn.clicked.connect(self.toggle_auto_mining_tab)
        amrow.addWidget(self.amtBtn, 2)
        amh = lab("Show the MINING tab while the ship is in mining mode or scan mode, then return to the previous tab", "cfghint")
        amh.setWordWrap(True)
        amrow.addWidget(amh, 5)
        right.addLayout(amrow)
        drow = QHBoxLayout()
        self.demoBtn = Btn("DEMO MODE: OFF")
        self.demoBtn.setObjectName("cfgpreset")
        self.demoBtn.setMinimumHeight(44)
        self.demoBtn.clicked.connect(self.toggle_demo)
        drow.addWidget(self.demoBtn, 2)
        dh = lab("Simulate live telemetry without Star Citizen running (real game telemetry always takes over)", "cfghint")
        dh.setWordWrap(True)
        drow.addWidget(dh, 5)
        right.addLayout(drow)
        self.autoActBtns = {}
        for key, label, hint in (
            ("decoy_missile", "AUTO-DECOY (IR / CS MISSILE)",
             "Launch decoys when an incoming IR or CS missile is detected (never on shields down)"),
            ("noise_missile", "AUTO-NOISE (EM MISSILE)",
             "Launch noise when an incoming EM missile is detected (never on shields down)"),
            ("lock_doors", "AUTO-LOCK DOORS (SEAT ENTRY)",
             "Lock all ship doors shortly after you sit in the pilot seat"),
            ("interdict_scm", "AUTO-SCM (INTERDICTION)",
             "Drop to SCM mode immediately if interdicted in Quantum"),
        ):
            arow2 = QHBoxLayout()
            b = Btn(L(label) + ": " + L("OFF"))
            b.setObjectName("cfgpreset")
            b.setMinimumHeight(40)
            b.clicked.connect(lambda _=False, k=key: self.toggle_auto_action(k))
            arow2.addWidget(b, 2)
            hh = lab(L(hint), "cfghint")
            hh.setWordWrap(True)
            arow2.addWidget(hh, 5)
            right.addLayout(arow2)
            self.autoActBtns[key] = (b, label)
        right.addSpacing(6)
        grow = QHBoxLayout()
        self.guideBtn = Btn(L("SETUP GUIDE"), "cyan")
        self.guideBtn.setObjectName("cfgpreset")
        self.guideBtn.setMinimumHeight(44)
        self.guideBtn.clicked.connect(self.open_guide)
        grow.addWidget(self.guideBtn, 2)
        grow.addWidget(lab("Step-by-step setup for optional add-ons", "cfghint"), 5)
        right.addLayout(grow)
        right.addStretch(1)
        h.addLayout(right, 6)
        self.refresh_ux()
        return w

    def copy_obs_url(self):
        txt = self.obsUrl.text()
        if txt and txt != "—":
            QGuiApplication.clipboard().setText(txt)
            self.obsCopy.setText(L("COPIED"))
            self.obsCopy.set_base("on")
            QTimer.singleShot(1500, lambda: (self.obsCopy.setText(L("COPY")), self.obsCopy.set_base("cyan")))

    def toggle_auto_mining_tab(self):
        d = self.d
        d.prefs["auto_mining_tab"] = not d.auto_mining_tab_on()
        save_prefs(d.prefs)
        self.refresh_ux()
        d.dirty = True

    def toggle_auto_view(self):
        d = self.d
        d.prefs["auto_view"] = not bool(d.prefs.get("auto_view"))
        save_prefs(d.prefs)
        d.auto_view.manual_at = None
        self.refresh_ux()
        d.dirty = True

    def toggle_demo(self):
        on = not bool((getattr(self.d, "demo", None) or {}).get("enabled"))
        self.d.extras_call("/api/demo", {"enabled": on}, done=lambda res: self.d.apply_demo((res or {}).get("demo")))

    def toggle_auto_action(self, key):
        cur = bool(((getattr(self.d, "extras", None) or {}).get("auto_actions") or {}).get(key))
        self.d.extras_call("/api/extras/settings", {"auto_actions": {key: not cur}})

    def open_guide(self):
        self.d.guide.open()

    def _show_sc_folder(self, res, msg=None):
        if not isinstance(res, dict) or not hasattr(self, "scFolderStat"):
            return
        if "text" in res:
            self.scFolderNow.setText(str(res.get("text") or "-"))
        self.scFolderStat.setText(msg if msg is not None else str(res.get("message") or ""))

    def load_sc_folder(self):
        self.d.extras_call("/api/sc-folder", done=lambda res: self._show_sc_folder(res, ""))

    def sc_folder_action(self, body):
        def done(res):
            self._show_sc_folder(res)
            if isinstance(res, dict) and res.get("ok"):
                self.scFolder.clear()
        self.scFolderStat.setText("Working...")
        self.d.extras_call("/api/sc-folder", body, done=done)

    def save_sc_folder(self):
        self.sc_folder_action({"action": "save", "path": self.scFolder.text().strip()})

    def load_lan_info(self):
        def done(res):
            if not isinstance(res, dict) or not res.get("url"):
                return
            self.qr.set_matrix(res.get("matrix"))
            self.lanUrl.setText(str(res.get("url")))
            if hasattr(self, "lanPortNote"):
                note = str(res.get("port_note") or "")
                self.lanPortNote.setText(note)
                self.lanPortNote.setVisible(bool(note))
            self.obsUrl.setText(str(res.get("obs_url") or ""))
        self.d.extras_call("/api/lan-info", done=done)

    def refresh_ux(self):
        if not hasattr(self, "avBtn"):
            return
        on = bool(self.d.prefs.get("auto_view"))
        self.avBtn.setText(L("AUTO-VIEW") + ": " + (L("ON") if on else L("OFF")))
        self.avBtn.set_base("on" if on else "")
        if hasattr(self, "amtBtn"):
            am_on = self.d.auto_mining_tab_on()
            self.amtBtn.setText(L("AUTO MINING TAB") + ": " + (L("ON") if am_on else L("OFF")))
            self.amtBtn.set_base("on" if am_on else "")
        dm_ = getattr(self.d, "demo", None) or {}
        den = bool(dm_.get("enabled"))
        self.demoBtn.setText(L("DEMO MODE") + ": " + (L("ON") if den else L("OFF")))
        self.demoBtn.set_base("warn" if den else "")
        aa = (getattr(self.d, "extras", None) or {}).get("auto_actions") or {}
        for key, (b, label) in (getattr(self, "autoActBtns", None) or {}).items():
            aon = bool(aa.get(key))
            b.setText(L(label) + ": " + (L("ON") if aon else L("OFF")))
            b.set_base("on" if aon else "")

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
        self.syncStatus = lab("Not synced yet — tap SYNC SC CONTROLS in CONFIG > SETUP to pull your current Star Citizen binds.", "cfghint")
        self.syncStatus.setWordWrap(True)
        self.syncStatus.setStyleSheet("font-size:22px;color:#bfe9ff;")
        v.addWidget(self.syncStatus, 0)
        v.addWidget(lab("Reads your Star Citizen key bindings (AUTO = most recently saved channel) and updates the "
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


    # ------------------------------------------------------------ 5.0 FEATURES page
    def _batch_page(self):
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(6)
        d = self.d

        def row():
            h = QHBoxLayout()
            h.setSpacing(8)
            v.addLayout(h, 1)
            return h

        def step(h, text, fn):
            b = Btn(text)
            b.setObjectName("cfgpreset")
            b.setMaximumWidth(90)
            b.clicked.connect(fn)
            h.addWidget(b, 1)
            return b

        # language
        h = row()
        h.addWidget(lab("LANGUAGE", "h3f"), 0)
        self.langBtns = {}
        avail = [m["code"] for m in (i18n.available_locales() if i18n else [{"code": "en"}])]
        order = ["en", "de", "fr", "es", "el"]
        codes = ["auto"] + [c for c in order if c in avail] + [c for c in avail if c not in order]
        for code in codes:
            b = Btn("AUTO" if code == "auto" else code.upper())
            b.setMinimumHeight(52)
            b.clicked.connect(lambda _=False, c=code: self.set_language(c))
            self.langBtns[code] = b
            h.addWidget(b, 1)
        self.langStat = lab("", "cfghint")
        h.addWidget(self.langStat, 2)
        self.refresh_language_buttons()

        # AFK
        h = row()
        h.addWidget(lab("AFK MACRO", "h3f"), 0)
        self.bxAfk = Btn("AFK OFF")
        self.bxAfk.clicked.connect(lambda: d.toggle_afk())
        h.addWidget(self.bxAfk, 2)
        h.addWidget(lab("INTERVAL", "h3f"), 0)
        step(h, "−", lambda: self._bx_interval(-15))
        self.bxAfkInt = lab("180 s", "cfgvol")
        self.bxAfkInt.setAlignment(Qt.AlignCenter)
        h.addWidget(self.bxAfkInt, 1)
        step(h, "+", lambda: self._bx_interval(15))
        self.bxAfkStat = lab("", "cfghint")
        h.addWidget(self.bxAfkStat, 3)

        # auto-decoy
        h = row()
        h.addWidget(lab("AUTO-DECOY BURST ON SEAT ENTRY", "h3f"), 0)
        self.bxDecoy = Btn("OFF")
        self.bxDecoy.clicked.connect(lambda: d.extras_call("/api/extras/settings", {"decoy": {"enabled": not self._bx_decoy().get("enabled")}}))
        h.addWidget(self.bxDecoy, 2)
        h.addWidget(lab("DEFAULT BURST", "h3f"), 0)
        step(h, "−", lambda: self._bx_burst(-1))
        self.bxBurst = lab("3", "cfgvol")
        self.bxBurst.setAlignment(Qt.AlignCenter)
        h.addWidget(self.bxBurst, 1)
        step(h, "+", lambda: self._bx_burst(1))
        self.bxBind = lab("", "cfghint")
        h.addWidget(self.bxBind, 2)

        h = row()
        h.addWidget(lab("PER-SHIP OVERRIDES", "h3f"), 0)
        self.bxShips = lab("none (set them in the web CONFIG or dash_extras.json)", "cfghint")
        self.bxShips.setWordWrap(True)
        h.addWidget(self.bxShips, 6)
        self.bxDecoyStat = lab("", "cfghint")
        h.addWidget(self.bxDecoyStat, 3)

        # voice
        h = row()
        h.addWidget(lab("OFFLINE VOICE", "h3f"), 0)
        self.bxVoice = Btn("OFF")
        self.bxVoice.clicked.connect(lambda: d.extras_call("/api/extras/settings", {"voice": {"enabled": not self._bx_voice().get("enabled")}}))
        h.addWidget(self.bxVoice, 2)
        self.bxVoiceMode = Btn("MODE: PUSH-TO-TALK")
        self.bxVoiceMode.clicked.connect(lambda: d.extras_call("/api/extras/settings", {"voice": {
            "mode": "ptt" if self._bx_voice().get("mode") == "wake" else "wake"}}))
        h.addWidget(self.bxVoiceMode, 2)
        self.bxPtt = Btn("TALK NOW", "cyan")
        self.bxPtt.clicked.connect(lambda: d.extras_call("/api/voice/ptt", {}))
        h.addWidget(self.bxPtt, 2)
        self.bxVoiceStat = lab("", "cfghint")
        self.bxVoiceStat.setWordWrap(True)
        h.addWidget(self.bxVoiceStat, 4)

        # telemetry
        h = row()
        h.addWidget(lab("SC 5.0 TELEMETRY", "h3f"), 0)
        b = Btn("ENABLE SC 5.0 TELEMETRY (user.cfg)", "cyan")
        b.clicked.connect(lambda: self._bx_tele(True))
        h.addWidget(b, 3)
        b = Btn("DISABLE")
        b.clicked.connect(lambda: self._bx_tele(False))
        h.addWidget(b, 1)
        self.bxActions = Btn("TELEMETRY ACTIONS: ON")
        self.bxActions.clicked.connect(lambda: d.extras_call("/api/extras/settings", {"actions": {
            "enabled": (d.extras.get("actions") or {}).get("enabled") is False}}))
        h.addWidget(self.bxActions, 2)
        h = row()
        self.bxTeleStat = lab("", "cfghint")
        self.bxTeleStat.setWordWrap(True)
        h.addWidget(self.bxTeleStat, 1)
        h = row()
        h.addWidget(lab("STAR CITIZEN FOLDER", "cfghint"), 0)
        self.scFolderNow = lab("-", "cfghint")
        self.scFolderNow.setWordWrap(True)
        h.addWidget(self.scFolderNow, 5)
        h = row()
        self.scFolder = QLineEdit()
        self.scFolder.setPlaceholderText("Or type the folder, e.g. D:\\Games\\Roberts Space Industries\\StarCitizen")
        h.addWidget(self.scFolder, 4)
        b = Btn("SAVE")
        b.clicked.connect(self.save_sc_folder)
        h.addWidget(b, 1)
        b = Btn("BROWSE", "cyan")
        b.clicked.connect(lambda: self.sc_folder_action({"action": "browse"}))
        h.addWidget(b, 1)
        b = Btn("RESET TO AUTO")
        b.clicked.connect(lambda: self.sc_folder_action({"action": "reset"}))
        h.addWidget(b, 2)
        h = row()
        b = Btn("QUIT DASH", "off")
        b.setToolTip("Stops the whole Dash: bridge, windows, OCR and overlays")
        b.clicked.connect(self.d.on_quit_click)
        h.addWidget(b, 1)
        h.addWidget(lab("Stops the whole Dash (bridge, windows, OCR, overlays).", "cfghint"), 4)
        if not hasattr(self, "_typing_fields"):
            self._typing_fields = []
        self.scFolder.setFocusPolicy(Qt.StrongFocus)
        self.scFolder.installEventFilter(self)
        self._typing_fields.append(self.scFolder)
        h = row()
        self.scFolderStat = lab("", "cfghint")
        self.scFolderStat.setWordWrap(True)
        h.addWidget(self.scFolderStat, 1)
        self.load_sc_folder()
        v.addStretch(1)
        return w

    def refresh_language_buttons(self):
        pref = i18n.current_pref() if i18n else "auto"
        for c, b in getattr(self, "langBtns", {}).items():
            b.set_base("cyan" if c == pref else "")
        if hasattr(self, "langStat") and i18n is not None:
            self.langStat.setText(i18n.current_lang().upper() if pref == "auto" else "")

    def set_language(self, code):
        self.d.set_ui_language(code)

    def _bx_decoy(self):
        return self.d.extras.get("decoy") or {}

    def _bx_voice(self):
        return self.d.extras.get("voice") or {}

    def _bx_interval(self, delta):
        cur = int((self.d.extras.get("afk") or {}).get("interval_s") or 180)
        self.d.extras_call("/api/extras/settings", {"afk": {"interval_s": max(1, min(3600, cur + delta))}})

    def _bx_burst(self, delta):
        cur = int(self._bx_decoy().get("default_burst") or 3)
        self.d.extras_call("/api/extras/settings", {"decoy": {"default_burst": max(1, min(10, cur + delta))}})

    def _bx_tele(self, enable):
        self.bxTeleStat.setText("updating user.cfg…")
        def done(res):
            self._bx_tele_msg = str(res.get("message") or "")
            self.refresh_extras()
        self.d.extras_call("/api/telemetry_cfg", {"enable": enable}, done)

    def refresh_extras(self):
        self.refresh_ux()
        if not hasattr(self, "bxAfk"):
            return
        ex = self.d.extras or {}
        afk = ex.get("afk") or {}
        self.bxAfk.setText("AFK ON  (tap to stop)" if afk.get("on") else "AFK OFF  (tap to start)")
        self.bxAfk.set_base("warn" if afk.get("on") else "")
        self.bxAfkInt.setText(f"{int(afk.get('interval_s') or 180)} s")
        self.bxAfkStat.setText(str(afk.get("last") or ""))
        dc = self._bx_decoy()
        self.bxDecoy.setText("ENABLED" if dc.get("enabled") else "OFF")
        self.bxDecoy.set_base("on" if dc.get("enabled") else "")
        self.bxBurst.setText(str(int(dc.get("default_burst") or 3)))
        self.bxBind.setText(f"keybind: {dc.get('bind') or 'decoy_burst_up'}")
        ships = dc.get("ships") or {}
        self.bxShips.setText("   ·   ".join(f"{k} = {v}" for k, v in ships.items()) if ships
                             else "none (set them in the web CONFIG or dash_extras.json)")
        self.bxDecoyStat.setText(str(dc.get("last") or ""))
        vc = self._bx_voice()
        self.bxVoice.setText("ENABLED" if vc.get("enabled") else "OFF")
        self.bxVoice.set_base("on" if vc.get("enabled") else "")
        self.bxVoiceMode.setText("MODE: WAKE WORD" if vc.get("mode") == "wake" else "MODE: PUSH-TO-TALK")
        self.bxPtt.setVisible(vc.get("mode") != "wake")
        self.bxVoiceStat.setText(str(vc.get("status") or "") + (f"   ·   last: {vc['last']}" if vc.get("last") else ""))
        aon = (ex.get("actions") or {}).get("enabled") is not False
        self.bxActions.setText("TELEMETRY ACTIONS: " + ("ON" if aon else "OFF"))
        self.bxActions.set_base("on" if aon else "")
        chans = ex.get("telemetry_cfg") or []
        base = "   ·   ".join(f"{c.get('channel')}: telemetry {'ON' if c.get('enabled') else 'OFF'}" for c in chans) \
            or "Star Citizen folder not detected"
        msg = getattr(self, "_bx_tele_msg", "")
        self.bxTeleStat.setText(base + (f"   ·   {msg}" if msg else ""))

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

    def toggle_radr_chime(self):
        on = dm.betty_state(self.d.m.APEX).get("radr_chime", True)
        self.d.send({"type": "apex", "cmd": "radr_chime", "on": not on})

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
        if hasattr(self, "radrChimeBtn"):
            rc_on = st.get("radr_chime", True)
            self.radrChimeBtn.set_base("on" if rc_on else "off")
            self.radrChimeBtn.setText("RADR CHIME: ON" if rc_on else "RADR CHIME: OFF")
        if hasattr(self, "radrStyleBtns"):
            cur = st.get("radr_chime_style") or "f18_rwr"
            for sid, b in self.radrStyleBtns.items():
                b.set_base("cyan" if sid == cur else "")
        for n, b in self.packBtns.items():
            b.set_base("on" if st["pack"] == n else "")
        for n, b in self.voiceBtns.items():
            b.set_base("on" if st["voice"] == n else "")
        fx = st.get("fx") or []
        for n, b in self.fxBtns.items():
            b.set_base("cyan" if n in fx else "")
        try:
            pst = max(-12, min(4, int(st.get("pitch_st", 0) or 0)))
        except (TypeError, ValueError):
            pst = 0
        if not self.timbre.isSliderDown() and self.timbre.value() != pst:
            self.timbre.blockSignals(True)
            self.timbre.setValue(pst)
            self.timbre.blockSignals(False)
        self.timbreV.setText(self._timbre_text(self.timbre.value()))

    @staticmethod
    def _timbre_text(v):
        return f"{v:+d} st" if v else "0 st"

    def _timbre_moved(self, v):
        self.timbreV.setText(self._timbre_text(v))
        if not self.timbre.isSliderDown():          # step change (keys / groove click): send right away
            self._timbre_send()

    def _timbre_send(self):
        self.d.send({"type": "apex", "cmd": "betty_pitch", "semitones": int(self.timbre.value()), "test": True})

    def _timbre_reset(self):
        self.timbre.blockSignals(True)
        self.timbre.setValue(0)
        self.timbre.blockSignals(False)
        self.timbreV.setText("0 st")
        self._timbre_send()

    def open(self):
        self.reposition(True)
        self.refresh()
        if hasattr(self, "refresh_extras"):
            self.d.extras_call("/api/extras")
            self.refresh_extras()
        self.raise_()
        self.show()
        if hasattr(self, "load_lan_info"):
            self.load_lan_info()
            self.refresh_ux()
        if hasattr(self, "refresh_addons"):
            self.refresh_addons()
            self.d.extras_call("/api/demo", done=lambda res: self.d.apply_demo((res or {}).get("demo")))
        try:
            import config_layout
            if not getattr(self, "_regrouped", False):
                config_layout.install(self)
            config_layout.open_default(self)
        except Exception as e:
            print("config layout:", type(e).__name__, e)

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
        self._primary = L(str(primary))
        self.sub = str(sub)
        super().__init__(self._primary, st, parent=parent, led=led, cut=cut)

    def setText(self, text):
        self._primary = L(str(text))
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
        p.drawText(QRectF(area.left(), y0 + ph + gap, area.width(), sh), Qt.AlignCenter, L(self.sub))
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
        self.vg = None
        self.k = 1.0            # drawing scale for ticks / labels / heading readout

    def set_heading(self, hdg):
        try:
            hdg = float(hdg) if hdg is not None else None
        except (TypeError, ValueError):
            hdg = None
        if hdg is not None and not math.isfinite(hdg):
            hdg = None          # NaN / inf -> show "---°" instead of failing to paint
        self.snap = {"hdg_num": hdg}
        self.update()

    def set_vg(self, vg):
        """VerseGuide snapshot: target bearing pip + steering cue on the tape."""
        if vg is not self.vg:
            self.vg = vg
            self.update()

    def showEvent(self, e):
        super().showEvent(e)
        self.update()           # repaint fresh when the FPS view becomes visible

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        THM.fill_bg(p, self.rect(), self, QColor("#040a12"))
        self._draw_heading_tape(p, rect, self.snap.get("hdg_num"), self.k)
        self._draw_vg_target(p, rect, self.snap.get("hdg_num"))
        p.setPen(QPen(QColor("#153c59"), 1.0))
        p.setBrush(Qt.NoBrush)
        p.drawRect(rect)
        p.end()

    def _draw_vg_target(self, p: QPainter, rect: QRectF, hdg):
        brg = vg_target_bearing(self.vg)
        if brg is None or hdg is None:
            return
        p.save()
        p.setClipRect(rect)
        cx = rect.center().x()
        px_per_deg = rect.width() / 110.0
        delta = ((brg - (hdg % 360.0) + 540.0) % 360.0) - 180.0
        x = cx + delta * px_per_deg
        col = QColor("#ffb62e")
        lo, hi = rect.left() + 9.0, rect.right() - 9.0
        yb = rect.bottom() - 1.0
        if x < lo or x > hi:
            # off the tape: amber chevron pinned to the side the target lies on
            edge = lo if x < lo else hi
            sgn = -1.0 if x < lo else 1.0
            p.setBrush(col)
            p.setPen(Qt.NoPen)
            p.drawPolygon(QPolygonF([QPointF(edge + sgn * 7, yb - 8), QPointF(edge - sgn * 2, yb - 15),
                                     QPointF(edge - sgn * 2, yb - 1)]))
        else:
            p.setBrush(col)
            p.setPen(QPen(QColor("#3a2400"), 1.0))
            p.drawPolygon(QPolygonF([QPointF(x, yb - 14), QPointF(x + 6.5, yb - 7.5), QPointF(x, yb - 1),
                                     QPointF(x - 6.5, yb - 7.5)]))
            p.setPen(QPen(col, 1.4))
            p.drawLine(QPointF(x, rect.top() + 1), QPointF(x, yb - 15))
        p.setFont(QFont(MONO_FONT, 8, QFont.Bold))
        p.setPen(col)
        p.drawText(QRectF(rect.left() + 6, rect.top() + 2, 70, 14), Qt.AlignLeft | Qt.AlignVCenter, f"TGT {int(round(brg)) % 360:03d}°")
        cue, cc = vg_steer_cue(self.vg)
        if cue:
            p.setFont(QFont(UI_FONT, 9, QFont.Bold))
            p.setPen(QColor(cc))
            p.drawText(QRectF(rect.right() - 260, rect.top() + 2, 252, 14), Qt.AlignRight | Qt.AlignVCenter, cue)
        p.restore()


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
                   Qt.AlignCenter, L("FLIGHT READY"))
        f2 = QFont(UI_FONT, 13, QFont.Bold)
        f2.setLetterSpacing(QFont.AbsoluteSpacing, 2.4)
        p.setFont(f2)
        p.setPen(QColor("#ffc24a"))
        p.drawText(QRectF(r.left(), r.top() + r.height() * 0.58, r.width(), r.height() * 0.26),
                   Qt.AlignCenter, L("SHIP POWER OFFLINE — TAP TO INITIALIZE"))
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
        big = getattr(self, "big", False)
        p.setFont(QFont(UI_FONT, 12 if big else 8, QFont.Bold))
        p.setPen(QColor("#8fb6d2"))
        p.drawText(QRectF(cx + (10 if big else 8), r.top(), r.width() * 0.62, r.height()), Qt.AlignLeft | Qt.AlignVCenter, label)
        p.setFont(QFont(MONO_FONT, 13 if big else 9, QFont.Bold))
        p.setPen(col)
        p.drawText(r.adjusted(0, 0, -7, 0), Qt.AlignRight | Qt.AlignVCenter, txt)
        p.end()


class FlightRibbon(_FlashMixin, QWidget):
    """Large bright telemetry ribbon: MODE | G-LOAD | SPEED | ALT | RAD ALT | VSI with warning colours."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._flash_init()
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
        p.drawText(rect.adjusted(12, 5, -8, 0), Qt.AlignLeft | Qt.AlignTop, L("MODE"))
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
        THM.fill_bg(p, self.rect(), self, QColor("#040a12"))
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
        self._flash_track({"mode": mm})
        self._mode_cell(p, QRectF(0, 0, cw, h), mm, mm_col)
        self._flash_draw(p, QRectF(0, 0, cw, h), "mode")
        spd_col = col_for("speed", bright)
        vsi = s.get("vsi_num")
        vsi_txt = s.get("vsi_txt", "—")
        if vsi is not None and vsi > 0.05:
            vsi_txt = "+" + vsi_txt
        vsi_base = QColor("#3dff8a") if st["vsi"] == "climb" else bright
        gm_txt = s.get("gm_txt", "—")
        cells = [
            (1, "g", L("G-LOAD"), gm_txt, QColor("#35e6ff")),
            (3, "alt", L_split("ALT  m"), s.get("alt_txt", "—"), bright),
            (4, "ralt", L_split("RAD ALT  m"), s.get("ralt_txt", "—"), bright),
            (5, "vsi", L_split("VSI  m/s"), vsi_txt, vsi_base),
        ]
        self._cell(p, QRectF(2 * (cw + gap), 0, cw, h), L_split("SPEED  m/s"), s.get("speed_txt", "—"), spd_col, big=True,
                   sub=(L("BOOST") if s.get("boost_engaged") else ""),
                   alert=st["speed"] if st["speed"] in ("amber", "red") else None)
        for i, key, lb, val, base in cells:
            c = col_for(key, base) if val != "—" else C_MUTED
            alert = st[key] if st[key] in ("amber", "red") else None
            self._cell(p, QRectF(i * (cw + gap), 0, cw, h), lb, val, c, alert=alert)
            if key == "alt":
                self._flash_draw(p, QRectF(i * (cw + gap), 0, cw, h), "alt")
        p.end()


GAUGE_LABELS = {"WALL": "TOP SPD"}     # Edge redesign: plain-language gauge names


class BottomCards(_FlashMixin, ShipMfdWidget):
    """Flight U-layout cards. part='all' draws the 3 cards side by side; 'shields' / 'nav' / 'fuel'
    draw only that card filling the whole widget (left leg / center bottom / right leg of the U)."""

    def __init__(self, parent=None, part: str = "all"):
        super().__init__(parent)
        self.part = part
        self._flash_init()
        THM.register(self, "ring" if part in ("all", "shields") else "card")

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        w, h = self.width(), self.height()
        if w < 120 or h < 80:
            p.end()
            return
        s = self.snap
        THM.fill_bg(p, self.rect(), self, QColor("#040a12"))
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
            THM.card(p, cr, self, 7.0)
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
            strip_h = 0.0          # Edge redesign: face % now labelled on the outer ring itself
            area = QRectF(c1.left() + 6, strip_top + strip_h + 2.0, c1.width() - 12,
                          c1.bottom() - 6.0 - (strip_top + strip_h + 2.0))
            label_w = 62.0
            f_badge = QFont(MONO_FONT, 13 if tall else 10, QFont.Black)
            fmb = QFontMetrics(f_badge)
            badge_lh = float(fmb.height())
            side_bw = fmb.horizontalAdvance("100%") + 12.0           # two-line P / S badges
            R = min(area.height() / 2.0 - badge_lh / 2.0 - 4.0, area.width() / 2.0 - side_bw / 2.0 + 6.0)
            R = max(28.0, R)
            cx, cy = area.center().x(), area.center().y()
            if getattr(self, "part", "all") == "shields":
                prev = getattr(self, "_shield_ring", None)
                self._shield_ring = (cx, cy, R)
                if prev != self._shield_ring:
                    win = self.window()
                    if hasattr(win, "_place_shield_buttons"):
                        QTimer.singleShot(0, win._place_shield_buttons)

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
            title_w = QFontMetrics(f_hdr).horizontalAdvance(L("SHIELDS"))
            p.setPen(C_MUTED)
            p.drawText(QRectF(c1.left() + 10, c1.top() + 4, title_w + 2, 20), Qt.AlignLeft | Qt.AlignVCenter,
                       L("SHIELDS"))
            armor_h = s.get("armor")
            f_side = QFont(MONO_FONT, 9, QFont.Bold)
            p.setFont(f_side)
            arm_txt = "ARM --" if armor_h is None else f"ARM {round(armor_h * 100)}%"
            arm_w = QFontMetrics(f_side).horizontalAdvance(arm_txt)
            sh_hdr_txt = "SHLD OFF" if sh_on is False else (f"SHLD {round(sh_lvl * 100)}%" if sh_lvl is not None else "SHLD —")
            f_sh = QFont(MONO_FONT, 10, QFont.Black)
            sh_w = QFontMetrics(f_sh).horizontalAdvance(sh_hdr_txt)
            right_x = c1.right() - 10
            p.setPen(C_RED if sh_on is False else self._level_color(eff_lvl))
            p.setFont(f_sh)
            p.drawText(QRectF(right_x - sh_w, c1.top() + 4, sh_w + 1, 20), Qt.AlignRight | Qt.AlignVCenter, sh_hdr_txt)
            arm_right = right_x - sh_w - 12
            p.setFont(f_side)
            p.setPen(QColor("#8a7a55") if armor_h is None else QColor("#ffc24a"))
            p.drawText(QRectF(arm_right - arm_w, c1.top() + 4, arm_w + 1, 20), Qt.AlignRight | Qt.AlignVCenter, arm_txt)
            def seg_arc(radius, start_deg, span_deg, val, width, segs):
                rect = QRectF(cx - radius, cy - radius, radius * 2, radius * 2)
                p.setBrush(Qt.NoBrush)
                p.setPen(QPen(QColor("#4a0f1a") if sh_on is False else QColor("#0d2538"), width,
                              Qt.SolidLine, Qt.FlatCap))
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

            ring_w = max(8.0, R * 0.16)
            if THM.on():
                THM.ring_fx(p, cx, cy, R, ring_w, alert=sh_on is False)
                _fr = R + ring_w + 10.0
                self._fx_rect = QRectF(cx - _fr, cy - _fr, 2 * _fr, 2 * _fr)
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
            # readable per-face badges sitting on the ring (F top, P left, A bottom, S right)
            p.setFont(f_badge)
            covered = getattr(self, "_shield_button_faces", set()) if getattr(self, "part", "all") == "shields" else set()
            badge_face = {"F": "FRONT", "A": "BACK", "P": "LEFT", "S": "RIGHT"}
            for nm_, v, a0, span, _segs in arcs:
                if badge_face.get(nm_) in covered:
                    continue
                mid = math.radians(90.0 if nfaces == 1 else a0 + span / 2.0)
                bx, by = cx + R * math.cos(mid), cy - R * math.sin(mid)
                side = nm_ in ("P", "S")
                vtxt = pct(v)
                bcol = C_RED if sh_on is False else (self._level_color(v) if v is not None else C_MUTED)
                if side:
                    bw_, bh_ = side_bw, badge_lh * 2.0 + 4.0
                else:
                    bw_, bh_ = fmb.horizontalAdvance(f"{nm_} {vtxt}") + 14.0, badge_lh + 4.0
                br_ = QRectF(bx - bw_ / 2.0, by - bh_ / 2.0, bw_, bh_)
                br_.translate(max(0.0, c1.left() + 3 - br_.left()) - max(0.0, br_.right() - (c1.right() - 3)),
                              max(0.0, c1.top() + 22 - br_.top()) - max(0.0, br_.bottom() - (c1.bottom() - 3)))
                p.setPen(QPen(bcol, 1.4))
                p.setBrush(QColor(4, 11, 20, 238))
                p.drawRoundedRect(br_, 4, 4)
                if side:
                    p.setPen(QColor("#9cc6e4"))
                    p.drawText(QRectF(br_.left(), br_.top() + 2, bw_, badge_lh), Qt.AlignCenter, nm_)
                    p.setPen(bcol)
                    p.drawText(QRectF(br_.left(), br_.top() + 2 + badge_lh, bw_, badge_lh), Qt.AlignCenter, vtxt)
                else:
                    tw_ = fmb.horizontalAdvance(nm_ + " ")
                    vw_ = fmb.horizontalAdvance(vtxt)
                    x0_ = br_.center().x() - (tw_ + vw_) / 2.0
                    p.setPen(QColor("#9cc6e4"))
                    p.drawText(QRectF(x0_, br_.top(), tw_ + 2, br_.height()), Qt.AlignLeft | Qt.AlignVCenter, nm_)
                    p.setPen(bcol)
                    p.drawText(QRectF(x0_ + tw_, br_.top(), vw_ + 3, br_.height()), Qt.AlignLeft | Qt.AlignVCenter, vtxt)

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
                g = QColor(hcol.red(), hcol.green(), hcol.blue(), THM.halo_alpha(55))
                p.setPen(QPen(g, hw + 4.0, Qt.SolidLine, Qt.FlatCap))
                p.drawArc(hrect, 90 * 16, -int(round(360 * min(1.0, hull) * 16)))
                p.setPen(QPen(hcol, hw, Qt.SolidLine, Qt.FlatCap))
                p.drawArc(hrect, 90 * 16, -int(round(360 * min(1.0, hull) * 16)))
            p.setFont(QFont(UI_FONT, max(7, min(14, int(hr * 0.24))), QFont.Bold))
            p.setPen(C_MUTED)
            p.drawText(QRectF(cx - hr, cy - hr * 0.62, hr * 2, hr * 0.36), Qt.AlignCenter, "HULL")
            p.setFont(QFont(MONO_FONT, max(10, min(30, int(hr * 0.46))), QFont.Bold))
            p.setPen(hcol if hull is not None else C_MUTED)
            THM.glow_text(p, QRectF(cx - hr, cy - hr * 0.26, hr * 2, hr * 0.62), Qt.AlignCenter,
                        f"{round(hull * 100)}%" if hull is not None else "—")

        if part in ("all", "nav"):
            # -- Middle: Quantum Travel + Nav / Contract.  Base layout is 124 px tall; when the squadron
            #    board collapses (no wingmen) the card gets more height and everything scales up with it.
            kk = max(1.0, min(2.2, c2.height() / 124.0))
            kf = 1.0 + (kk - 1.0) * 0.8

            def fz(sz):
                return max(6, int(round(sz * kf)))
            T = c2.top() + max(0.0, (c2.height() - 124.0 * kk) / 2.0)
            mx_ = 10.0 * kf
            qt = s.get("quantum") or {}
            qst = qt.get("state") or "STANDBY"
            qactive = qst not in ("OFF", "STANDBY", "—", "")
            qcol = C_CYAN if qst == "TRAVELING" else (C_AMBER if qactive else C_MUTED)
            f_qh = QFont(UI_FONT, fz(9), QFont.Bold)
            f_qh.setLetterSpacing(QFont.AbsoluteSpacing, 1.5)
            p.setFont(f_qh)
            p.setPen(qcol)
            p.drawText(QRectF(c2.left() + mx_, T + 6 * kk, c2.width() - 2 * mx_, 16 * kk), Qt.AlignLeft | Qt.AlignVCenter,
                       f"{L('QUANTUM')}  ·  {qst}")
            dest = qt.get("destination") or ("STANDBY" if not qactive else "LOCKED")
            p.setFont(QFont(UI_FONT, fz(12), QFont.Bold))
            p.setPen(C_TEXT if qactive else C_MUTED)
            p.drawText(QRectF(c2.left() + mx_, T + 23 * kk, c2.width() - 2 * mx_, 20 * kk), Qt.AlignLeft | Qt.AlignVCenter,
                       f"→ {dest}" if qt.get("destination") else dest)
            eta = qt.get("eta_text") or "—"
            dist = qt.get("distance_text") or "—"
            p.setFont(QFont(MONO_FONT, fz(9), QFont.Bold))
            p.setPen(C_CYAN if qactive else C_MUTED)
            p.drawText(QRectF(c2.left() + mx_, T + 44 * kk, c2.width() - 2 * mx_, 16 * kk), Qt.AlignLeft | Qt.AlignVCenter,
                       f"ETA {eta}   ·   DIST {dist}")
            sp, cal = qt.get("spool"), qt.get("calibration")
            qprog = cal if (qst == "ALIGNING" and cal is not None) else (
                sp if sp is not None else (1.0 if qst == "TRAVELING" else 0.0))
            qbar = QRectF(c2.left() + mx_, T + 64 * kk, c2.width() - 2 * mx_, 8 * kk)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor("#0a2033"))
            p.drawRect(qbar)
            if qprog and qprog > 0:
                p.setBrush(C_CYAN if qst == "TRAVELING" else C_AMBER)
                p.drawRect(QRectF(qbar.left(), qbar.top(), qbar.width() * min(1.0, qprog), qbar.height()))
            div_y = T + 80.0 * kk
            p.setPen(QPen(QColor("#13334b"), 1.0))
            p.drawLine(QPointF(c2.left() + mx_, div_y), QPointF(c2.right() - mx_, div_y))
            loc = s.get("location") or {}
            ct = s.get("contract") or {}
            arm_w = 74.0 * kf
            p.setFont(QFont(UI_FONT, fz(10), QFont.Bold))
            p.setPen(C_TEXT if loc.get("breadcrumb") else C_MUTED)
            p.drawText(QRectF(c2.left() + mx_, div_y + 5 * kk, c2.width() - (arm_w + 22 if loc.get("armistice") else 2 * mx_), 18 * kk),
                       Qt.AlignLeft | Qt.AlignVCenter, loc.get("breadcrumb") or "NO LOCATION")
            if loc.get("armistice"):
                ar = QRectF(c2.right() - arm_w - mx_, div_y + 5 * kk, arm_w, 17 * kk)
                p.fillPath(chamfer_path(ar, 3.0), QColor("#0b3a28"))
                p.setPen(QPen(C_GREEN, 1.0))
                p.setBrush(Qt.NoBrush)
                p.drawPath(chamfer_path(ar, 3.0))
                p.setFont(QFont(MONO_FONT, fz(7), QFont.Bold))
                p.setPen(C_GREEN)
                p.drawText(ar, Qt.AlignCenter, "ARMISTICE")
            # Environment stats (EXT TEMP / RADIATION / ATMO / GRAVITY) moved to the FPS view;
            # the space under the quantum bar now belongs to the Blue-Force Squadron board.
            parts = tele5_parts(s)
            if parts:
                sr = QRectF(c2.left() + 8.0, div_y + 25.0 * kk, c2.width() - 16.0, 18.0 * kk)   # slim row under the location
                size = fz(9)
                total = lambda sz: sum(QFontMetrics(QFont(MONO_FONT, sz, QFont.Bold)).horizontalAdvance(t) for t, _ in parts) + 14 * (len(parts) - 1)
                while size > 6 and total(size) > sr.width():
                    size -= 1
                fnt = QFont(MONO_FONT, size, QFont.Bold)
                p.setFont(fnt)
                fm = QFontMetrics(fnt)
                x = sr.left() + max(0.0, (sr.width() - total(size)) / 2.0)
                for t, col in parts:
                    tw = fm.horizontalAdvance(t)
                    p.setPen(col)
                    p.drawText(QRectF(x, sr.top(), tw + 2, sr.height()), Qt.AlignLeft | Qt.AlignVCenter, t)
                    x += tw
                    if (t, col) != parts[-1]:
                        p.setPen(QColor("#2a5573"))
                        p.drawText(QRectF(x, sr.top(), 14, sr.height()), Qt.AlignCenter, "·")
                        x += 14

        if part in ("all", "fuel"):
            # -- Right: vertical segmented columns BOOST / WALL / H2 / QT
            #    (combat energy BOOST + WALL on the left, fuel H2 + QT on the right)
            #    Compact military-MFD instrument cluster: chamfered rails, 25/50/75 ticks,
            #    color-coded headers, glowing active segments, dark recessed wells.
            bpct = s.get("boost_pct")
            h2 = s.get("h2_frac")
            qtf = s.get("qt_frac")
            wall = s.get("wall") or {}
            w_pct = wall.get("pct", 0) or 0
            bcol_raw = str(s.get("boost_col", "#28e0ff") or "#28e0ff").lower()
            if bcol_raw in ("#ff4040", "#ff3b4e"):
                boost_col = C_RED                      # boost reserves critical
            elif bcol_raw in ("#ffcc33",):
                boost_col = QColor("#ffb52a")          # boost engaged: amber
            else:
                boost_col = QColor("#28e0ff")          # electric cyan
            cols = [
                (L("BOOST"), None if bpct is None else bpct / 100.0, f"{bpct}%" if bpct is not None else "—",
                 boost_col, None, "boost"),
                ("WALL", w_pct / 100.0, f"{round(w_pct)}%" if w_pct else "—",
                 C_RED if wall.get("warn") else QColor("#ffb02e"), (s.get("wall_warn", 90) or 90) / 100.0, "wall"),
                ("H2", h2, f"{round(h2 * 100)}%" if h2 is not None else "—",
                 self._level_color(h2, hi=0.25, mid=0.10, hi_col=QColor("#2fe6ff")), None, "h2"),
                ("QT", qtf, f"{round(qtf * 100)}%" if qtf is not None else "—",
                 self._level_color(qtf, hi=0.25, mid=0.10, hi_col=QColor("#8fb4ff")), None, "qt"),
            ]
            n = len(cols)
            tall = c3.height() > 240
            # recessed cluster well holding all four gauges
            well = c3.adjusted(4.0, 4.0, -4.0, -4.0)
            p.setPen(QPen(QColor("#0f2c42"), 1.0))
            p.setBrush(QColor("#040c16"))
            p.drawPath(chamfer_path(well, 6.0))
            cgap = 3.0
            side = 7.0
            colw = (c3.width() - 2 * side - cgap * (n - 1)) / n
            top_lbl = c3.top() + 8
            lbl_h = 20.0 if tall else 15.0
            val_y = top_lbl + lbl_h + 4
            bar_top = val_y + (28 if tall else 21)
            note_h = 18.0
            bar_bot = c3.bottom() - 9 - note_h - 4
            # thin dividers between gauges inside the cluster
            for i in range(1, n):
                dx = c3.left() + side + i * (colw + cgap) - cgap / 2.0
                p.setPen(QPen(QColor("#0d2638"), 1.0))
                p.drawLine(QPointF(dx, top_lbl + 2), QPointF(dx, bar_bot + note_h))
            for i, (nm, frac, vtxt, col, thr, kind) in enumerate(cols):
                x = c3.left() + side + i * (colw + cgap)
                # header: colored label with a short accent underline in the gauge color
                # "WALL" = current speed as a % of this ship's learned max boosted speed -> shown as TOP SPD
                shown = GAUGE_LABELS.get(nm, nm)
                fsz = 14 if tall else 11
                while True:
                    f_n = QFont(UI_FONT, fsz, QFont.Bold)
                    f_n.setLetterSpacing(QFont.AbsoluteSpacing, 0.8)
                    if fsz <= 8 or QFontMetrics(f_n).horizontalAdvance(shown) <= colw - 2:
                        break
                    fsz -= 1
                p.setFont(f_n)
                hcol = QColor(col)
                if frac is None:
                    hcol = C_MUTED
                p.setPen(hcol if frac is not None else C_MUTED)
                p.drawText(QRectF(x - 1, top_lbl, colw + 2, lbl_h), Qt.AlignCenter, shown)
                uw = min(colw * 0.55, 34.0)
                p.setPen(Qt.NoPen)
                acc = QColor(hcol)
                acc.setAlpha(170 if frac is not None else 70)
                p.setBrush(acc)
                p.drawRect(QRectF(x + (colw - uw) / 2.0, top_lbl + lbl_h, uw, 1.5))
                # numeric readout
                p.setFont(QFont(MONO_FONT, 19 if tall else 13, QFont.Bold))
                p.setPen(QColor("#e8fbff") if frac is None else col.lighter(118))
                if frac is None:
                    p.setPen(C_MUTED)
                THM.glow_text(p, QRectF(x, val_y, colw, 24), Qt.AlignCenter, vtxt, strength=0.8)
                # chamfered gauge rail
                bw = min(colw * 0.70, 58.0 if tall else 42.0)
                bar = QRectF(x + (colw - bw) / 2.0, bar_top, bw, max(20.0, bar_bot - bar_top))
                rail = chamfer_path(bar, 5.0)
                p.setPen(QPen(QColor("#1b4a68"), 1.1))
                p.setBrush(QColor("#02070d"))
                p.drawPath(rail)
                # inner bevel highlight along the left edge
                p.setPen(QPen(QColor("#0c2233"), 1.0))
                p.drawLine(QPointF(bar.left() + 1.5, bar.top() + 6), QPointF(bar.left() + 1.5, bar.bottom() - 6))
                segs = 16
                sgap = 1.6
                inset = 4.0
                seg_h = (bar.height() - sgap * (segs + 1)) / segs
                frac_d = None if frac is None else THM.ease(self, kind, max(0.0, min(1.0, frac)))
                lit = 0 if frac_d is None else int(round(max(0.0, min(1.0, frac_d)) * segs))
                p.save()
                p.setClipPath(rail)
                for k in range(segs):
                    sy = bar.bottom() - sgap - (k + 1) * seg_h - k * sgap
                    sr = QRectF(bar.left() + inset, sy, bar.width() - 2 * inset, max(1.5, seg_h))
                    if k < lit:
                        if kind == "wall":
                            t = k / max(1, segs - 1)
                            if wall.get("warn"):
                                c0, c1_ = QColor("#ff7a2a"), QColor("#ff2f45")
                            else:
                                c0, c1_ = QColor("#ffc24a"), QColor("#ff6a2a")
                            scol = QColor(int(c0.red() + (c1_.red() - c0.red()) * t),
                                          int(c0.green() + (c1_.green() - c0.green()) * t),
                                          int(c0.blue() + (c1_.blue() - c0.blue()) * t))
                        else:
                            scol = QColor(col)
                        # subtle glow
                        g = QColor(scol)
                        g.setAlpha(55)
                        p.setPen(Qt.NoPen)
                        p.setBrush(g)
                        p.drawRect(sr.adjusted(-2.0, -1.0, 2.0, 1.0))
                        # segment body with a brighter top edge (beveled look)
                        p.setBrush(scol)
                        p.drawRect(sr)
                        hi = QColor(scol.lighter(140))
                        hi.setAlpha(150)
                        p.setBrush(hi)
                        p.drawRect(QRectF(sr.left(), sr.top(), sr.width(), max(1.0, sr.height() * 0.22)))
                    else:
                        # dark recessed well
                        p.setPen(Qt.NoPen)
                        p.setBrush(QColor("#081827"))
                        p.drawRect(sr)
                        p.setBrush(QColor("#040c15"))
                        p.drawRect(sr.adjusted(0.0, 1.0, 0.0, 0.0))
                p.restore()
                # 25 / 50 / 75 % tick marks on both sides of the rail
                for q in (0.25, 0.50, 0.75):
                    ty_ = bar.bottom() - bar.height() * q
                    major = abs(q - 0.5) < 1e-6
                    p.setPen(QPen(QColor("#4f86a8") if major else QColor("#2f5d7a"), 1.0))
                    # short ticks kept inside the rail's side margin so neighbouring gauges never get joined
                    tl = 3.0 if major else 2.0
                    p.drawLine(QPointF(bar.left() + 0.8, ty_), QPointF(bar.left() + 0.8 + tl, ty_))
                    p.drawLine(QPointF(bar.right() - 0.8 - tl, ty_), QPointF(bar.right() - 0.8, ty_))
                if thr is not None:
                    ty_ = bar.bottom() - bar.height() * max(0.0, min(1.0, thr))
                    # crisp glowing threshold notch
                    glow = QColor(C_AMBER)
                    glow.setAlpha(70)
                    p.setPen(QPen(glow, 6.0))
                    p.drawLine(QPointF(bar.left() - 6, ty_), QPointF(bar.right() + 6, ty_))
                    p.setPen(QPen(QColor("#ffe08a"), 2.0))
                    p.drawLine(QPointF(bar.left() - 6, ty_), QPointF(bar.right() + 6, ty_))
                    p.setPen(Qt.NoPen)
                    p.setBrush(QColor("#ffe08a"))
                    for nx, d in ((bar.left() - 6, 1), (bar.right() + 6, -1)):
                        tri = QPainterPath()
                        tri.moveTo(nx, ty_ - 4)
                        tri.lineTo(nx + d * 4.5, ty_)
                        tri.lineTo(nx, ty_ + 4)
                        tri.closeSubpath()
                        p.drawPath(tri)
                p.setFont(QFont(MONO_FONT, 10 if tall else 8, QFont.Bold))
                p.setPen(C_MUTED)
                note = ""
                if nm == "WALL":
                    mx = wall.get("max_num")
                    note = f"MAX {round(mx)}" if mx else "NOT SET"
                    p.setPen(QColor("#c9a25a") if mx else C_MUTED)
                elif kind in ("h2", "qt") and frac is not None and frac < 0.25:
                    note = L("CRITICAL") if frac < 0.10 else L("LOW")
                    p.setPen(C_RED if frac < 0.10 else C_AMBER)
                p.drawText(QRectF(x - 2, bar.bottom() + 3, colw + 4, note_h), Qt.AlignCenter, note)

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


def _fps_card_paint(w):
    p = QPainter(w)
    p.setRenderHint(QPainter.Antialiasing, True)
    THM.card(p, QRectF(w.rect()).adjusted(1, 1, -1, -1), w, 7.0)
    p.end()


class VitalsPanel(QWidget):
    """FPS PILOT VITALS card styled like the Environment card: slanted segmented mini-bars for
    OXYGEN / HUNGER / THIRST (health is the big ring in the VITALS card above), and a bottom band with CRIMESTAT, aUEC balance and INTOXICATION
    (body temp and heart rate are shown in the VITALS card above, so they are not repeated here)."""

    ROWS = (("oxygen", "OXYGEN", "#a66bff"),   # purple, so OXYGEN is distinct from the cyan THIRST bar
            ("hunger", "HUNGER", "#ffaa22"), ("thirst", "THIRST", "#28e0ff"))
    TEMP_LO, TEMP_HI = 30.0, 43.0

    def __init__(self, parent=None):
        super().__init__(parent)
        self.frac = {k: None for k, _, _ in self.ROWS}
        self.body_temp = None
        self.heart = None
        self.intox = None
        self.crime = None
        self.uec = None
        self.setFocusPolicy(Qt.NoFocus)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

    def set_law(self, crime, uec):
        """FPS revision 3: the bottom band shows CRIMESTAT + aUEC (body temp / heart rate live in the
        VITALS card above) plus INTOXICATION."""
        self.crime, self.uec = crime, uec
        self.update()

    def set_vitals(self, vt):
        for k, _, _ in self.ROWS:
            self.frac[k] = (vt.get(k) or {}).get("frac")
        self.body_temp = (vt.get("body_temperature") or {}).get("current")
        self.heart = vt.get("heart_rate")
        self.intox = vt.get("intoxication")
        self.update()

    @staticmethod
    def _slant_bar(p, x, y, w, h, n, lit, col):
        gap = max(2.0, w / n * 0.34)
        tw = (w - gap * (n - 1)) / n
        slant = h * 0.42
        p.setPen(Qt.NoPen)
        for i in range(n):
            x0 = x + i * (tw + gap)
            p.setBrush(QColor(col) if i < lit else QColor("#0d2236"))
            p.drawPolygon(QPolygonF([QPointF(x0 + slant, y), QPointF(min(x0 + tw + slant, x + w + slant), y),
                                     QPointF(min(x0 + tw, x + w), y + h), QPointF(x0, y + h)]))

    @staticmethod
    def _lab(p, rect, text, size=10, align=Qt.AlignLeft, color="#7fa8c6"):
        f = QFont(UI_FONT, size, QFont.Bold)
        f.setLetterSpacing(QFont.AbsoluteSpacing, 1.6)
        p.setFont(f)
        p.setPen(QColor(color))
        p.drawText(rect, align | Qt.AlignVCenter, text)

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        r = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        THM.card(p, r, self, 7.0)
        pad = 14.0
        L, R = r.left() + pad, r.right() - pad
        W = R - L
        hh = 20.0
        self._lab(p, QRectF(L, r.top() + 4, W, hh), "PILOT VITALS", 10)
        lw = QFontMetrics(QFont(UI_FONT, 10, QFont.Bold)).horizontalAdvance("PILOT VITALS") + 30
        p.setPen(QPen(QColor("#14354d"), 1.0))
        p.drawLine(QPointF(L + lw, r.top() + 4 + hh / 2), QPointF(R, r.top() + 4 + hh / 2))
        top = r.top() + 6 + hh
        bottom_h = max(92.0, (r.bottom() - top) * 0.27)
        rows_h = r.bottom() - 8 - bottom_h - top
        rh = rows_h / float(len(self.ROWS))
        for i, (k, label, base) in enumerate(self.ROWS):
            y = top + i * rh
            f = self.frac[k]
            col = base
            if f is not None and f < 0.15:
                col = "#ff3b4e"
            elif f is not None and f < 0.35:
                col = "#ffaa22"
            lh = max(16.0, rh * 0.42)
            self._lab(p, QRectF(L, y, W * 0.6, lh), label)
            p.setFont(QFont(MONO_FONT, max(13, int(lh * 0.8)), QFont.Bold))
            p.setPen(QColor(col) if f is not None else C_MUTED)
            p.drawText(QRectF(L + W * 0.4, y, W * 0.6, lh), Qt.AlignRight | Qt.AlignVCenter,
                       f"{round(f * 100)}%" if f is not None else "—")
            bh = max(8.0, min(18.0, rh - lh - 6))
            lit = 0 if f is None else int(round(max(0.0, min(1.0, f)) * 24))
            if f is not None and f > 0 and lit == 0:
                lit = 1
            self._slant_bar(p, L, y + lh + 3, W - bh * 0.42, bh, 24, lit, col)
        # bottom band: CRIMESTAT | aUEC BALANCE | INTOXICATION
        # (body temp + heart rate are shown once, in the VITALS card above)
        by = r.bottom() - 6 - bottom_h
        p.setPen(QPen(QColor("#14354d"), 1.0))
        p.drawLine(QPointF(L, by), QPointF(R, by))
        gap = 10.0
        cw = (W - 2 * gap) * 0.36
        cw2 = (W - 2 * gap) * 0.34
        cw3 = (W - 2 * gap) - cw - cw2
        cells = [QRectF(L, by + 6, cw, bottom_h - 10), QRectF(L + cw + gap, by + 6, cw2, bottom_h - 10),
                 QRectF(L + cw + cw2 + 2 * gap, by + 6, cw3, bottom_h - 10)]
        for c in cells[1:]:
            p.setPen(QPen(QColor("#14354d"), 1.0))
            p.drawLine(QPointF(c.left() - gap / 2, c.top() + 2), QPointF(c.left() - gap / 2, c.bottom() - 2))
        big = max(16, min(30, int(bottom_h * 0.36)))
        # crime stat
        c = cells[0]
        cs = self.crime
        has_cs = isinstance(cs, (int, float)) and not isinstance(cs, bool)
        wanted = has_cs and cs > 0
        self._lab(p, QRectF(c.left(), c.top(), c.width(), 16), "CRIMESTAT", 10)
        p.setFont(QFont(MONO_FONT, big, QFont.Bold))
        p.setPen(QColor("#ff3b4e") if wanted else (QColor("#2de88a") if has_cs else C_MUTED))
        txt = str(int(cs)) if has_cs else "—"
        vy = c.top() + 18
        vh = c.bottom() - vy
        p.drawText(QRectF(c.left(), vy, c.width(), vh), Qt.AlignLeft | Qt.AlignVCenter, txt)
        if has_cs:
            adv = QFontMetrics(p.font()).horizontalAdvance(txt)
            p.setFont(QFont(UI_FONT, max(10, int(big * 0.5)), QFont.Black))
            p.drawText(QRectF(c.left() + adv + 8, vy, c.width() - adv - 8, vh), Qt.AlignLeft | Qt.AlignVCenter,
                       "WANTED" if wanted else "CLEAN")
        # aUEC balance
        c = cells[1]
        uec = self.uec
        self._lab(p, QRectF(c.left(), c.top(), c.width(), 16), "aUEC", 10, color="#b8c0cc")
        has_uec = isinstance(uec, (int, float)) and not isinstance(uec, bool)
        utxt = f"{int(uec):,}" if has_uec else "—"
        px = big
        while px > 12 and QFontMetrics(QFont(MONO_FONT, px, QFont.Bold)).horizontalAdvance(utxt) > c.width():
            px -= 1
        p.setFont(QFont(MONO_FONT, px, QFont.Bold))
        p.setPen(QColor("#e6ebf2") if has_uec else C_MUTED)   # silver-white, distinct from the cyan THIRST bar
        p.drawText(QRectF(c.left(), vy, c.width(), vh), Qt.AlignLeft | Qt.AlignVCenter, utxt)
        # intoxication
        c = cells[2]
        ix = self.intox
        self._lab(p, QRectF(c.left(), c.top(), c.width(), 16), "INTOXICATION", 9)
        if ix is not None and ix > 0:
            itxt, icol = f"LVL {int(ix)}", ("#ffaa22" if ix < 3 else "#ff3b4e")
        else:
            itxt, icol = ("NONE" if ix is not None else "—"), ("#2de88a" if ix is not None else None)
        p.setFont(QFont(MONO_FONT, max(14, int(c.height() * 0.28)), QFont.Bold))
        p.setPen(QColor(icol) if icol else C_MUTED)
        p.drawText(QRectF(c.left(), c.top() + 16, c.width(), c.height() * 0.42), Qt.AlignLeft | Qt.AlignVCenter, itxt)
        p.end()


class EnvPanel(QWidget):
    """FPS environment card: slanted segmented tick-bar gauges with a white pointer (Wingman-style).
    Rows: EXTERNAL TEMP (full width) / PRESSURE | GRAVITY / AMBIENT RADIATION (full width)."""

    # key: (label, lo, hi, [(zone_end, colour), ...])  zone_end is in value units
    GAUGES = {
        "ext_temp": ("EXTERNAL TEMP", -60.0, 120.0, [(0.0, "#3f8cff"), (35.0, "#28e0ff"), (60.0, "#ffaa22"), (1e9, "#ff3b4e")]),
        "pressure": ("PRESSURE", 0.0, 2.0, [(0.2, "#ff6a3d"), (1.3, "#2de8c8"), (1e9, "#ffaa22")]),
        "gravity": ("GRAVITY", 0.0, 3.0, [(0.3, "#3f6f9a"), (1.5, "#2de8c8"), (2.2, "#ffaa22"), (1e9, "#ff3b4e")]),
        "radiation": ("AMBIENT RADIATION", 0.0, 100.0, [(10.0, "#2de88a"), (50.0, "#ffaa22"), (1e9, "#ff3b4e")]),
    }

    def __init__(self, parent=None):
        super().__init__(parent)
        self.raw = {k: None for k in self.GAUGES}
        self.txt = {k: "—" for k in self.GAUGES}
        self.col = {k: C_MUTED for k in self.GAUGES}
        self.breathable = None
        self.setFocusPolicy(Qt.NoFocus)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.envTiles = {k: _EnvSlot(self, k) for k in self.GAUGES}

    def set_env(self, ext_temp, pressure, gravity, radiation, breathable):
        self.raw.update(ext_temp=ext_temp, pressure=pressure, gravity=gravity, radiation=radiation)
        self.breathable = breathable if isinstance(breathable, bool) else None
        self.txt["ext_temp"] = "—" if ext_temp is None else f"{ext_temp:.1f} °C"
        self.col["ext_temp"] = C_MUTED if ext_temp is None else (C_CYAN if -10 <= ext_temp <= 40 else C_AMBER)
        self.txt["pressure"] = "—" if pressure is None else f"{pressure:.2f} atm"
        self.txt["gravity"] = "—" if gravity is None else f"{gravity:.2f} G"
        self.txt["radiation"] = "—" if radiation is None else f"{radiation:.1f} RAD/S"
        self.col["radiation"] = C_MUTED if radiation is None else (C_RED if radiation >= 50 else C_AMBER if radiation >= 10 else C_GREEN)
        self.col["pressure"] = C_MUTED if pressure is None else C_CYAN
        self.col["gravity"] = C_MUTED if gravity is None else C_CYAN
        self.update()

    @staticmethod
    def _zone_col(zones, v):
        for end, c in zones:
            if v < end:
                return QColor(c)
        return QColor(zones[-1][1])

    def _ticks(self, p, key, x, y, w, h, n):
        label, lo, hi, zones = self.GAUGES[key]
        v = self.raw[key]
        gap = max(2.0, w / n * 0.38)
        tw = (w - gap * (n - 1)) / n
        slant = h * 0.42
        for i in range(n):
            mid = lo + (i + 0.5) / n * (hi - lo)
            c = self._zone_col(zones, mid)
            if v is None:
                c.setAlpha(70)
            x0 = x + i * (tw + gap)
            p.setPen(Qt.NoPen)
            p.setBrush(c)
            p.drawPolygon(QPolygonF([QPointF(x0 + slant, y), QPointF(x0 + tw + slant, y),
                                     QPointF(x0 + tw, y + h), QPointF(x0, y + h)]))
        if v is None:
            return
        f = max(0.0, min(1.0, (v - lo) / (hi - lo)))
        px = x + slant * 0.5 + f * (w - slant * 0.0)
        px = max(x + 5.0, min(x + w + slant - 5.0, px))
        # bold pointer: larger bright-white triangle with a dark outline + thin needle through the bar
        ph = max(11.0, h * 0.95)
        hw = ph * 0.72
        tri = QPolygonF([QPointF(px - hw, y - ph - 2.5), QPointF(px + hw, y - ph - 2.5), QPointF(px, y - 2.0)])
        p.setPen(QPen(QColor("#02060c"), 2.4, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.drawLine(QPointF(px, y - 3.0), QPointF(px, y + h + 3.0))
        p.setBrush(QColor("#ffffff"))
        p.drawPolygon(tri)
        p.setPen(QPen(QColor("#ffffff"), 2.2))
        p.drawLine(QPointF(px, y - 2.0), QPointF(px, y + h + 2.5))
        p.setPen(QPen(QColor("#9fe8ff"), 1.0))
        p.drawLine(QPointF(px, y - 1.0), QPointF(px, y + h + 2.0))

    def _label(self, p, rect, text, size=9):
        f = QFont(UI_FONT, size, QFont.Bold)
        f.setLetterSpacing(QFont.AbsoluteSpacing, 1.6)
        p.setFont(f)
        p.setPen(QColor("#7fa8c6"))
        p.drawText(rect, Qt.AlignLeft | Qt.AlignVCenter, text)

    def _value(self, p, rect, key, size):
        p.setFont(QFont(MONO_FONT, size, QFont.Bold))
        p.setPen(self.col[key] if self.raw[key] is not None else C_MUTED)
        p.drawText(rect, Qt.AlignRight | Qt.AlignVCenter, self.txt[key])

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        r = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        THM.card(p, r, self, 7.0)
        H = r.height()
        pad = 16.0
        L, R = r.left() + pad, r.right() - pad
        W = R - L
        # header
        hh = max(18.0, H * 0.11)
        self._label(p, QRectF(L, r.top() + 4, W, hh), "ENVIRONMENT", 10)
        p.setPen(QPen(QColor("#14354d"), 1.0))
        p.drawLine(QPointF(L + 120, r.top() + 4 + hh / 2), QPointF(R, r.top() + 4 + hh / 2))
        body_top = r.top() + 4 + hh
        body_h = r.bottom() - 8 - body_top
        row_h = body_h / 3.0
        # each row = label/value line on top, then the bold pointer (which hangs above its
        # tick-bar), then the slanted tick-bar, with a gap before the next row's label
        tick_h = max(8.0, min(16.0, row_h * 0.24))
        ptr_h = max(11.0, tick_h * 0.95) + 4.0          # pointer triangle height + clearance
        lab_h = max(15.0, min(24.0, row_h - tick_h - ptr_h - 6.0))

        def row_label_y(ri):
            return body_top + ri * row_h

        def row_tick_y(ri):
            return body_top + (ri + 1) * row_h - tick_h - 6.0

        # row 1: temperature full width
        y = row_label_y(0)
        self._label(p, QRectF(L, y, W * 0.5, lab_h), "EXTERNAL TEMP", 10)
        lw = QFontMetrics(QFont(UI_FONT, 10, QFont.Bold)).horizontalAdvance("EXTERNAL TEMP") + 26
        p.setFont(QFont(MONO_FONT, max(14, int(lab_h * 0.62)), QFont.Bold))
        # left-align the temperature value beside its label (Kindle's mission overlay covers the top-right)
        vr = QRectF(L + lw, y, W * 0.3, lab_h)
        p.setPen(self.col["ext_temp"] if self.raw["ext_temp"] is not None else C_MUTED)
        p.drawText(vr, Qt.AlignLeft | Qt.AlignVCenter, self.txt["ext_temp"])
        self._ticks(p, "ext_temp", L, row_tick_y(0), W - tick_h * 0.42, tick_h, 48)
        # rows 2 & 3: pressure | gravity, then ambient radiation full width
        cw = (W - 28.0) / 2.0
        cols = [(L, cw), (L + cw + 28.0, cw)]
        cells = [(1, 0, "pressure", cw), (1, 1, "gravity", cw), (2, 0, "radiation", W)]
        for ri, ci, key, wdt in cells:
            x, _ = cols[ci]
            y = row_label_y(ri)
            self._label(p, QRectF(x, y, wdt * 0.5, lab_h), self.GAUGES[key][0])
            vw = wdt * 0.6 if wdt < W else cw * 0.6
            self._value(p, QRectF(x + wdt - vw, y, vw, lab_h), key, max(12, int(lab_h * 0.55)))
            self._ticks(p, key, x, row_tick_y(ri), wdt - tick_h * 0.42, tick_h, 24 if wdt < W else 48)
        p.end()


class _EnvSlot:
    """Back-compat handle for the old per-value environment tiles (read-only view of EnvPanel)."""

    def __init__(self, panel, key):
        self.panel, self.key = panel, key

    @property
    def value(self):
        return self.panel.txt[self.key]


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
        THM.card(p, r, self, 7.0)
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
        THM.glow_text(p, r.adjusted(10, 18, -8, -4), Qt.AlignLeft | Qt.AlignVCenter, self.value)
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
        self.setFixedHeight(40)          # compact status strip (was 84)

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
        f = QFont(UI_FONT, 17, QFont.Black)
        f.setLetterSpacing(QFont.AbsoluteSpacing, 3.0)
        p.setFont(f)
        p.setPen(fg)
        p.drawText(r, Qt.AlignCenter, txt)
        if self.sub:
            p.setFont(QFont(MONO_FONT, 9, QFont.Bold))
            p.setPen(C_MUTED if self.state is None else fg)
            p.drawText(r.adjusted(0, 0, -18, 0), Qt.AlignRight | Qt.AlignVCenter, self.sub)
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
        title = QLabel(L("EMOTES"))
        title.setFocusPolicy(Qt.NoFocus)
        chat = QPushButton(L("nav.chat_toggle", "CHAT (F12)"))
        chat.setFocusPolicy(Qt.NoFocus)
        chat.setFixedSize(160, 46)
        chat.setToolTip("Toggle Star Citizen in-game chat (F12) so emotes type into chat")
        chat.clicked.connect(lambda: self.dash.extras_call("/api/chat-toggle", {}))
        close = QPushButton(L("CLOSE"))
        close.setFocusPolicy(Qt.NoFocus)
        close.setFixedSize(150, 46)
        close.clicked.connect(self.hide)
        head.addWidget(title, 1)
        head.addWidget(chat, 0)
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


def M_has_vehicle(M) -> bool:
    return any(k.startswith(dm.V) for k in M.S)


class QrfHazardBtn(QPushButton):
    """QRF / MAYDAY panic button: red & white diagonal hazard stripes around a dark-red centre label badge.
    mode: idle | armed (amber) | sending | sent (green) | failed. Painted with QPainter only."""

    REST = "HOLD FOR QRF / MAYDAY"
    MINI = "MAYDAY SENT \u00b7 TAP TO OPEN"
    HOLD_MS = 1500
    holdDone = Signal()
    tapped = Signal()          # NB-76c: released before 1.5 s (only acted on while the strip is minimized)
    TAP_MAX_S = 0.6

    def __init__(self, parent=None):
        super().__init__(self.REST, parent)
        self.setFocusPolicy(Qt.NoFocus)
        self.setCursor(Qt.PointingHandCursor)
        self.setAttribute(Qt.WA_AcceptTouchEvents, True)
        self._mode = "idle"
        self.progress = 0.0
        self._holding = False
        self._touch = False
        self._hold_t0 = 0.0
        self._hold_timer = QTimer(self)
        self._hold_timer.setInterval(30)
        self._hold_timer.timeout.connect(self._hold_tick)
        self.pressed.connect(self.update)

    def _busy(self):
        return self._mode in ("sending", "sent", "failed")

    def reset_hold(self):
        self._holding = False
        self._hold_timer.stop()
        self.progress = 0.0
        self.update()

    def _begin_hold(self):
        if self._holding or self._busy():
            return
        self._holding = True
        self._hold_t0 = time.monotonic()
        self.progress = 0.0
        self.setText(L("HOLDING..."))
        self.set_mode("holding")
        self._hold_timer.start()

    def _hold_tick(self):
        if not self._holding:
            return
        self.progress = min(1.0, (time.monotonic() - self._hold_t0) * 1000.0 / self.HOLD_MS)
        if self.progress >= 1.0:
            self._holding = False
            self._hold_timer.stop()
            self.progress = 1.0
            self.update()
            self.holdDone.emit()
            return
        self.update()

    def _cancel_hold(self, tap_ok=False):
        if not self._holding:
            return
        is_tap = tap_ok and (time.monotonic() - self._hold_t0) <= self.TAP_MAX_S
        self.reset_hold()
        if getattr(self, "_mode_rest", "idle") == "mini":
            self.setText(self.MINI)
            self.set_mode("mini")
        else:
            self.setText(FP.FOOT_MAYDAY if getattr(self, "foot", False) else self.REST)
            self.set_mode("idle")
        if is_tap:
            self.tapped.emit()

    # ---- mouse
    def mousePressEvent(self, e):
        if self._touch:
            e.accept()
            return
        if e.button() == Qt.LeftButton:
            self._begin_hold()
        e.accept()

    def mouseMoveEvent(self, e):
        if self._holding and not self._touch and not self.rect().contains(e.position().toPoint()):
            self._cancel_hold()
        e.accept()

    def mouseReleaseEvent(self, e):
        if self._touch:
            e.accept()
            return
        self._cancel_hold(tap_ok=True)   # released before 1.5 s: nothing sent (tap only reopens a minimized strip)
        e.accept()

    def _clear_touch(self):
        self._touch = False

    # ---- raw touch (touchscreens that do not synthesize mouse events)
    def event(self, e):
        t = e.type()
        if t in (QEvent.Type.TouchBegin, QEvent.Type.TouchUpdate, QEvent.Type.TouchEnd, QEvent.Type.TouchCancel):
            if t == QEvent.Type.TouchBegin:
                self._touch = True
                self._begin_hold()
            elif t == QEvent.Type.TouchUpdate:
                pts = e.points()
                if self._holding and pts and not self.rect().adjusted(-12, -12, 12, 12).contains(pts[0].position().toPoint()):
                    self._cancel_hold()
            elif t == QEvent.Type.TouchEnd:
                self._cancel_hold(tap_ok=True)
            else:
                self._cancel_hold()      # cancelled
                QTimer.singleShot(150, self._clear_touch)
            e.accept()
            return True
        return super().event(e)

    def setText(self, text):
        super().setText(L(text))
        self.update()

    def set_mode(self, mode):
        if mode in ("idle", "mini"):
            self._mode_rest = mode
        if mode != self._mode:
            self._mode = mode
            self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        r = QRectF(self.rect()).adjusted(1.5, 1.5, -1.5, -1.5)
        if r.width() < 8 or r.height() < 8:
            p.end()
            return
        path = chamfer_path(r, 8.0)
        mode = self._mode
        if mode in ("idle", "mini") and self.progress <= 0.0:
            # at rest: dark button with a thin red outline (stripes appear only while held / armed)
            p.fillPath(path, QColor("#2a1c04") if mode == "mini" else QColor("#14070b"))
            p.setPen(QPen(QColor("#ffb62e") if mode == "mini" else QColor("#d4283f"), 1.4))
            p.setBrush(Qt.NoBrush)
            p.drawPath(path)
            f = QFont(self.font())
            f.setBold(True)
            f.setPixelSize(max(14, min(22, int(r.height() * 0.42))))
            f.setLetterSpacing(QFont.AbsoluteSpacing, 1.5)
            p.setFont(f)
            p.setPen(QColor("#ffd98a") if mode == "mini" else QColor("#ff8d9a"))
            p.drawText(r, Qt.AlignCenter, self.text())
            p.end()
            return
        dark, light, border = QColor("#c8102e"), QColor("#f4f4f4"), QColor("#ff5a6e")
        badge_bg, badge_fg = QColor(38, 4, 10, 240), QColor("#ffffff")
        if mode in ("armed", "holding"):
            dark, light, border = QColor("#d98a00"), QColor("#fff1c2"), QColor("#ffb62e")
            badge_bg, badge_fg = QColor(58, 36, 4, 242), QColor("#fff3d6")
        elif mode == "sent":
            dark, light, border = QColor("#0f7a3c"), QColor("#d8ffe9"), QColor("#3dff9a")
            badge_bg, badge_fg = QColor(6, 44, 24, 242), QColor("#d8ffe9")
        p.save()
        p.setClipPath(path)
        p.fillRect(r, dark)
        step, h = 13.0, r.height() + 4
        p.setPen(Qt.NoPen)
        p.setBrush(light)
        x = r.left() - h - step * 2
        while x < r.right() + step * 2:
            # -45 degree bands: top edge shifted right by the button height
            p.drawPolygon(QPolygonF([QPointF(x, r.bottom() + 2), QPointF(x + step, r.bottom() + 2),
                                     QPointF(x + step + h, r.top() - 2), QPointF(x + h, r.top() - 2)]))
            x += step * 2
        if self.progress > 0.0:
            fw = r.width() * min(1.0, self.progress)
            fill = QRectF(r.left(), r.top(), fw, r.height())
            g = QLinearGradient(fill.topLeft(), fill.bottomLeft())
            g.setColorAt(0.0, QColor(255, 236, 150, 120))
            g.setColorAt(0.5, QColor(255, 200, 70, 175))
            g.setColorAt(1.0, QColor(255, 150, 30, 130))
            p.fillRect(fill, g)
            ex = fill.right()
            glow = QLinearGradient(ex - 18, 0, ex + 2, 0)
            glow.setColorAt(0.0, QColor(255, 250, 210, 0))
            glow.setColorAt(1.0, QColor(255, 250, 210, 220))
            p.fillRect(QRectF(ex - 18, r.top(), 20, r.height()), glow)
            p.setPen(QPen(QColor("#fffbe0"), 3.0))
            p.drawLine(QPointF(ex, r.top()), QPointF(ex, r.bottom()))
        fm_txt = self.text()
        f = QFont(self.font())
        f.setBold(True)
        f.setPixelSize(max(15, min(24, int(r.height() * 0.40))))
        p.setFont(f)
        tw = QFontMetrics(f).horizontalAdvance(fm_txt)
        bw = min(r.width() - 28, max(tw + 44, r.width() * 0.46))
        bh = r.height() * 0.70
        badge = QRectF(r.center().x() - bw / 2, r.center().y() - bh / 2, bw, bh)
        p.setPen(QPen(QColor(255, 255, 255, 150), 1.4))
        p.setBrush(badge_bg)
        p.drawRoundedRect(badge, 5, 5)
        p.setPen(badge_fg)
        p.drawText(badge, Qt.AlignCenter, fm_txt)
        p.restore()
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(border, 2.0))
        p.drawPath(path)
        p.end()


class TxMissionOverlay(QWidget):
    """Floating tracked-mission HUD card (right edge, upper-mid). Auto-hidden when no contract is tracked;
    tap the header / x to tuck it into a tiny MISSION tab on the right edge, tap the tab to expand again.
    Painted, translucent dark glass, child of the main window so it never takes layout space."""

    W, H, TAB_W, TAB_H = 330, 118, 26, 118

    def __init__(self, parent):
        super().__init__(parent)
        self.ct = None
        self.collapsed = False
        self.setAttribute(Qt.WA_TranslucentBackground, True) if hasattr(Qt, "WA_TranslucentBackground") else None
        self.setCursor(Qt.PointingHandCursor)
        self.hide()

    def set_contract(self, ct):
        self.ct = ct or None
        if not self.ct:
            if self.isVisible():
                self.hide()
            return
        self.place()
        if not self.isVisible():
            self.show()
        self.raise_()
        self.update()

    def place(self):
        pw = self.parentWidget()
        if pw is None:
            return
        w = self.TAB_W if self.collapsed else self.W
        h = self.TAB_H if self.collapsed else self.H
        x = pw.width() - w - (0 if self.collapsed else 12)
        y = int(pw.height() * 0.21)
        g = (x, y, w, h)
        if (self.x(), self.y(), self.width(), self.height()) != g:
            self.setGeometry(*g)

    def mousePressEvent(self, e):
        if self.collapsed:
            self.collapsed = False
        else:
            # header row (top 30 px) or the x button toggles collapse
            if e.position().y() <= 32:
                self.collapsed = True
        self.place()
        self.update()
        e.accept()

    def paintEvent(self, e):
        ct = self.ct
        if not ct:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        w, h = self.width(), self.height()
        glass = QColor(4, 14, 24, 215)
        if self.collapsed:
            p.setPen(QPen(QColor("#2f8fb3"), 1.2))
            p.setBrush(glass)
            p.drawRoundedRect(QRectF(0.5, 0.5, w - 1, h - 1), 5, 5)
            p.setPen(C_CYAN)
            p.setFont(QFont(MONO_FONT, 8, QFont.Bold))
            p.save()
            p.translate(w / 2 + 4, h - 10)
            p.rotate(-90)
            p.drawText(QRectF(0, -8, h - 20, 16), Qt.AlignCenter, L("MISSION"))
            p.restore()
            p.setFont(QFont(MONO_FONT, 9, QFont.Bold))
            p.drawText(QRectF(0, 4, w - 2, 16), Qt.AlignCenter, "\u25c2")
            p.end()
            return
        p.setPen(QPen(QColor(63, 216, 255, 170), 1.2))
        p.setBrush(glass)
        p.drawRoundedRect(QRectF(0.5, 0.5, w - 1, h - 1), 7, 7)
        p.fillRect(QRectF(1, 1, 4, h - 2), C_CYAN)
        # header: MISSION · giver/title, progress pill, timer, collapse x
        head = ct.get("giver") or ct.get("title") or ""
        p.setFont(QFont(MONO_FONT, 9, QFont.Bold))
        p.setPen(C_CYAN)
        title = L("MISSION") + (" \u00b7 " + head.upper() if head else "")
        p.drawText(QRectF(14, 6, w - 150, 22), Qt.AlignLeft | Qt.AlignVCenter,
                   p.fontMetrics().elidedText(title, Qt.ElideRight, int(w - 150)))
        rx = w - 30
        p.setPen(QPen(QColor("#5f8aa8"), 1.4))
        p.drawLine(QPointF(rx - 5, 12), QPointF(rx + 5, 22))
        p.drawLine(QPointF(rx + 5, 12), QPointF(rx - 5, 22))
        timer = dm.tx_countdown(ct.get("ends_at_ms") or 0)
        if timer:
            p.setFont(QFont(MONO_FONT, 10, QFont.Bold))
            p.setPen(C_AMBER if timer.startswith("00:") or timer == "00:00" else C_TEXT)
            p.drawText(QRectF(rx - 92, 6, 72, 22), Qt.AlignRight | Qt.AlignVCenter, timer)
            rx -= 96
        if ct.get("total"):
            pr = QRectF(rx - 52, 8, 40, 18)
            p.setPen(QPen(QColor("#2f8fb3"), 1.0))
            p.setBrush(QColor("#07202e"))
            p.drawRoundedRect(pr, 4, 4)
            p.setFont(QFont(MONO_FONT, 9, QFont.Bold))
            p.setPen(C_TEXT)
            p.drawText(pr, Qt.AlignCenter, f"{ct.get('done', 0)}/{ct.get('total')}")
        p.setPen(QPen(QColor(42, 85, 115, 200), 1.0))
        p.drawLine(QPointF(14, 31), QPointF(w - 12, 31))
        # title (small) + objective
        y = 36
        if ct.get("title") and ct.get("giver"):
            p.setFont(QFont(UI_FONT, 9, QFont.Bold))
            p.setPen(QColor("#9fc6e6"))
            p.drawText(QRectF(14, y, w - 26, 18), Qt.AlignLeft | Qt.AlignVCenter,
                       p.fontMetrics().elidedText(ct["title"], Qt.ElideRight, int(w - 26)))
            y += 19
        p.setFont(QFont(UI_FONT, 11, QFont.Bold))
        p.setPen(C_TEXT)
        obj = ct.get("objective") or ct.get("title") or ""
        p.drawText(QRectF(14, y, w - 26, h - y - 8), Qt.AlignLeft | Qt.AlignTop | Qt.TextWordWrap,
                   "\u25b8 " + obj if obj else "")
        p.end()


class SessionPanel(QFrame):
    """SESSION · REP & BP modal: session aUEC delta, contracts completed, blueprints and rep events."""

    def __init__(self, dash):
        super().__init__(dash)
        self.dash = dash
        self.setObjectName("sessionPanel")
        self.setStyleSheet("#sessionPanel{background:#06121f;border:2px solid #2f8fb3;}")
        v = QVBoxLayout(self)
        v.setContentsMargins(14, 10, 14, 12)
        v.setSpacing(8)
        h = QHBoxLayout()
        self.title = lab(L("SESSION · REP & BP"), "h3")
        h.addWidget(self.title, 0)
        h.addStretch(1)
        self.resetBtn = Btn(L("RESET"), cut=5.0)
        self.resetBtn.setFixedSize(90, 34)
        self.resetBtn.clicked.connect(self.reset)
        self.closeBtn = Btn(L("CLOSE"), cut=5.0)
        self.closeBtn.setFixedSize(90, 34)
        self.closeBtn.clicked.connect(self.hide)
        h.addWidget(self.resetBtn, 0)
        h.addWidget(self.closeBtn, 0)
        v.addLayout(h)
        self.summary = lab("", "tstrip")
        self.summary.setTextFormat(Qt.RichText)
        self.summary.setStyleSheet("font-size:18px;font-weight:900;padding:6px;")
        v.addWidget(self.summary, 0)
        self.body = QLabel("")
        self.body.setTextFormat(Qt.RichText)
        self.body.setWordWrap(True)
        self.body.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        self.body.setStyleSheet("font-size:13px;color:#dff6ff;")
        sa = QScrollArea()
        sa.setWidgetResizable(True)
        sa.setWidget(self.body)
        sa.setStyleSheet("QScrollArea{background:transparent;border:0;} QScrollArea > QWidget > QWidget{background:transparent;}")
        v.addWidget(sa, 1)
        self.hide()

    def place(self):
        pw = self.parentWidget()
        w, h = min(760, pw.width() - 40), min(520, pw.height() - 70)
        self.setGeometry((pw.width() - w) // 2, 52, w, h)

    def toggle(self):
        if self.isVisible():
            self.hide()
            return
        self.place()
        self.show()
        self.raise_()
        self.refresh()
        self.dash.extras_call("/api/session", done=self._got)

    def _got(self, res):
        if isinstance(res, dict) and isinstance(res.get("session"), dict):
            self.dash.session = res["session"]
        self.refresh()

    def reset(self):
        self.dash.extras_call("/api/session/reset", {}, done=self._got)

    @staticmethod
    def _esc(t):
        return str(t or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

    @staticmethod
    def _hm(ts):
        try:
            return time.strftime("%H:%M", time.localtime(float(ts or 0)))
        except Exception:
            return ""

    def refresh(self):
        ss = getattr(self.dash, "session", None) or {}
        d = float(ss.get("uec_delta") or 0)
        self.summary.setText(
            f"<span style='color:#ffd27a'>{self._esc(L('SESSION aUEC'))} {'+' if d >= 0 else '−'}{abs(int(d)):,} aUEC</span>"
            f" &nbsp;·&nbsp; <span style='color:#2de88a'>{self._esc(L('CONTRACTS'))} {int(ss.get('contracts_done') or 0)}</span>"
            f" &nbsp;·&nbsp; <span style='color:#28e0ff'>{self._esc(L('BLUEPRINTS'))} {len(ss.get('blueprints') or [])}</span>")
        rows = [f"<div style='color:#28e0ff;font-weight:900'>{self._esc(L('BLUEPRINTS'))} ([BP])</div>"]
        bps = ss.get("blueprints") or []
        rows += [f"<div><span style='color:#5d84a6'>{self._hm(b.get('ts_unix'))}</span> &nbsp;{self._esc(b.get('text'))}</div>"
                 for b in bps] or [f"<div style='color:#5d84a6'>{self._esc(L('None yet'))}</div>"]
        rows.append(f"<br><div style='color:#2de88a;font-weight:900'>{self._esc(L('CONTRACTS / REP'))}</div>")
        reps = ss.get("rep_events") or []
        rows += [f"<div><span style='color:#5d84a6'>{self._hm(b.get('ts_unix'))}</span> &nbsp;{self._esc(b.get('text'))}</div>"
                 for b in reps] or [f"<div style='color:#5d84a6'>{self._esc(L('None yet'))}</div>"]
        self.body.setText("".join(rows))


class CombatLogPanel(QFrame):
    """COMBAT LOG card fed by the read-only Game.log watcher (bridge 'combat' snapshots)."""

    # Wider, stable width (the size the card grows to when combat entries / notices are showing).
    STABLE_MIN_WIDTH = 726

    KIND = {"kill": ("KILL", "#2de88a"), "death": ("DEATH", "#ff3b4e"), "ship_kill": ("SHIP", "#ffaa22"),
            "ship_loss": ("SHIP", "#ff8a3b"), "nearby": ("NEAR", "#5d84a6"),
            "missile_lock": ("LOCK", "#ffb62e"), "shield_hit": ("HIT", "#ffb62e"),
            "hull_hit": ("HIT", "#ffb62e"), "injury": ("HIT", "#ffb62e"),
            "interdicted": ("SNARE", "#ff5a3b"), "breach": ("BREACH", "#ff2a3c")}

    def __init__(self, on_clear=None, rows: int = 6, compact: bool = False, parent=None, on_sync=None):
        super().__init__(parent)
        self.setObjectName("combatlog")
        self.setStyleSheet("#combatlog{background:transparent;border:none;}")
        self.rows = rows
        v = QVBoxLayout(self)
        v.setContentsMargins(8, 3, 8, 4)
        v.setSpacing(2)
        h = QHBoxLayout()
        h.setSpacing(6)
        self.title = lab("COMBAT LOG", "h3")
        h.addWidget(self.title, 0)
        self.stats = lab("", "combatstats")
        self.stats.setTextFormat(Qt.RichText)
        self.stats.setStyleSheet("font-size:12px;font-weight:800;padding:0 4px;")
        h.addWidget(self.stats, 0)
        h.addStretch(1)
        # NB-42: manual SYNC (re-read Game.log now) beside a larger, easy-to-tap CLR on the right of the header
        self.sync = Btn("SYNC", cut=4.0)
        self.sync.setObjectName("combatsync")
        self.sync.setFixedSize(62, 30)
        self.sync.setStyleSheet("#combatsync{font-size:12px;font-weight:800;color:#7fe6ff;}"
                                "#combatsync[synced='1']{color:#2de88a;}")
        self.sync.setToolTip("SYNC: read Game.log now and refresh the combat log")
        self.sync.setFocusPolicy(Qt.NoFocus)
        if on_sync:
            self.sync.clicked.connect(lambda _=False: on_sync())
        h.addWidget(self.sync, 0)
        self.clr = Btn("CLR", cut=4.0)
        self.clr.setObjectName("combatclr")
        self.clr.setFixedSize(58, 30)
        self.clr.setStyleSheet("#combatclr{font-size:13px;font-weight:800;}")
        self.clr.setToolTip("Clear the combat log and session counters")
        self.clr.setFocusPolicy(Qt.NoFocus)
        if on_clear:
            self.clr.clicked.connect(lambda _=False: on_clear())
        h.addWidget(self.clr, 0)
        v.addLayout(h)
        self.body = QLabel("")
        self.body.setTextFormat(Qt.RichText)
        self.body.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        self.body.setWordWrap(False)
        self.body.setStyleSheet(f"font-family:{MONO_FONT};font-size:{24 if compact else 26}px;color:#dff6ff;")
        self.body.setFocusPolicy(Qt.NoFocus)
        # Keep the COMBAT LOG at one stable width: dynamic text (entries, HOT GRID / status notices, stats)
        # must never widen or shrink the panel or squeeze the neighbouring shield / fuel columns.
        for _dyn in (self.body, self.stats):
            _dyn.setSizePolicy(QSizePolicy.Ignored, _dyn.sizePolicy().verticalPolicy())
            _dyn.setMinimumWidth(0)
        self.setMinimumWidth(self.STABLE_MIN_WIDTH)
        v.addWidget(self.body, 1)
        self.snap = None
        self.set_combat(None)

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        THM.card(p, QRectF(self.rect()).adjusted(1, 1, -1, -1), self, 7.0)
        p.end()
        super().paintEvent(e)

    def flash_synced(self, ok: bool = True):
        self.sync.setText("SYNCED" if ok else "SYNC?")
        self.sync.setProperty("synced", "1" if ok else "0")
        self.sync.style().unpolish(self.sync)
        self.sync.style().polish(self.sync)
        QTimer.singleShot(1200, self._unsync)

    def _unsync(self):
        try:
            self.sync.setText("SYNC")
            self.sync.setProperty("synced", "0")
            self.sync.style().unpolish(self.sync)
            self.sync.style().polish(self.sync)
        except RuntimeError:
            pass

    @staticmethod
    def _esc(t) -> str:
        return (str(t or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))

    def set_combat(self, snap):
        self.snap = snap if isinstance(snap, dict) else None
        s = (self.snap or {}).get("stats") or {}
        self.stats.setText(
            f"<span style='color:#2de88a'>{L('PVP')} {int(s.get('kills_pvp') or 0)}</span> · "
            f"<span style='color:#28e0ff'>{L('NPC')} {int(s.get('kills_npc') or 0)}</span> · "
            f"<span style='color:#ff3b4e'>{L('D')} {int(s.get('deaths') or 0)}</span> · "
            f"<span style='color:#ffaa22'>{L('SHIPS')} {int(s.get('ships_destroyed') or 0)}</span>")
        _MAJOR = {"kill", "death", "ship_kill", "ship_loss", "nearby", "interdicted", "breach"}
        evs = [e for e in ((self.snap or {}).get("events") or []) if e.get("kind") in _MAJOR]
        if not evs:
            msg = L("No combat events yet") if (self.snap or {}).get("log_found") else L("Waiting for Game.log")
            self.body.setText(f"<span style='color:#5d84a6'>{self._esc(msg)}</span>")
            return
        out = []
        me = (self.snap or {}).get("player") or ""
        for e in evs[:self.rows]:
            tag, col = self.KIND.get(e.get("kind"), ("NEAR", "#5d84a6"))
            kind = e.get("kind")
            tele = e.get("type") == "telemetry" or kind in ("missile_lock", "shield_hit", "hull_hit", "injury")
            killer = e.get("killer_display") or e.get("killer") or ""
            victim = e.get("victim_display") or e.get("victim") or ""
            ship = e.get("vehicle") or ""
            if kind == "interdicted":
                txt = L("INTERDICTED")
            elif tele:
                txt = e.get("summary") or str(kind or "").replace("_", " ").upper()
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
            out.append(f"<span style='color:{col};font-weight:800'>{self._esc(L(tag))}</span> "
                       f"<span style='color:#dff6ff'>{self._esc(txt)}</span> "
                       f"<span style='color:#5d84a6'>· {hhmm}</span>")
        hg = (self.snap or {}).get("hot_grid") or {}
        head = ""
        if hg.get("active"):
            head = (f"<span style='color:#ff8a2a;font-weight:900'>🔥 {self._esc(L('HOT GRID'))} · "
                    f"{int(hg.get('count') or 0)} {self._esc(L('PVP'))}</span><br>")
        self.body.setText("<div style='line-height:125%'>" + head + "<br>".join(out) + "</div>")


def short_status(text, level=None) -> str:
    """Short top-bar status label: LIVE when live, DEMO / REPLAY for those modes, otherwise a short upper-case level."""
    t = str(text or "").strip()
    lv = str(level or "").lower()
    if t.upper().startswith("REPLAY"):
        return "REPLAY"
    if "demo" in t.lower():
        return "DEMO"
    if lv == "live" or t.lower().startswith("live"):
        return "LIVE"
    if lv in ("connecting", "starting") or not t:
        return "CONNECTING" if (lv or t) else ""
    if lv == "searching":
        return "NO GAME"
    if lv == "warn":
        return "RECONNECTING"
    if lv == "error":
        return "ERROR"
    return t.upper()[:14]


class BfsBoard(QWidget):
    """Blue-Force Squadron board: live wingman rows (callsign + ship, range + relative bearing,
    shields / hull bars, status badge). No comms buttons - pilots stay on sticks + Discord voice."""

    COLS = {"bg": "#06111e", "line": "#153a54", "text": "#dff6ff", "muted": "#7fa8c6",
            "cyan": "#28e0ff", "green": "#2de88a", "amber": "#ffaa22", "red": "#ff3b4e"}

    COLLAPSED_H = 34

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("bfsBoard")
        self.collapsed = False
        self.rows = []
        self.summary = {"separated": False, "threshold_km": 1.35}
        self.alarm_enabled = True
        self.flash_on = True
        self.setMinimumHeight(120)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

    def set_rows(self, summary: dict, alarm_enabled: bool = True):
        self.summary = summary or {}
        self.rows = list((summary or {}).get("rows") or [])
        self.alarm_enabled = bool(alarm_enabled)
        self.update()

    @staticmethod
    def _bar(p, r, pct, base):
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#0a2033"))
        p.drawRoundedRect(r, 2, 2)
        if pct is None:
            return
        f = max(0.0, min(1.0, float(pct) / 100.0))
        col = QColor(base) if pct > 50 else (QColor("#ffaa22") if pct > 25 else QColor("#ff3b4e"))
        p.setBrush(col)
        p.drawRoundedRect(QRectF(r.left(), r.top(), r.width() * f, r.height()), 2, 2)

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        W, H = float(self.width()), float(self.height())
        C = self.COLS
        outer = QRectF(0, 0, W, H)
        sep = bool(self.summary.get("separated"))
        p.fillPath(chamfer_path(outer.adjusted(0.5, 0.5, -0.5, -0.5), 7.0), QColor(C["bg"]))
        p.setPen(QPen(QColor(C["amber"] if sep else C["line"]), 1.6 if sep else 1.1))
        p.setBrush(Qt.NoBrush)
        p.drawPath(chamfer_path(outer.adjusted(0.5, 0.5, -0.5, -0.5), 7.0))
        thr = float(self.summary.get("threshold_km") or 1.35)
        if not self.rows and H <= self.COLLAPSED_H + 6:
            # collapsed single line: title · empty note · alarm setting
            p.setFont(QFont(UI_FONT, 10, QFont.Bold))
            p.setPen(QColor(C["cyan"]))
            title = L("BLUE-FORCE SQUADRON") + "  ·  0"
            tw = QFontMetrics(p.font()).horizontalAdvance(title)
            p.drawText(QRectF(10, 0, tw + 4, H), Qt.AlignLeft | Qt.AlignVCenter, title)
            p.setFont(QFont(MONO_FONT, 9, QFont.Bold))
            p.setPen(QColor(C["muted"]))
            right = f"{L('SEP ALARM')} {thr:.2f} km" if self.alarm_enabled else L("SEP ALARM OFF")
            rw = QFontMetrics(p.font()).horizontalAdvance(right)
            p.drawText(QRectF(W - rw - 12, 0, rw + 2, H), Qt.AlignRight | Qt.AlignVCenter, right)
            p.setFont(QFont(UI_FONT, 10, QFont.Bold))
            p.drawText(QRectF(tw + 24, 0, max(10.0, W - tw - rw - 48), H), Qt.AlignCenter,
                       L("No wingmen on the Org Relay"))
            p.end()
            return
        hh = 26.0
        p.setFont(QFont(UI_FONT, 10, QFont.Bold))
        p.setPen(QColor(C["cyan"]))
        p.drawText(QRectF(10, 2, W * 0.55, hh), Qt.AlignLeft | Qt.AlignVCenter,
                   L("BLUE-FORCE SQUADRON") + f"  ·  {len(self.rows)}")
        p.setFont(QFont(MONO_FONT, 10, QFont.Bold))
        if sep:
            p.setPen(QColor(C["red"] if self.flash_on else C["amber"]))
            right = f"⚠ {L('SEP')} > {thr:.2f} km" + ("" if self.alarm_enabled else f"  ({L('MUTED')})")
        else:
            p.setPen(QColor(C["muted"]))
            right = f"{L('SEP ALARM')} {thr:.2f} km" if self.alarm_enabled else L("SEP ALARM OFF")
        p.drawText(QRectF(W * 0.4, 2, W * 0.6 - 10, hh), Qt.AlignRight | Qt.AlignVCenter, right)
        p.setPen(QPen(QColor("#13334b"), 1.0))
        p.drawLine(QPointF(8, hh + 2), QPointF(W - 8, hh + 2))
        top = hh + 6
        if not self.rows:
            p.setFont(QFont(UI_FONT, 11, QFont.Bold))
            p.setPen(QColor(C["muted"]))
            p.drawText(QRectF(10, top, W - 20, H - top - 6), Qt.AlignCenter,
                       L("No wingmen on the Org Relay"))
            p.end()
            return
        n = len(self.rows)
        rh = min(58.0, (H - top - 6) / n)
        for i, row in enumerate(self.rows):
            rr = QRectF(8, top + i * rh, W - 16, rh - 4)
            rsep = bool(row.get("separated"))
            down = bool(row.get("downed"))
            bg = QColor("#2a1c05") if rsep else QColor("#071726")
            p.setPen(QPen(QColor(C["amber"] if rsep else "#123049"), 1.2))
            p.setBrush(bg)
            p.drawRoundedRect(rr, 4, 4)
            # callsign + ship
            p.setFont(QFont(UI_FONT, 12, QFont.Bold))
            p.setPen(QColor(C["muted"] if down else C["text"]))
            cs = str(row.get("callsign") or "Pilot")
            p.drawText(QRectF(rr.left() + 8, rr.top() + 1, rr.width() * 0.30, rr.height() * 0.55),
                       Qt.AlignLeft | Qt.AlignVCenter, cs)
            p.setFont(QFont(UI_FONT, 9, QFont.Bold))
            p.setPen(QColor(C["muted"]))
            p.drawText(QRectF(rr.left() + 8, rr.top() + rr.height() * 0.5, rr.width() * 0.30, rr.height() * 0.48),
                       Qt.AlignLeft | Qt.AlignVCenter, str(row.get("ship") or ""))
            # range + relative bearing
            p.setFont(QFont(MONO_FONT, 13, QFont.Bold))
            p.setPen(QColor(C["red"] if rsep and self.flash_on else (C["amber"] if rsep else C["cyan"])))
            rt = str(row.get("range_text") or "—")
            if rsep:
                rt = "⚠ " + rt
            p.drawText(QRectF(rr.left() + rr.width() * 0.30, rr.top(), rr.width() * 0.27, rr.height()),
                       Qt.AlignLeft | Qt.AlignVCenter, rt)
            # shields / hull bars
            bx = rr.left() + rr.width() * 0.58
            bw = rr.width() * 0.25
            for j, (key, base, tag) in enumerate((("shields_pct", "#28e0ff", "SHD"), ("hull_pct", "#2de88a", "HULL"))):
                y = rr.top() + rr.height() * (0.22 + 0.36 * j)
                p.setFont(QFont(UI_FONT, 8, QFont.Bold))
                p.setPen(QColor(C["muted"]))
                p.drawText(QRectF(bx, y - 6, 30, 14), Qt.AlignLeft | Qt.AlignVCenter, tag)
                val = row.get(key)
                self._bar(p, QRectF(bx + 30, y - 3, bw - 70, 7), val, base)
                p.setFont(QFont(MONO_FONT, 8, QFont.Bold))
                p.setPen(QColor(C["text"]))
                p.drawText(QRectF(bx + bw - 38, y - 7, 36, 15), Qt.AlignRight | Qt.AlignVCenter,
                           "—" if val is None else f"{int(round(float(val)))}%")
            # status badge
            kind = row.get("badge_kind") or "mode"
            badge = str(row.get("badge") or "—")
            bcol = {"locked": C["red"], "critical": C["amber"], "down": "#8a9bb0", "mode": C["green"]}.get(kind, C["green"])
            if kind in ("locked", "critical") and not self.flash_on:
                bcol = C["muted"]
            br = QRectF(rr.right() - rr.width() * 0.14, rr.top() + rr.height() * 0.2, rr.width() * 0.13, rr.height() * 0.6)
            bc = QColor(bcol)
            fill = QColor(bc)
            fill.setAlpha(50)
            p.setBrush(fill)
            p.setPen(QPen(bc, 1.2))
            p.drawRoundedRect(br, 3, 3)
            p.setFont(QFont(UI_FONT, 10, QFont.Bold))
            p.setPen(bc)
            p.drawText(br, Qt.AlignCenter, L(badge) if badge in ("LOCKED", "CRITICAL", "DOWN") else badge)
        p.end()


class NativeDash(QWidget):
    def closeEvent(self, ev):
        # the window X ends the whole Dash, not just this window
        if getattr(self, "overlays", None) is not None:
            try:
                self.overlays.close_all()
            except Exception:
                pass
        self.quit_all()
        super().closeEvent(ev)

    def __init__(self, client: BridgeClient | None, geom=(0, 1440, 2560, 720), topmost=True, probe=False):
        if i18n is not None:
            i18n.set_language(_i18n_saved_pref())
        super().__init__(None)
        self.client, self.geom, self.topmost = client, geom, topmost
        self.m = dm.Model()
        self.prefs = load_prefs()
        THM.init_from_prefs(self.prefs)
        self._theme_choice = THM.normalize_choice((self.prefs or {}).get("theme")) if not os.environ.get("APEX_DASH_THEME") \
            else THM.NAME
        self._theme_fallback = THM.normalize_fallback((self.prefs or {}).get("auto_fallback"))
        self._theme_ship = None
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
        import demo_sim
        self._demo_sim = demo_sim
        self.auto_view = demo_sim.AutoView()
        import auto_mining_tab as amt
        self._amt_mod = amt
        self.auto_mining = amt.AutoMiningTab()
        self._amt_loco = None
        self.demo: dict = {}
        self.overlays = None
        if ov is not None and not probe:
            try:
                self.overlays = ov.OverlayManager(ov.LAYOUT_FILE, self)
                self.overlays.dash = self
                _saved_op = load_prefs().get("overlay_opacity")
                if _saved_op is not None:
                    self.overlays.set_opacity(_saved_op)
                self.overlays.restore_enabled()
                app_ = QApplication.instance()
                if app_ is not None:
                    app_.aboutToQuit.connect(self.overlays.close_all)
            except Exception as ex:
                log(f"overlays unavailable: {ex}")
                self.overlays = None
        self.guide = SetupGuideDialog(self)
        self._last_loco = None
        self._mining_since = None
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
            if hasattr(client, "start"):
                client.start()
        self.probe = bool(probe)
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
        # Edge themes: one shared low-fps fx timer + a < 1 s staggered boot fade-in (no-ops in "classic")
        self._fx = THM.FxTicker(self)
        QTimer.singleShot(0, self._fx_boot)

    def _fx_boot(self):
        try:
            THM.boot(self, [w for w in self.findChildren(QWidget)
                          if isinstance(w, (MfdPanel, BottomCards, StatTile)) or w.objectName() == "miniNav"])
        except Exception as ex:
            log(f"boot fx: {ex}")

    def paintEvent(self, e):
        if THM.on():
            p = QPainter(self)
            THM.fill_bg(p, self.rect(), self, C_BG)
            p.end()
        else:
            super().paintEvent(e)

    # ------------------------------------------------------------------ build
    def _build(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(8, 5, 8, 6)
        root.setSpacing(5)

        # ---- Top MFD Header Strip
        self.hdrw = MfdPanel(cut=7.0)
        self.hdrw._fx_header = True
        THM.register(self.hdrw, "header")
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
        for mk in ("FLIGHT", "MINING", "FPS", "NAV"):
            b = Btn(mk, cut=5.0)
            b.setObjectName("modeBtn")
            b.setFixedSize(72, 30)
            b.clicked.connect(lambda _=False, k=mk: self.set_view_mode(k))
            self.modeSel[mk] = b
            msl.addWidget(b)
        self.autoPill = lab("AUTO", "tstrip")
        self.autoPill.setAlignment(Qt.AlignCenter)
        self.autoPill.setFixedSize(52, 30)
        self.autoPill.setStyleSheet("color:#b8f6ff;border:1px solid #2f8fb3;background:#07202e;font-weight:900;")
        self.autoPill.setToolTip("Auto-view is on: views switch with flight state")
        self.autoPill.hide()
        msl.addWidget(self.autoPill)
        self.statusl = lab("connecting…", "status")
        self.vgBtn = Btn("VG POI", cut=5.0)
        self.vgBtn.setObjectName("vgBtn")
        self.vgBtn.setFixedSize(74, 30)
        self.vgBtn.setToolTip("Open VerseGuide POI search in the browser")
        self.vgBtn.clicked.connect(lambda: vg_open_browser(vg_open_url(self.vg)))
        self.vg = None
        self.afkBtn = Btn("AFK", cut=5.0)
        self.afkBtn.setObjectName("afkBtn")
        self.afkBtn.setFixedSize(70, 30)
        self.afkBtn.setToolTip("AFK macro: step forward, step back, [")
        self.afkBtn.clicked.connect(self.toggle_afk)
        self._afk_on = False
        self._afk_pulse = False
        self._afk_timer = QTimer(self)
        self._afk_timer.timeout.connect(self._afk_tick)
        self.extras: dict = {}
        self.cfgBtn = Btn("CONFIG", cut=5.0)
        self.cfgBtn.setObjectName("cfgBtn")
        self.cfgBtn.setFixedSize(90, 30)
        self.cfgBtn.clicked.connect(self.toggle_config)
        self.mute = Btn("BETTY", "on", cut=5.0)
        self.mute.setObjectName("mute")
        self.mute.setFixedSize(88, 30)
        self.mute.clicked.connect(lambda: self.send({"type": "apex", "cmd": "mute", "on": not self.m.APEX.get("muted")}))
        self.quitBtn = Btn("QUIT DASH", cut=5.0)
        self.quitBtn.setObjectName("quitBtn")
        self.quitBtn.setFixedSize(120, 30)
        self.quitBtn.clicked.connect(self.on_quit_click)
        self.txOverlay = TxMissionOverlay(self)   # floating mission card disabled for now
        self.txOverlay.set_contract = lambda ct: None
        self._tx_timer = QTimer(self)
        self._tx_timer.timeout.connect(lambda: self.txOverlay.update() if self.txOverlay.isVisible() else None)
        self._tx_timer.start(1000)
        self._quit_timer = QTimer(self)
        self._quit_timer.setSingleShot(True)
        self._quit_timer.timeout.connect(self._reset_quit)

        self.opl.hide()
        self.mml.hide()
        for w in (self.logo, self.ship, self.modeBtn, self.modeSelBox):
            hdr.addWidget(w, 0)
        self.modeBtn.hide()
        hdr.addWidget(self.telemStrip, 1)
        self.txVerse = lab("", "tstrip")
        self.txVerse.setAlignment(Qt.AlignCenter)
        self.txVerse.setToolTip("Star Citizen universe time")
        self.txVerse.hide()
        hdr.addWidget(self.txVerse, 0)
        self.txArm = lab("", "tstrip")
        self.txArm.setAlignment(Qt.AlignCenter)
        self.txArm.setStyleSheet("color:#0b1a12;background:#ffc24a;border:1px solid #ffd98a;font-weight:900;padding:2px 8px;")
        self.txArm.hide()
        hdr.addWidget(self.txArm, 0)
        self.txNvg = lab("", "tstrip")
        self.txNvg.setAlignment(Qt.AlignCenter)
        self.txNvg.setStyleSheet("color:#b6ffcf;background:#06301c;border:1px solid #2de88a;font-weight:900;padding:2px 8px;")
        self.txNvg.hide()
        hdr.addWidget(self.txNvg, 0)
        self.hotPill = lab("", "tstrip")
        self.hotPill.setAlignment(Qt.AlignCenter)
        self.hotPill.setStyleSheet("color:#1a0b00;background:#ff8a2a;border:1px solid #ffc08a;font-weight:900;padding:2px 8px;")
        self.hotPill.setToolTip("HOT GRID: PvP ship kills / player deaths nearby in the last 5 minutes")
        self.hotPill.hide()
        hdr.addWidget(self.hotPill, 0)
        self.repBtn = Btn("REP", cut=5.0)
        self.repBtn.setObjectName("repBtn")
        self.repBtn.setFixedSize(60, 30)
        self.repBtn.setToolTip("Session aUEC, contracts, reputation and blueprints")
        self.repBtn.clicked.connect(self.toggle_session)
        hdr.addWidget(self.repBtn, 0)
        hdr.addWidget(self.statusl, 0)
        self.demoPill = Btn("DEMO", "warn", cut=5.0)
        self.demoPill.setFixedSize(196, 30)
        self.demoPill.setToolTip("Demo mode is running simulated telemetry - tap to open CONFIG")
        self.demoPill.clicked.connect(self.open_demo_config)
        self.demoPill.hide()
        hdr.addWidget(self.demoPill, 0)
        hdr.addWidget(self.vgBtn, 0)
        hdr.addWidget(self.afkBtn, 0)
        self._qrf_state = "idle"      # idle | armed | sending
        self._qrf_timer = QTimer(self)
        self._qrf_timer.setSingleShot(True)
        self._qrf_timer.timeout.connect(self._qrf_reset)
        self.qrf: dict = {}
        hdr.addWidget(self.cfgBtn, 0)
        if getattr(self, "overlays", None) is not None:
            self.ovlBtn = Btn("OVL", cut=5.0)
            self.ovlBtn.setObjectName("ovlBtn")
            self.ovlBtn.setFixedSize(64, 30)
            self.ovlBtn.setToolTip("Pop-out MFD overlays: show / hide, lock, opacity, export & import layouts")
            self.ovlBtn.clicked.connect(self.open_overlays_config)
            hdr.addWidget(self.ovlBtn, 0)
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
        self.bodyLayout = body
        self._columns = {}
        for name, col, stretch in (("left", self._left(), 24), ("middle", self._middle(), 50),
                                  ("right", self._right(), 26)):
            col.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
            body.addWidget(col, stretch)
            self._columns[name] = col
        self.centerPanel = self.flightWrap.parentWidget()
        root.addLayout(body, 1)

        self.config = ConfigPanel(self)
        self._lang_pref = i18n.current_pref() if i18n else "auto"
        self._extras_poll = QTimer(self)
        self._extras_poll.timeout.connect(lambda: self.extras_call("/api/extras"))
        self._extras_poll.start(5000)
        QTimer.singleShot(1500, lambda: self.extras_call("/api/extras"))
        self.presetPanel = PowerPresetPanel(self)
        if i18n is not None and i18n.current_lang() != "en":
            self.retranslate()          # labels built in English by Qt constructors -> active language
        self.keypad = Keypad(self, lambda v: self.send({"type": "apex", "cmd": "wall_manual", "value": v}))
        self.toastl = lab("", "toast")
        self.toastl.setParent(self)
        self.toastl.hide()
        self.toast_t = QTimer(self)
        self.toast_t.setSingleShot(True)
        self.toast_t.timeout.connect(self.toastl.hide)
        if w1 is not None:
            try:
                w1.install(self)
            except Exception as ex:
                log(f"wave1 extras unavailable: {ex}")
        if org_ui is not None:
            try:
                org_ui.install(self)
            except Exception as ex:
                log(f"org relay features unavailable: {ex}")
        if tactical_ui is not None:
            try:
                tactical_ui.install(self)
            except Exception as ex:
                log(f"tactical suite unavailable: {ex}")
        try:
            import shard_ui
            shard_ui.install(self)
        except Exception as ex:
            log(f"shard tracker unavailable: {ex}")
        try:
            import cz_maps_ui
            cz_maps_ui.install(self)
        except Exception as ex:
            log(f"contested zone maps unavailable: {ex}")
        self._install_drawers()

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
        self.vitalsPanel = VitalsPanel()
        self.vitalsPanel.setMinimumHeight(240)
        # FPS upgrade: O2 ring + body temp + animated heart-rate ECG on top, squad QRF calls at the bottom
        self.vitalsRing = FP.VitalsRing()
        self.vitalsRing.setObjectName("fpsVitalsRing")
        v.addWidget(self.vitalsRing, 0)
        v.addWidget(self.vitalsPanel, 1)
        self.squadPanel = FP.SquadPanel()
        self.squadPanel.setObjectName("fpsSquad")
        self.squadPanel.setFixedHeight(124)
        self.squadPanel.tapped.connect(self.open_nav_from_mini)
        v.addWidget(self.squadPanel, 0)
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
        # Environmental / IFCS readouts (ATMO / GRAV / WIND + WINGS / BUFFET / IFCS flags) moved to the
        # bottom of the right Systems bank, where they are larger and the warning-light strip stays clean.
        self.txFlags = lab("", "tstrip")
        self.txFlags.setTextFormat(Qt.RichText)
        self.txFlags.setAlignment(Qt.AlignCenter)
        self.txFlags.setWordWrap(True)
        self.txFlags.setStyleSheet("font-size:14px;font-weight:800;padding:0 6px;")
        self.txFlags.hide()
        self.ifcsPills = {}
        for key in ("atmo", "grav", "wind"):
            pl = IfcsPill(key)
            pl.big = True
            pl.setFixedHeight(34)
            pl.setMinimumWidth(90)
            pl.setMaximumWidth(16777215)
            pl.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            self.ifcsPills[key] = pl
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
        u.addWidget(self.shieldLeg, 25)      # Edge redesign: wider leg for the labelled shield ring
        self._build_shield_pad()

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
        self.weaponRack.hide()                # individual weapons list dropped (kept off-layout for data updates)
        # Big thumb-friendly MSL -/+ and SUB prev/next buttons in the freed weapons-list space
        bigrow = QHBoxLayout()
        bigrow.setSpacing(10)
        bigrow.setContentsMargins(0, 4, 0, 4)
        self.mslSubBtns = {}
        for txt, bind, tip in (("MSL −", "missile_count_dec", "Armed missiles -"),
                               ("MSL +", "missile_count_inc", "Armed missiles +"),
                               ("SUB ◀", "subtarget_prev", "Previous sub-target"),
                               ("SUB ▶", "subtarget_next", "Next sub-target")):
            bb = Btn(txt, cut=8.0)
            bb.setObjectName("mslsub")
            bb.setToolTip(tip)
            bb.setStyleSheet("#mslsub{font-size:26px;font-weight:900;}")
            bb.setMinimumHeight(64)
            bb.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
            bb.clicked.connect(lambda _=False, k=bind: self.press(k))
            self.mslSubBtns[bind] = bb
            bigrow.addWidget(bb, 1)
        wv.addLayout(bigrow, 1)
        fcrow = QHBoxLayout()
        fcrow.setSpacing(6)
        self.fcChips = {}
        for cid, label, act in (("gimbal", "GIMBAL", "v_weapon_gimbals_state_toggle"),
                                ("stagger", "STAGGER", "v_weapon_staggered_fire_toggle"),
                                ("piptype", "LAG/LEAD PIP", "v_weapon_pip_toggle_lead_lag")):
            b = Btn(label, led=True, cut=5.0)
            b.setObjectName("fcchip")
            b.setFixedHeight(42)
            b.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            b.clicked.connect(lambda _=False, a=act: self.action(a))
            self.fcChips[cid] = b
            fcrow.addWidget(b, 1)
        wv.addLayout(fcrow)                   # FC buttons anchored at the bottom of the WPN / FC card
        # Combat feed (Game.log): takes the top slot, the QUANTUM / location window moves up and becomes
        # central, and the (slightly shrunk) WPN / FC buttons sit underneath it.
        self.combatFlight = CombatLogPanel(self.clear_combat, rows=4, compact=True, on_sync=self.sync_combat)
        self.qrfBtnFlight = self._make_qrf_btn(40)
        stack.addWidget(self.qrfBtnFlight, 0)      # NB-41: QRF above the COMBAT LOG
        stack.addWidget(self.combatFlight, 5)
        self.navCard = BottomCards(part="nav")
        self.navCard.setMinimumHeight(124)
        self.navCard.setMaximumHeight(130)       # quantum bar + location only
        stack.addWidget(self.navCard, 0)
        self.bfsBoard = BfsBoard()
        stack.addWidget(self.bfsBoard, 6)
        self._centerStack = stack
        self._bfs_collapsed = None
        self._sync_bfs_space()
        for bb in self.mslSubBtns.values():
            bb.setMinimumHeight(40)
            bb.setStyleSheet("#mslsub{font-size:20px;font-weight:900;}")
        for bb in self.fcChips.values():
            bb.setFixedHeight(30)
        for bb in (self.wpnPrevBtn, self.wpnNextBtn):
            bb.setFixedSize(40, 24)
        self.wpnPanel.setMaximumHeight(112)
        # WPN / FC panel is built here but lives in the right Systems bank (see _right)
        u.addLayout(stack, 50)

        self.fuelLeg = BottomCards(part="fuel")
        u.addWidget(self.fuelLeg, 25)        # compact BOOST/TOP SPD(WALL)/H2/QT cluster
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
        self._speedwall_lay = sw          # Speed Wall controls moved into the left CONFIG drawer
        self.swHolder = QWidget(self)
        self.swHolder.setLayout(sw)
        self.swHolder.hide()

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
        self.navPanel = NavPanel(self)
        v.addWidget(self.navPanel, 1)
        self.navPanel.hide()
        return p

    def _fps_center(self):
        box = QWidget()
        v = QVBoxLayout(box)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(7)
        self.fpsCompass = CompassStrip()
        self.fpsCompass.setObjectName("fpsCompass")
        # FPS compass ~50% larger than the flight compass (48 px -> 72 px), scaled ticks/labels
        self.fpsCompass.setMinimumHeight(72)
        self.fpsCompass.setMaximumHeight(72)
        self.fpsCompass.k = 1.5
        v.addWidget(self.fpsCompass, 0)
        self.atmoBanner = AtmoBanner()
        v.addWidget(self.atmoBanner, 0)
        # FPS upgrade: jurisdiction badge (flashes on armistice and lawless changes)
        jur_row = QHBoxLayout()
        jur_row.setSpacing(7)
        self.fpsJurBadge = FP.JurisdictionBadge()
        self.fpsJurBadge.setObjectName("fpsJurBadge")
        jur_row.addWidget(self.fpsJurBadge, 1)
        v.addLayout(jur_row, 0)
        # NB-41: QRF + COMBAT LOG moved up into the center, above the Environment / location block
        self.qrfBtnFps = self._make_qrf_btn(44)
        # FPS upgrade: the on-foot MAYDAY button uses the same hold-to-send flow, with STATUS prefilled ON FOOT
        self.qrfBtnFps.holdDone.disconnect(self.qrf_hold_done)
        self.qrfBtnFps.holdDone.connect(self.qrf_hold_done_foot)
        self.qrfBtnFps.foot = True
        self.qrfBtnFps.setText(FP.FOOT_MAYDAY)
        v.addWidget(self.qrfBtnFps, 0)
        self.combatFps = CombatLogPanel(self.clear_combat, rows=4, on_sync=self.sync_combat)
        self.combatFps.title.setText(L("KILL FEED"))
        self.combatFps.stats.setMinimumWidth(0)
        # FPS upgrade: fixed-size kill feed - never grows with more / longer entries
        self.combatFps.setFixedHeight(152)
        self.combatFps.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.combatFps.body.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Ignored)
        _fps_combat_set = self.combatFps.set_combat

        def _fps_set_combat(snap, _orig=_fps_combat_set, _panel=self.combatFps):
            _orig(snap)
            st = (snap or {}).get("stats") or {} if isinstance(snap, dict) else {}
            k = int(st.get("kills_pvp") or 0) + int(st.get("kills_npc") or 0)
            dd = int(st.get("deaths") or 0)
            _panel.stats.setText(_panel.stats.text() + f" · <span style='color:#ffffff'>{L('K/D')} {k}/{dd}</span>")
        def _fps_set_combat2(snap, _orig=_fps_set_combat, _panel=self.combatFps):
            _orig(snap)
            FP.render_kill_feed(_panel, snap)
        self.combatFps.set_combat = _fps_set_combat2
        v.addWidget(self.combatFps, 0)
        self.envPanel = EnvPanel()
        self.envTiles = self.envPanel.envTiles
        # FPS upgrade: environment and location share the bottom row, so the fixed kill feed above
        # never squeezes them
        info = QHBoxLayout()
        info.setSpacing(7)
        info.addWidget(self.envPanel, 5)
        # location / jurisdiction / armistice + contract
        lc = QFrame()
        lc.setObjectName("fpscard")
        lc.setStyleSheet("#fpscard{background:transparent;border:none;}")
        lc.paintEvent = lambda e, w=lc: _fps_card_paint(w)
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
        # CRIMESTAT / aUEC moved to compact chips in the jurisdiction strip; keep the tiles hidden so
        # existing update code keeps working
        self.fpsCs = StatTile("CRIMESTAT", lc)
        self.fpsUec = StatTile("aUEC BALANCE", lc)
        self.fpsCs.hide()
        self.fpsUec.hide()
        info.addWidget(lc, 4)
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
        self.rightTitle.hide()          # redundant group header dropped (buttons are self-explanatory)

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
        fb.setSpacing(6)

        # NB-41: Environmental / IFCS readout (ATMO / GRAV / WIND + WINGS / BUFFET / IFCS) at the top of the
        # Systems button stack, right above LAMP / GEAR / DOORS: big readable pills
        ug = QGridLayout()
        ug.setSpacing(7)
        self.utilBtns = {}
        util_specs = [
            ("lamp", "LAMP", "act", ("v_light_amplification_toggle", None)),
            ("gear", "GEAR", "act", ("v_toggle_landing_system", "landing_gear")),
            ("doors", "DOORS", "doors", ("v_toggle_all_doors", "doors_toggle")),
            ("lights", "LIGHTS", "act", ("v_lights", "headlights")),
            ("atc", "ATC LAND", "act", ("v_atc_request", None)),
            ("lock_doors", "LOCK DOORS", "act", ("v_toggle_all_doorlocks", "lock_doors")),
        ]
        for idx, (uid, lbl, kind, target) in enumerate(util_specs):
            b = Btn(lbl, led=True, cut=7.0)
            b.setObjectName("ubtn")
            b.setMinimumHeight(44)
            if kind == "doors":
                def _toggle_doors(_=False):
                    dr = self.m.en(dm.V + "doors.openState")
                    if "OPENED" in dr:
                        self.action("v_close_all_doors", fallback_bind="doors_toggle")
                    elif "CLOSED" in dr:
                        self.action("v_open_all_doors", fallback_bind="doors_toggle")
                    else:
                        self.action("v_toggle_all_doors", fallback_bind="doors_toggle")
                b.clicked.connect(_toggle_doors)
            elif uid == "atc":
                b.clicked.connect(lambda _=False: self.wave1_atc_tap())
            else:
                b.clicked.connect(lambda _=False, t=target: self.action(t[0], fallback_bind=t[1]))
            self.utilBtns[uid] = b
            ug.addWidget(b, idx // 3, idx % 3)
        fb.addLayout(ug, 2)

        fb.addWidget(self._thin_div(), 0)
        # COMBAT MODE: one button flips to the Apex Combat Flight setup and back (bridge checks live telemetry)
        self.combatModeBtn = Btn("COMBAT MODE", led=True, cut=7.0)
        self.combatModeBtn.setObjectName("ubtn")
        self.combatModeBtn.setMinimumHeight(46)
        self.combatModeBtn.setToolTip("COMBAT MODE: Decoupled, G-Safe OFF, Lead Pip, Gimbals Fixed, Speed Limiter OFF, Proximity Assist OFF. Tap again to restore your previous settings.")
        self.combatModeBtn.clicked.connect(lambda _=False: self.toggle_combat_mode())
        fb.addWidget(self.combatModeBtn, 0)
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
            b.setMinimumHeight(42)
            if tid in toggle_key_only:
                b.clicked.connect(lambda _=False, k=toggle_key_only[tid]: self.press(k))
            else:
                b.clicked.connect(lambda _=False, a=act, fb=toggle_fallback.get(tid): self.action(a, fallback_bind=fb))
            self.toggleBtns[tid] = b
            tg.addWidget(b, idx // 4, idx % 4)
        self.utilBtns["spd_lim"] = self.toggleBtns["spd_lim"]
        fb.addLayout(tg, 2)
        # Edge redesign: colour-code the control grid by group (idle tint + border; active states unchanged)
        for uid in ("lamp", "gear", "doors", "lights", "atc", "lock_doors"):
            self.utilBtns[uid].set_group("util")
        self.combatModeBtn.set_group("flight")
        for tid in ("vtol", "coupled", "gsafe", "esp", "spd_lim", "cruise"):
            self.toggleBtns[tid].set_group("flight")
        for bb in list(self.mslSubBtns.values()) + list(self.fcChips.values()) + [self.wpnPrevBtn, self.wpnNextBtn]:
            bb.set_group("weapon")
        self.wpnPanel.setStyleSheet("#wpnp{background:#0b0a08;border:1px solid #6b4a16;}")

        # WPN / FC (moved out of the center Flight column)
        self.wpnPanel.setMaximumHeight(16777215)
        wpv = self.wpnPanel.layout()
        wpv.setContentsMargins(8, 3, 8, 5)
        wpv.setSpacing(4)
        for bb in self.mslSubBtns.values():
            bb.setMinimumHeight(38)
            bb.setMaximumHeight(52)
            bb.setStyleSheet("#mslsub{font-size:19px;font-weight:900;}")
        for bb in self.fcChips.values():
            bb.setFixedHeight(34)
        for bb in (self.wpnPrevBtn, self.wpnNextBtn):
            bb.setFixedSize(42, 24)
        fb.addWidget(self.wpnPanel, 3)

        # Countermeasures Bank
        cm_hdr = QHBoxLayout()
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
            b.setMinimumHeight(46)
            b.clicked.connect(lambda _=False, k=k: self.press(k))
            self.cmLaunch[k] = b
            cm_main.addWidget(b, 1)
        fb.addLayout(cm_main, 1)

        cm_sub = QHBoxLayout()
        cm_sub.setSpacing(8)
        self.cmBurst = {}
        for k, t in (("decoy_burst_down", "BURST −"), ("decoy_burst_up", "BURST +")):
            b = Btn(t, cut=6.0)
            self.cmBurst[k] = b
            b.set_group("weapon")
            b.setObjectName("ubtn")
            b.setMinimumHeight(44)
            b.clicked.connect(lambda _=False, k=k: self.press(k))
            cm_sub.addWidget(b, 1)
        self._cm_sub_lay = cm_sub         # BURST -/+ moved into the left CONFIG drawer
        self.cmSubHolder = QWidget(self)
        self.cmSubHolder.setLayout(cm_sub)
        self.cmSubHolder.hide()
        self.envStrip = QWidget()
        es = QVBoxLayout(self.envStrip)
        es.setContentsMargins(0, 0, 0, 0)
        es.setSpacing(4)
        er = QHBoxLayout()
        er.setSpacing(6)
        for key in ("atmo", "grav", "wind"):
            er.addWidget(self.ifcsPills[key], 1)
        es.addLayout(er)
        es.addWidget(self.txFlags, 0)
        # NB-41: env strip goes to the top of the Systems button stack, right above LAMP / GEAR / DOORS
        fb.insertWidget(0, self._thin_div(), 0)
        fb.insertWidget(0, self.envStrip, 0)

        # QRF / MAYDAY panic button (hazard stripes) - only shown once QRF is configured & enabled
        self.qrfBtn = self._make_qrf_btn(50)      # Mining view only (Flight/FPS use the button under COMBAT LOG)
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
        self.mineToolsBtn = Btn("MINING TOOLS", "cyan", cut=7.0)
        self.mineToolsBtn.setObjectName("ubtn")
        self.mineToolsBtn.setMinimumHeight(40)
        self.mineToolsBtn.setToolTip("Crack calculator, blueprint ore targets, refinery timers")
        self.mineToolsBtn.clicked.connect(self.wave1_toggle_mining_tools)
        mv.addWidget(self.mineToolsBtn)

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
        self.fpsPosFixBtn = Btn("POS FIX", "cyan", cut=8.0)
        self.fpsPosFixBtn.setObjectName("fpsPosFixBtn")
        self.fpsPosFixBtn.setMinimumHeight(64)
        self.fpsPosFixBtn.setToolTip("Manual position fix: runs /showlocation in chat to grab planetary lat/lon.")
        self.fpsPosFixBtn.clicked.connect(self.fps_pos_fix)
        fv.addWidget(self.fpsPosFixBtn, 0)
        self.fpsPosLbl = lab("NO POSITION FIX", "tstrip")
        self.fpsPosLbl.setObjectName("fpsPosLbl")
        self.fpsPosLbl.setWordWrap(True)
        self.fpsPosLbl.setAlignment(Qt.AlignCenter)
        self.fpsPosLbl.setStyleSheet("color:#9fd3ea;font-size:14px;font-weight:800;")
        fv.addWidget(self.fpsPosLbl, 0)
        self.fpsAfkBtn = Btn("AFK", cut=8.0)
        self.fpsAfkBtn.setObjectName("fpsAfkBtn")
        self.fpsAfkBtn.setMinimumHeight(60)
        self.fpsAfkBtn.setToolTip("AFK macro: step forward, step back, [")
        self.fpsAfkBtn.clicked.connect(self.toggle_afk)
        fv.addWidget(self.fpsAfkBtn, 0)
        # FPS upgrade: MAP button toggles the in-game FPS minimap overlay (floats over Star Citizen on the
        # main monitor, like the pop-out MFD overlays)
        self.fpsMiniMap = None
        self.fpsMapBtn = Btn("MAP OVERLAY OFF", "cyan", cut=8.0)
        self.fpsMapBtn.setObjectName("fpsMapBtn")
        self.fpsMapBtn.setMinimumHeight(64)
        self.fpsMapBtn.setToolTip("Show / hide the minimap overlay over the game (main monitor). "
                                  "Unlock overlays in CONFIG > OVERLAYS to move or resize it.")
        self.fpsMapBtn.clicked.connect(self.toggle_fps_map)
        fv.addWidget(self.fpsMapBtn, 0)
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
        v.addSpacing(6)
        v.addWidget(self.qrfBtn, 0)      # Mining right bank only, once QRF is configured
        return p


    # ------------------------------------------------------------------ drawer redesign (main screen)
    EDGE_TAB_W = 46

    def _install_drawers(self):
        """Slim top bar + left CONFIG drawer + right MODES drawer + POWER pop-out + mini radar +
        toggleable floating COMBAT LOG. Existing widgets/handlers are kept, only re-organised."""
        self._drawer_open = {"config": False, "modes": False, "power": False, "log": False}
        self._combat_seen_sig = None
        self._combat_new = 0
        root = self.layout()
        root.setContentsMargins(self.EDGE_TAB_W + 6, 5, self.EDGE_TAB_W + 6, 6)

        # ---- top bar: hide the crowded mode/config buttons (they live in the drawers now)
        hdr = self.hdrw.layout()
        self._hdr_moved = []
        for w in (self.modeSelBox, self.vgBtn, self.afkBtn, self.cfgBtn, getattr(self, "ovlBtn", None),
                  self.mute, self.repBtn):
            if w is not None:
                w.hide()
                self._hdr_moved.append(w)
        idx_ship = hdr.indexOf(self.ship)
        self.liveBadge = lab("LIVE", "tstrip")
        self.liveBadge.setObjectName("liveBadge")
        self.liveBadge.setAlignment(Qt.AlignCenter)
        self.liveBadge.setFixedHeight(28)
        hdr.insertWidget(idx_ship + 1, self.liveBadge, 0)
        self.homeBtn = Btn("◀ FLIGHT", "cyan", cut=5.0)
        self.homeBtn.setObjectName("homeBtn")
        self.homeBtn.setFixedSize(128, 32)
        self.homeBtn.setToolTip("Back to the main FLIGHT screen")
        self.homeBtn.clicked.connect(self.go_flight_home)
        hdr.insertWidget(idx_ship + 2, self.homeBtn, 0)
        self.homeBtn.hide()
        self.logBtn = Btn("LOG", cut=5.0)
        self.logBtn.setObjectName("logBtn")
        self.logBtn.setFixedSize(104, 32)
        self.logBtn.setToolTip("Show / hide the floating COMBAT LOG (kills, death location, QRF)")
        self.logBtn.clicked.connect(self.toggle_log_overlay)
        hdr.insertWidget(hdr.indexOf(self.quitBtn), self.logBtn, 0)

        # ---- left column: presets + POWER button on top, mini radar below; pip controls -> POWER pop-out
        pw_lay = self.powerWrap.layout()
        title = pw_lay.itemAt(0).widget()
        if isinstance(title, QLabel):
            title.hide()
        pip_item = pw_lay.takeAt(2)          # the WPN / ENG / SHLD pip columns
        bot_item = pw_lay.takeAt(2)          # MAX POWER / RESET PIPS
        self.powerBtn = Btn("⚡ POWER", cut=6.0)
        self.powerBtn.setObjectName("pbtn")
        self.powerBtn.setFixedHeight(76)
        self.powerBtn.setToolTip("Fine power control: WPN / ENG / SHLD pips, MAX POWER, RESET PIPS")
        self.powerBtn.clicked.connect(self.toggle_power_drawer)
        # presets row is layout item 1 now (title at 0)
        pr = pw_lay.itemAt(1).layout()
        pr.addWidget(self.powerBtn, 1)
        self.powerDrawer = QFrame(self)
        self.powerDrawer.setObjectName("powerDrawer")
        self.powerDrawer.setAttribute(Qt.WA_StyledBackground, True)
        pdv = QVBoxLayout(self.powerDrawer)
        pdv.setContentsMargins(14, 8, 14, 12)
        pdv.setSpacing(8)
        ph = QHBoxLayout()
        ph.addWidget(lab("⚡ POWER · WPN / ENG / SHLD", "h3"), 1)
        pc = Btn("✕  CLOSE", "off", cut=5.0)
        pc.setFixedSize(130, 40)
        pc.clicked.connect(lambda: self.set_drawer("power", False))
        ph.addWidget(pc, 0)
        pdv.addLayout(ph, 0)
        if pip_item is not None and pip_item.layout() is not None:
            pdv.addLayout(pip_item.layout(), 1)
        if bot_item is not None and bot_item.layout() is not None:
            pdv.addLayout(bot_item.layout(), 0)
        self.powerDrawer.setStyleSheet("QFrame#powerDrawer{background:rgba(4,12,22,242);border:2px solid #28e0ff;}")
        self.powerDrawer.hide()

        try:
            import flight_minimap
            self.miniMap = flight_minimap.make_mini_map(self)
        except Exception as ex:
            log(f"mini radar unavailable: {ex}")
            self.miniMap = None
        if self.miniMap is not None:
            pw_lay.addWidget(self.miniMap, 1)

        # ---- combat log -> floating overlay (with frozen death location + QRF hold-to-send)
        stack_parent_lay = self.combatFlight.parentWidget().layout()
        self.combatFlight.setParent(None)
        self.logOverlay = QFrame(self)
        self.logOverlay.setObjectName("logOverlay")
        self.logOverlay.setAttribute(Qt.WA_StyledBackground, True)
        lov = QVBoxLayout(self.logOverlay)
        lov.setContentsMargins(10, 8, 10, 10)
        lov.setSpacing(6)
        lh = QHBoxLayout()
        lh.addWidget(lab("COMBAT LOG", "h3"), 1)
        lc = Btn("✕", "off", cut=5.0)
        lc.setFixedSize(52, 36)
        lc.clicked.connect(lambda: self.set_drawer("log", False))
        lh.addWidget(lc, 0)
        lov.addLayout(lh, 0)
        self.deathLocLbl = lab("", "tstrip")
        self.deathLocLbl.setObjectName("deathLoc")
        self.deathLocLbl.setTextFormat(Qt.RichText)
        self.deathLocLbl.setWordWrap(True)
        self.deathLocLbl.setStyleSheet("color:#ffc2c6;background:#2a0a10;border:1px solid #ff3b4e;"
                                       "font-size:15px;font-weight:800;padding:4px 8px;")
        self.deathLocLbl.hide()
        lov.addWidget(self.deathLocLbl, 0)
        self.qrfBtnLog = self._make_qrf_btn(50)
        lov.addWidget(self.qrfBtnLog, 0)
        self.combatFlight.setMinimumWidth(0)
        self.combatFlight.title.hide()
        lov.addWidget(self.combatFlight, 1)
        self.logOverlay.setStyleSheet("QFrame#logOverlay{background:rgba(4,12,22,240);border:2px solid #ff8a2a;}")
        self.logOverlay.hide()

        # ---- edge tabs + drawers
        self.configTab = Btn("C\nO\nN\nF\nI\nG", cut=6.0)
        self.configTab.setObjectName("edgeTab")
        self.configTab.setParent(self)
        self.configTab.clicked.connect(self.toggle_config_drawer)
        self.modesTab = Btn("M\nO\nD\nE\nS", cut=6.0)
        self.modesTab.setObjectName("edgeTab")
        self.modesTab.setParent(self)
        self.modesTab.clicked.connect(self.toggle_modes_drawer)
        for _t in (self.configTab, self.modesTab):
            _f = QFont(_t.font())
            _f.setPixelSize(18)            # slightly larger letters for the taller edge tabs
            _f.setBold(True)
            _t.setFont(_f)

        self.configDrawer = self._make_drawer("configDrawer")
        self.configDrawerList = QVBoxLayout()
        self.configDrawerList.setSpacing(4)
        self.configDrawer.layout().addWidget(lab("⚙  CONFIG", "h3"), 0)
        self.bfsAlarm = bfsm.SeparationAlarm()
        self.bfsData = None
        self.cfgDrawerSettings = self._build_config_drawer_settings()
        inner = QWidget()
        iv = QVBoxLayout(inner)
        iv.setContentsMargins(0, 0, 6, 0)
        iv.setSpacing(6)
        iv.addWidget(self.cfgDrawerSettings, 0)
        self._trim_drawer_settings()
        iv.addLayout(self.configDrawerList, 0)
        iv.addStretch(1)
        sa = QScrollArea()
        sa.setWidgetResizable(True)
        sa.setFrameShape(QFrame.NoFrame)
        sa.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        sa.setStyleSheet("QScrollArea{background:transparent;border:0;} QScrollArea > QWidget > QWidget{background:transparent;}")
        sa.setWidget(inner)
        QScroller.grabGesture(sa.viewport(), QScroller.LeftMouseButtonGesture)
        self.configDrawer.layout().addWidget(sa, 1)
        self._bfsFlash = QTimer(self)
        self._bfsFlash.timeout.connect(self._bfs_flash_tick)
        self._bfsFlash.start(500)

        self.modesDrawer = self._make_drawer("modesDrawer")
        self.modesDrawer.layout().addWidget(lab("MODES", "h3"), 0)
        self.modeDrawerBtns = {}
        self._modes_list = QVBoxLayout()
        self._modes_list.setSpacing(8)
        self.modesDrawer.layout().addLayout(self._modes_list, 1)
        self._add_ship_toggles_to_modes()

        app_ = QApplication.instance()
        if app_ is not None:
            app_.installEventFilter(self)
        self._place_drawers()

    def _make_drawer(self, name):
        f = QFrame(self)
        f.setObjectName(name)
        f.setAttribute(Qt.WA_StyledBackground, True)
        v = QVBoxLayout(f)
        v.setContentsMargins(12, 10, 12, 12)
        v.setSpacing(8)
        f.setStyleSheet(f"QFrame#{name}{{background:rgba(4,12,22,236);border:2px solid #28e0ff;}}")
        f.hide()
        return f

    def _drawer_btn(self, text, height=40):
        b = Btn(text, cut=7.0)
        b.setObjectName("drawerBtn")
        b.setFixedHeight(height)
        b.setStyleSheet("#drawerBtn{font-size:18px;font-weight:900;letter-spacing:1px;}"
                        "#drawerBtn[st=\"cyan\"],#drawerBtn[st=\"on\"]{color:#04121c;}")
        return b

    # ---- state logic
    def set_drawer(self, name, on):
        on = bool(on)
        self._drawer_open[name] = on
        if name == "config":
            if on:
                try:
                    self._rebuild_config_drawer()
                except Exception as ex:
                    log(f"config drawer rebuild failed: {ex}")
            self.configDrawer.setVisible(on)
            self.configTab.set_base("cyan" if on else "")
        elif name == "modes":
            if on:
                self._rebuild_modes_drawer()
            self.modesDrawer.setVisible(on)
        elif name == "power":
            self.powerDrawer.setVisible(on)
            self.powerBtn.set_base("cyan" if on else "")
        elif name == "log":
            self.logOverlay.setVisible(on)
            if on:
                self._combat_new = 0
                self._combat_seen_sig = self._combat_sig()
                self._refresh_death_location()
                self.sync_qrf_buttons()
            self.logBtn.set_base("cyan" if on else "")
        self._place_drawers()
        self._raise_drawers()
        self._refresh_log_btn()

    def toggle_config_drawer(self):
        self.set_drawer("config", not self._drawer_open["config"])

    def toggle_modes_drawer(self):
        self.set_drawer("modes", not self._drawer_open["modes"])

    def toggle_power_drawer(self):
        self.set_drawer("power", not self._drawer_open["power"])

    def toggle_log_overlay(self):
        self.set_drawer("log", not self._drawer_open["log"])

    def close_drawers(self, names=("config", "modes", "power")):
        for n in names:
            if self._drawer_open.get(n):
                self.set_drawer(n, False)

    # ---- config drawer contents: every CONFIG section + relocated top-bar tools
    _CFG_LABELS = {
        "betty": "BETTY / VOICE FX",
        "pair": "PAIRING & DEMO",
        "addons": "ADD-ONS / WINGMAN",
        "ship": "SHIP TOGGLES",
        "controls": "KEYBINDS",
        "batch": "LANGUAGE / AUTO-ACTIONS",
        "overlays": "OVERLAYS",
        "panels": "PANELS",
        "orgrelay": "ORG / QRF",
    }

    def _clear_layout(self, lay):
        keep = getattr(self, "drawerThemeBox", None)
        while lay.count():
            it = lay.takeAt(0)
            w = it.widget()
            if w is None:
                continue
            # The theme box is reused on the next rebuild. Deleting it leaves a dead
            # reference, and the next CONFIG drawer open raises "already deleted".
            if keep is not None and w is keep:
                continue
            w.hide()
            w.deleteLater()

    def _ensure_config_layout(self):
        try:
            import config_layout
            if not getattr(self.config, "_regrouped", False):
                config_layout.install(self.config)
        except Exception as e:
            print("config layout:", type(e).__name__, e)

    def _drawer_toggle_overlays(self):
        """Drawer quick toggle: hide pop-out overlays, or open only the ones chosen in CONFIG."""
        mgr = getattr(self, "overlays", None)
        if mgr is None:
            return
        if mgr.any_visible():
            mgr.hide_popouts()
            return
        if not mgr.pop_out_chosen():
            self.toast(L("No overlays are chosen. Turn at least one ON in CONFIG → POP-OUT OVERLAYS."))

    def _open_config_section(self, key):
        self.set_drawer("config", False)
        self.config.open()
        if key is None:
            self.config.raise_()
            return
        try:
            self.config.show_section(key)
        except Exception:
            pass
        self.config.raise_()

    def _rebuild_config_drawer(self):
        lay = self.configDrawerList
        self._clear_layout(lay)
        self.configDrawerBtns = {}
        # Quick toggles only; everything else lives in the CONFIG panel (OPEN CONFIG).
        self._ensure_config_layout()
        box = getattr(self, "drawerThemeBox", None)
        if box is None or not shiboken6.isValid(box):
            self.drawerThemeBox = self._build_drawer_theme()
        lay.addWidget(self.drawerThemeBox)
        self._refresh_drawer_theme()
        extras = []
        extras.append(("betty_mute", "BETTY: MUTED" if bool(self.m.APEX.get("muted")) else "BETTY: ON",
                       lambda: self.mute.click()))
        mgr = getattr(self, "overlays", None)
        if mgr is not None:
            extras.append(("overlays", "POP-OUT OVERLAYS: SHOWN" if mgr.any_visible() else "POP-OUT OVERLAYS: HIDDEN",
                           lambda: self._drawer_toggle_overlays()))
        extras.append(("afk", "AFK MACRO: ON" if getattr(self, "_afk_on", False) else "AFK MACRO: OFF",
                       lambda: self.toggle_afk()))
        for key, label, fn in extras:
            b = self._drawer_btn(label, 44)
            b.clicked.connect(lambda _=False, f=fn: (f(), self._rebuild_config_drawer()))
            lay.addWidget(b)
            self.configDrawerBtns[key] = b
        ub = self._drawer_btn(self._drawer_update_label(), 44)
        ub.setToolTip("Checks the latest GitHub release. Tap again when an update is available to install it.")
        ub.clicked.connect(lambda _=False: self._drawer_update_click())
        lay.addWidget(ub)
        self.configDrawerBtns["update"] = ub
        self.drawerUpdateBtn = ub
        ob = self._drawer_btn("OPEN CONFIG", 52)
        ob.set_base("cyan")
        ob.clicked.connect(lambda _=False: self._open_config_section(None))
        lay.addWidget(ob)
        self.configDrawerBtns["open"] = ob
        try:
            import config_layout
            config_layout.fit_buttons(self.configDrawer)
        except Exception:
            pass
        self._constrain_drawer_update_btn()

    def _constrain_drawer_update_btn(self):
        """Keep CHECK FOR UPDATE inside the drawer viewport at 2560x720.

        Sibling quick toggles can make the drawer contents wider than the viewport,
        and horizontal scrolling is off. A button stretched to that content width
        centers its label past the visible edge. Cap this button to the viewport
        so the label wraps instead of clipping.
        """
        b = getattr(self, "drawerUpdateBtn", None)
        if b is None:
            return
        try:
            import shiboken6
            if not shiboken6.isValid(b):
                return
        except Exception:
            pass
        from PySide6.QtWidgets import QScrollArea
        sa = b.parentWidget()
        while sa is not None and not isinstance(sa, QScrollArea):
            sa = sa.parentWidget()
        vis = 360
        if sa is not None and sa.viewport().width() > 40:
            vis = sa.viewport().width()
        b.setMinimumWidth(0)
        b.setMaximumWidth(vis)
        b.setMinimumHeight(44)
        b.setMaximumHeight(72)
        b.setFixedHeight(64)

    def _drawer_update_label(self):
        st = getattr(self, "_drawer_upd", None) or {}
        return st.get("text") or "CHECK FOR UPDATE"

    def _set_drawer_update(self, text, phase, latest=None):
        self._drawer_upd = {"text": text, "phase": phase, "latest": latest}
        b = getattr(self, "drawerUpdateBtn", None)
        if b is None:
            return
        try:
            import shiboken6
            if not shiboken6.isValid(b):
                return
        except Exception:
            pass
        b.setText(text)
        try:
            import config_layout
            config_layout.fit_buttons(self.configDrawer)
        except Exception:
            pass
        self._constrain_drawer_update_btn()

    def _drawer_update_click(self):
        st = getattr(self, "_drawer_upd", None) or {}
        phase = st.get("phase") or "idle"
        if phase in ("checking", "updating"):
            return
        if phase == "available":
            self._drawer_apply_update()
            return
        self._drawer_start_check()

    def _drawer_start_check(self):
        """Same GitHub Latest release check the CONFIG header uses (updater.check_for_update)."""
        self._set_drawer_update("CHECKING...", "checking")
        import threading

        def work():
            try:
                import updater
                cur, latest, avail = updater.check_for_update()
                lv = latest.get("version") if isinstance(latest, dict) else latest
                cur_s = str(cur or "").lstrip("vV")
                lv_s = str(lv or "").lstrip("vV")
                if avail and lv_s:
                    text, phase = f"Update available: v{lv_s}", "available"
                else:
                    text, phase = f"Up to date (v{cur_s})", "current"
            except Exception:
                text, phase, lv_s = "Update check failed", "error", None
            def done():
                self._set_drawer_update(text, phase, lv_s if phase == "available" else None)
            try:
                QTimer.singleShot(0, self, done)
            except Exception:
                done()
        threading.Thread(target=work, daemon=True).start()

    def _drawer_apply_update(self):
        """One-tap UPDATE: the same updater.perform_update the launcher UPDATE DASH button runs."""
        self._set_drawer_update("UPDATING...", "updating")
        import threading

        def work():
            try:
                import updater
                res = updater.perform_update()
                msg = (res or {}).get("message") or ""
                if res and res.get("ok") and not res.get("changed"):
                    text, phase = self._drawer_update_label_from_message(msg), "current"
                elif res and res.get("ok"):
                    text, phase = "UPDATE INSTALLED", "done"
                else:
                    text, phase = "Update failed", "error"
            except Exception:
                text, phase = "Update failed", "error"
            def done():
                self._set_drawer_update(text, phase)
            try:
                QTimer.singleShot(0, self, done)
            except Exception:
                done()
        threading.Thread(target=work, daemon=True).start()

    def _drawer_update_label_from_message(self, msg):
        import re
        m = re.search(r"v?(\d+(?:\.\d+)+(?:-[A-Za-z0-9.]+)?)", msg or "")
        if m:
            return f"Up to date (v{m.group(1).lstrip('vV')})"
        try:
            import updater
            return f"Up to date (v{str(updater.local_version()).lstrip('vV')})"
        except Exception:
            return "Up to date"

    # ---- CONFIG drawer: relocated Speed Wall + countermeasure config + overlay opacity + BFS alarm
    THEME_COLS = 3          # 3 per row keeps 9+ themes readable in the 400 px CONFIG drawer

    def _refresh_theme_buttons(self):
        choice = getattr(self, "_theme_choice", THM.NAME)
        for tid, b in (getattr(self, "themeBtns", None) or {}).items():
            b.set_base("cyan" if tid == choice else "")

    def set_edge_theme(self, name):
        """CONFIG drawer theme switch: apply live and save only the "theme" key of native_dash.json."""
        tid = THM.normalize_choice(name)
        self._theme_choice = tid
        saved = True
        try:
            data = json.loads(PREFS.read_text(encoding="utf-8")) if PREFS.exists() else {}
            if not isinstance(data, dict):
                raise ValueError("native_dash.json is not a JSON object")
            data["theme"] = tid
            tmp = PREFS.with_name(PREFS.name + ".tmp")
            tmp.write_text(json.dumps(data), encoding="utf-8")
            os.replace(tmp, PREFS)
            if isinstance(self.prefs, dict):
                self.prefs["theme"] = tid
                self._theme_fallback = THM.normalize_fallback(data.get("auto_fallback", self._theme_fallback))
        except Exception as ex:
            saved = False
            log(f"theme save failed: {ex}")
        THM.set_theme(self._resolve_theme(tid))
        try:
            self._scale_h = 0
            self.apply_scale()
            fx = getattr(self, "_fx", None)
            if fx is not None:
                fx.sync()
        except Exception as ex:
            log(f"theme apply: {ex}")
        self._refresh_theme_buttons()
        self._refresh_drawer_theme()
        note = getattr(self, "themeNote", None)
        if note is not None:
            note.setText("" if saved else "Applied, but could not save to native_dash.json")
            note.setVisible(not saved)
        self.dirty = True
        self.update()
        for w in self.findChildren(QWidget):
            w.update()
        log(f"edge theme -> {tid}" + ("" if saved else " (not saved)"))
        return tid

    def _resolve_theme(self, choice):
        if choice != THM.AUTO:
            return choice
        ship = self.m.g(dm.V + "name")
        if ship:
            self._theme_ship = ship
        # no ship name right now (on foot / telemetry gap): keep the last ship so the theme doesn't flicker
        return THM.theme_for_ship(self._theme_ship, getattr(self, "_theme_fallback", THM.DEFAULT_FALLBACK))

    def _auto_theme_tick(self):
        """AUTO (SHIP MAKER): re-resolve when the ship changes; restyle only if the theme really differs."""
        if getattr(self, "_theme_choice", None) != THM.AUTO:
            return
        want = self._resolve_theme(THM.AUTO)
        if want == THM.NAME:
            return
        THM.set_theme(want)
        try:
            self._scale_h = 0
            self.apply_scale()
            fx = getattr(self, "_fx", None)
            if fx is not None:
                fx.sync()
        except Exception as ex:
            log(f"auto theme apply: {ex}")
        for w in self.findChildren(QWidget):
            w.update()
        self.update()
        log(f"edge theme (auto) -> {want} for {self._theme_ship}")

    def _cfg_prefs(self) -> dict:
        return load_prefs()

    def _cfg_save(self, **kw):
        p = load_prefs()
        p.update(kw)
        save_prefs(p)

    def _small_btn(self, text, w=44, h=36):
        b = Btn(text, cut=5.0)
        b.setFixedSize(w, h)
        b.setStyleSheet("font-size:18px;font-weight:900;")
        return b

    def _build_config_drawer_settings(self):
        prefs = self._cfg_prefs()
        self.bfsSepKm = bfsm.clamp_sep_km(prefs.get("bfs_sep_km", bfsm.SEP_DEFAULT_KM))
        self.bfsSepOn = bool(prefs.get("bfs_sep_alarm", True))
        self.closingBeepOn = bool(prefs.get("closing_beep", True))
        box = QWidget()
        box.setObjectName("cfgDrawerSettings")
        v = QVBoxLayout(box)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(5)

        def head(t):
            h = lab(t, "h3")
            h.setStyleSheet("color:#7fd8ff;font-size:13px;font-weight:900;letter-spacing:1px;")
            v.addWidget(h)

        # Edge theme (registry-driven: every theme in dash_theme.THEMES gets a button)
        head("EDGE THEME")
        tg = QGridLayout()
        tg.setSpacing(6)
        tg.setContentsMargins(0, 0, 4, 0)
        self.themeBtns = {}
        themes = [t for t in THM.choice_ids() if t != THM.AUTO]
        for i, tid in enumerate(themes):
            b = Btn(THM.theme_label(tid), cut=6.0)
            b.setObjectName("themeBtn")
            b.setMinimumHeight(48)
            b.setMinimumWidth(0)
            b.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)   # equal columns whatever the label length
            b.setStyleSheet("#themeBtn{font-size:16px;font-weight:900;letter-spacing:1px;}"
                            "#themeBtn[st=\"cyan\"]{color:#04121c;}")
            b.clicked.connect(lambda _=False, t=tid: self.set_edge_theme(t))
            tg.addWidget(b, i // self.THEME_COLS, i % self.THEME_COLS)
            self.themeBtns[tid] = b
        if THM.AUTO in THM.choice_ids():
            b = Btn(THM.AUTO_LABEL, cut=6.0)
            b.setObjectName("themeBtn")
            b.setMinimumHeight(48)
            b.setMinimumWidth(0)
            b.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
            b.setStyleSheet("#themeBtn{font-size:16px;font-weight:900;letter-spacing:1px;}"
                            "#themeBtn[st=\"cyan\"]{color:#04121c;}")
            b.clicked.connect(lambda _=False, t=THM.AUTO: self.set_edge_theme(t))
            rows = (len(themes) + self.THEME_COLS - 1) // self.THEME_COLS
            tg.addWidget(b, rows, 0, 1, self.THEME_COLS)     # full-width row under the theme grid
            self.themeBtns[THM.AUTO] = b
        for c in range(self.THEME_COLS):
            tg.setColumnStretch(c, 1)
            tg.setColumnMinimumWidth(c, 0)
        v.addLayout(tg)
        self.themeNote = lab("", "dim")
        self.themeNote.setWordWrap(True)
        self.themeNote.hide()
        v.addWidget(self.themeNote)
        self._refresh_theme_buttons()
        self._refresh_drawer_theme()

        # Speed Wall
        head("SPEED WALL")
        r1 = QHBoxLayout()
        r1.setSpacing(6)
        self.swHolder.layout().removeWidget(self.calib)
        self.swHolder.layout().removeWidget(self.wallSet)
        for b in (self.calib, self.wallSet):
            b.setFixedHeight(38)
            r1.addWidget(b, 1)
        v.addLayout(r1)
        r2 = QHBoxLayout()
        r2.setSpacing(6)
        self.swHolder.layout().removeWidget(self.thr)
        self.swHolder.layout().removeWidget(self.thrV)
        wl = lab("WALL WARN", "dim")
        r2.addWidget(wl, 0)
        self.thr.setMinimumHeight(30)
        r2.addWidget(self.thr, 1)
        r2.addWidget(self.thrV, 0)
        v.addLayout(r2)

        # Countermeasures config
        head("COUNTERMEASURES")
        r3 = QHBoxLayout()
        r3.setSpacing(6)
        for k in ("decoy_burst_down", "decoy_burst_up"):
            b = self.cmBurst[k]
            self.cmSubHolder.layout().removeWidget(b)
            b.setMinimumHeight(36)
            b.setMaximumHeight(38)
            r3.addWidget(b, 1)
        v.addLayout(r3)
        r4 = QHBoxLayout()
        r4.setSpacing(6)
        r4.addWidget(lab("CM PRESET", "dim"), 0)
        dn = self._small_btn("−")
        dn.clicked.connect(lambda: self._cm_preset_step(-1))
        self.cmPresetV = lab("3", "cfgvol")
        self.cmPresetV.setAlignment(Qt.AlignCenter)
        self.cmPresetV.setStyleSheet("color:#dff6ff;font-size:18px;font-weight:900;")
        up = self._small_btn("+")
        up.clicked.connect(lambda: self._cm_preset_step(1))
        r4.addWidget(dn, 0)
        r4.addWidget(self.cmPresetV, 1)
        r4.addWidget(up, 0)
        self.cmPresetDn, self.cmPresetUp = dn, up
        v.addLayout(r4)

        # Overlay opacity
        head("OVERLAY OPACITY")
        r5 = QHBoxLayout()
        r5.setSpacing(6)
        self.ovOpacity = QSlider(Qt.Horizontal)
        self.ovOpacity.setRange(25, 100)
        self.ovOpacity.setFocusPolicy(Qt.NoFocus)
        self.ovOpacity.setMinimumHeight(30)
        cur_op = None
        mgr = getattr(self, "overlays", None)
        if mgr is not None:
            cur_op = mgr.layout.get("opacity")
        if cur_op is None:
            cur_op = prefs.get("overlay_opacity", 0.82)
        try:
            cur_op = float(cur_op)
        except (TypeError, ValueError):
            cur_op = 0.82
        self.ovOpacity.setValue(int(round(max(0.25, min(1.0, cur_op)) * 100)))
        self.ovOpacityV = lab(f"{self.ovOpacity.value()}%", "dim")
        self.ovOpacity.valueChanged.connect(self._overlay_opacity_changed)
        r5.addWidget(self.ovOpacity, 1)
        r5.addWidget(self.ovOpacityV, 0)
        v.addLayout(r5)

        # BFS separation alarm
        head("BFS SEPARATION ALARM")
        r6 = QHBoxLayout()
        r6.setSpacing(6)
        sd = self._small_btn("−")
        sd.clicked.connect(lambda: self._bfs_sep_step(-0.1))
        self.bfsSepV = lab("", "cfgvol")
        self.bfsSepV.setAlignment(Qt.AlignCenter)
        self.bfsSepV.setStyleSheet("color:#dff6ff;font-size:17px;font-weight:900;")
        su = self._small_btn("+")
        su.clicked.connect(lambda: self._bfs_sep_step(0.1))
        self.bfsSepBtn = Btn("ALARM ON", "on", cut=5.0)
        self.bfsSepBtn.setFixedHeight(36)
        self.bfsSepBtn.clicked.connect(self._bfs_sep_toggle)
        r6.addWidget(sd, 0)
        r6.addWidget(self.bfsSepV, 1)
        r6.addWidget(su, 0)
        r6.addWidget(self.bfsSepBtn, 1)
        self.bfsSepDn, self.bfsSepUp = sd, su
        v.addLayout(r6)

        # Target closing beep
        r7 = QHBoxLayout()
        r7.setSpacing(6)
        r7.addWidget(lab("TARGET CLOSING BEEP", "dim"), 1)
        self.closeBeepBtn = Btn("ON", "on", cut=5.0)
        self.closeBeepBtn.setFixedSize(90, 34)
        self.closeBeepBtn.clicked.connect(self._closing_beep_toggle)
        r7.addWidget(self.closeBeepBtn, 0)
        v.addLayout(r7)
        self._refresh_cfg_drawer_settings()
        return box

    def _build_drawer_theme(self):
        """Quick theme toggle for the side CONFIG drawer (the full theme row is in CONFIG > DISPLAY)."""
        box = QWidget()
        v = QVBoxLayout(box)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(5)
        h = lab("EDGE THEME", "h3")
        h.setStyleSheet("color:#7fd8ff;font-size:13px;font-weight:900;letter-spacing:1px;")
        v.addWidget(h)
        tg = QGridLayout()
        tg.setSpacing(6)
        self.drawerThemeBtns = {}
        ids = list(THM.choice_ids())
        for i, tid in enumerate(ids):
            b = Btn(THM.AUTO_LABEL if tid == THM.AUTO else THM.theme_label(tid), cut=6.0)
            b.setObjectName("themeBtn")
            b.setMinimumHeight(44)
            b.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
            b.setStyleSheet('#themeBtn{font-size:16px;font-weight:900;letter-spacing:1px;}'
                            '#themeBtn[st="cyan"]{color:#04121c;}')
            b.clicked.connect(lambda _=False, t=tid: self.set_edge_theme(t))
            tg.addWidget(b, i // 2, i % 2)
            self.drawerThemeBtns[tid] = b
        v.addLayout(tg)
        self._refresh_drawer_theme()
        return box

    def _refresh_drawer_theme(self):
        choice = getattr(self, "_theme_choice", THM.NAME)
        for tid, b in (getattr(self, "drawerThemeBtns", None) or {}).items():
            b.set_base("cyan" if tid == choice else "")

    def _trim_drawer_settings(self):
        """Side CONFIG drawer keeps only the theme grid; the other drawer settings move to CONFIG > ADVANCED."""
        box = self.cfgDrawerSettings
        lay = box.layout()
        section = None
        for i in range(lay.count()):
            it = lay.itemAt(i)
            w = it.widget()
            if w is not None and isinstance(w, QLabel) and w.objectName() == "h3":
                section = w.text().strip().upper()
            if section is None or section == "EDGE THEME":
                continue
            if w is not None:
                w.hide()
            elif it.layout() is not None:
                self._hide_layout_items(it.layout())

    def _hide_layout_items(self, lay):
        for i in range(lay.count()):
            it = lay.itemAt(i)
            if it.widget() is not None:
                it.widget().hide()
            elif it.layout() is not None:
                self._hide_layout_items(it.layout())

    def _refresh_cfg_drawer_settings(self):
        if not hasattr(self, "bfsSepV"):
            return
        self.bfsSepV.setText(f"{self.bfsSepKm:.2f} km")
        self.bfsSepBtn.setText("ALARM ON" if self.bfsSepOn else "MUTED")
        self.bfsSepBtn.set_base("on" if self.bfsSepOn else "off")
        self.closeBeepBtn.setText("ON" if self.closingBeepOn else "OFF")
        self.closeBeepBtn.set_base("on" if self.closingBeepOn else "off")
        dc = {}
        try:
            dc = (getattr(self, "extras", None) or {}).get("decoy") or {}
        except Exception:
            dc = {}
        self.cmPresetV.setText(str(int(dc.get("default_burst") or getattr(self, "_cm_preset", 3) or 3)))

    def _cm_preset_step(self, d):
        dc = (getattr(self, "extras", None) or {}).get("decoy") or {}
        cur = int(dc.get("default_burst") or getattr(self, "_cm_preset", 3) or 3)
        self._cm_preset = max(1, min(10, cur + d))
        self.cmPresetV.setText(str(self._cm_preset))
        try:
            self.extras_call("/api/extras/settings", {"decoy": {"default_burst": self._cm_preset}})
        except Exception:
            pass

    def _overlay_opacity_changed(self, val):
        frac = max(0.25, min(1.0, val / 100.0))
        self.ovOpacityV.setText(f"{int(val)}%")
        self._cfg_save(overlay_opacity=round(frac, 3))
        mgr = getattr(self, "overlays", None)
        if mgr is not None:
            try:
                mgr.set_opacity(frac)
                mgr.save()
            except Exception:
                pass
        page = getattr(getattr(self, "config", None), "overlayPage", None)
        if page is not None:
            try:
                page.refresh()
            except Exception:
                pass

    def set_overlay_opacity(self, frac):
        self.ovOpacity.setValue(int(round(max(0.25, min(1.0, float(frac))) * 100)))

    def _bfs_sep_step(self, d):
        self.bfsSepKm = bfsm.clamp_sep_km(round(self.bfsSepKm + d + 1e-9, 2))
        self._cfg_save(bfs_sep_km=self.bfsSepKm)
        self._refresh_cfg_drawer_settings()
        self._refresh_bfs()

    def _bfs_sep_toggle(self):
        self.bfsSepOn = not self.bfsSepOn
        self._cfg_save(bfs_sep_alarm=self.bfsSepOn)
        self._refresh_cfg_drawer_settings()
        self._refresh_bfs()

    def _closing_beep_toggle(self):
        self.closingBeepOn = not self.closingBeepOn
        self._cfg_save(closing_beep=self.closingBeepOn)
        self._refresh_cfg_drawer_settings()

    # ---- QRF / MAYDAY pins on NAV + mini radar
    def apply_qrf_pins(self, snap):
        snap = snap if isinstance(snap, dict) else {}
        self.qrfPins = [q for q in (snap.get("pins") or []) if isinstance(q, dict)]
        self.qrfPinsDemo = bool(snap.get("demo"))
        self._refresh_qrf_pins()

    def active_qrf_pins(self) -> list:
        """Non-dismissed, unexpired QRF pins enriched with distance, bearing and nearest QT marker."""
        import time as _t
        pins = list(getattr(self, "qrfPins", None) or [])
        if not pins and getattr(self, "probe", False) and not getattr(self, "_qrf_demo_off", False):
            try:
                import org_relay as _orgm
                pins = _orgm.demo_qrf_pins()
            except Exception:
                pins = []
        now = _t.time()
        dismissed = getattr(self, "qrfDismissed", None)
        if dismissed is None:
            dismissed = self.qrfDismissed = set()
        vg = self.vg if isinstance(getattr(self, "vg", None), dict) else {}
        v = vg_values(vg) if vg else {}
        slat, slon = vg_num(v.get("spot.lat_deg")), vg_num(v.get("spot.lon_deg"))
        try:
            R = nav_radius_m(vg) if vg else 1_000_000.0
        except Exception:
            R = 1_000_000.0
        out = []
        for q in pins:
            if str(q.get("id")) in dismissed:
                continue
            exp = q.get("expires")
            if exp is not None and now >= float(exp):
                continue
            la, lo = vg_num(q.get("lat")), vg_num(q.get("lon"))
            if la is None or lo is None:
                continue
            e = dict(q)
            if slat is not None and slon is not None:
                try:
                    import bfs as _bfs
                    d = _bfs._gc(slat, slon, la, lo, R)
                    e["distance_m"] = d
                    e["distance_text"] = f"{d / 1000.0:.1f} km" if d >= 1000 else f"{int(round(d))} m"
                    e["bearing_deg"] = _bfs._bearing(slat, slon, la, lo)
                except Exception:
                    pass
            best, bd = None, None
            for m in (vg.get("qt_markers") or []):
                if not isinstance(m, dict):
                    continue
                mla, mlo = vg_num(m.get("lat")), vg_num(m.get("lon"))
                if mla is None or mlo is None:
                    continue
                try:
                    import bfs as _bfs
                    dd = _bfs._gc(la, lo, mla, mlo, R)
                except Exception:
                    continue
                if bd is None or dd < bd:
                    best, bd = m, dd
            if best is not None:
                e["nearest_qt"] = str(best.get("name") or "")
                e["nearest_qt_km"] = round(bd / 1000.0, 1)
            if exp is not None:
                e["expires_in_s"] = max(0.0, float(exp) - now)
            out.append(e)
        return out

    def dismiss_qrf_pin(self, pid):
        if getattr(self, "qrfDismissed", None) is None:
            self.qrfDismissed = set()
        self.qrfDismissed.add(str(pid))
        if getattr(self, "probe", False):
            self._qrf_demo_off = True
        self._refresh_qrf_pins()

    def _refresh_qrf_pins(self):
        panel = getattr(self, "navPanel", None)
        if panel is not None and hasattr(panel, "refresh_qrf_card"):
            try:
                panel.refresh_qrf_card()
                panel.map.update()
            except Exception:
                pass
        mm = getattr(self, "miniMap", None)
        if mm is not None:
            mm.update()
        self._refresh_fps_map_overlay()
        sp = getattr(self, "squadPanel", None)
        if sp is not None:
            sp.set_pins(self.active_qrf_pins())
        t = getattr(self, "_qrfPinTimer", None)
        if self.active_qrf_pins():
            if t is None:
                self._qrfPinTimer = t = QTimer(self)
                t.setInterval(500)
                t.timeout.connect(self._refresh_qrf_pins)
            if not t.isActive():
                t.start()
        elif t is not None:
            t.stop()

    # ---- Blue-Force Squadron board
    def apply_bfs(self, snap):
        self.bfsData = snap if isinstance(snap, dict) else None
        self._refresh_bfs()

    def _bfs_own(self):
        own = {}
        vg = getattr(self, "vg", None) or {}
        spot = vg.get("spot") if isinstance(vg, dict) else None
        if isinstance(spot, dict):
            own.update({"lat": spot.get("lat_deg"), "lon": spot.get("lon_deg"),
                        "alt_m": spot.get("alt_m"), "body": spot.get("body_name") or ""})
        data = getattr(self, "bfsData", None) or {}
        if isinstance(data.get("own"), dict):
            for k, v in data["own"].items():
                if v is not None and (own.get(k) is None):
                    own[k] = v
        try:
            h = self._hdg_now()
            if h is not None:
                own["hdg"] = h
        except Exception:
            pass
        return own

    def _refresh_bfs(self):
        board = getattr(self, "bfsBoard", None)
        if board is None:
            return
        data = getattr(self, "bfsData", None)
        if self.probe and (not data or data.get("demo")):
            data = bfsm.demo_snapshot()
        members = list((data or {}).get("members") or [])
        members = [m for m in members if not m.get("mine")]
        summary = bfsm.build_rows(self._bfs_own(), members, getattr(self, "bfsSepKm", bfsm.SEP_DEFAULT_KM))
        self.bfsSummary = summary
        board.set_rows(summary, getattr(self, "bfsSepOn", True))
        self._sync_bfs_space()
        if not self.probe and self.bfsAlarm.update(summary["separated"], getattr(self, "bfsSepOn", True)):
            bfsm.play(bfsm.separation_wav())
            self.bfsAlarmCount = getattr(self, "bfsAlarmCount", 0) + 1

    def _sync_bfs_space(self):
        """No wingmen: squadron board collapses to one line and the QUANTUM / location card grows into
        the freed space. Wingmen present: board expands back to its full rows."""
        b, nc = getattr(self, "bfsBoard", None), getattr(self, "navCard", None)
        stack = getattr(self, "_centerStack", None)
        if b is None or nc is None or stack is None:
            return
        empty = not b.rows
        if empty == getattr(self, "_bfs_collapsed", None):
            return
        self._bfs_collapsed = empty
        b.collapsed = empty
        if empty:
            b.setMinimumHeight(BfsBoard.COLLAPSED_H)
            b.setMaximumHeight(BfsBoard.COLLAPSED_H)
            nc.setMaximumHeight(16777215)
            stack.setStretchFactor(nc, 6)
            stack.setStretchFactor(b, 0)
        else:
            b.setMinimumHeight(120)
            b.setMaximumHeight(16777215)
            nc.setMaximumHeight(130)
            stack.setStretchFactor(nc, 0)
            stack.setStretchFactor(b, 6)
        b.update()
        nc.update()

    def _bfs_flash_tick(self):
        b = getattr(self, "bfsBoard", None)
        if b is None or b.isHidden():
            return
        b.flash_on = not b.flash_on
        if any(r.get("badge_kind") in ("locked", "critical") or r.get("separated") for r in b.rows) or b.summary.get("separated"):
            b.update()

    # ---- modes drawer contents
    def _mode_entries(self):
        out = [("FLIGHT", "FLIGHT", lambda: self.set_view_mode("FLIGHT")),
               ("NAV", "NAV", lambda: self.set_view_mode("NAV")),
               ("MINING", "MINING", lambda: self.set_view_mode("MINING")),
               ("FPS", "FPS · ON FOOT", lambda: self.set_view_mode("FPS"))]
        if getattr(self, "tacPanel", None) is not None:
            out.append(("TACTICAL", "TACTICAL", lambda: self._open_tac_tab("tactical")))
            out.append(("UEX", "CARGO / UEX", lambda: self._open_tac_tab("uex")))
        if getattr(self, "shardsPanel", None) is not None:
            out.append(("SHARDS", "SHARDS", lambda: self._open_panel_exclusive("shardsPanel")))
        return out

    def _hide_floating_panels(self, keep=None):
        for name in ("tacPanel", "shardsPanel", "orgPanel", "sessionPanel"):
            pn = getattr(self, name, None)
            if pn is not None and name != keep and not pn.isHidden():
                pn.hide()

    def _open_panel_exclusive(self, name):
        self._hide_floating_panels(keep=name)
        pn = getattr(self, name, None)
        if pn is not None and pn.isHidden():
            pn.toggle()
        self._refresh_home_btn()

    def _open_tac_tab(self, tab):
        self._open_panel_exclusive("tacPanel")
        try:
            self.tacPanel.show_tab(tab)
        except Exception:
            pass
        self._tac_tab = tab

    def _active_mode_key(self):
        tac = getattr(self, "tacPanel", None)
        if tac is not None and not tac.isHidden():
            return "UEX" if getattr(self, "_tac_tab", "tactical") == "uex" else "TACTICAL"
        sp = getattr(self, "shardsPanel", None)
        if sp is not None and not sp.isHidden():
            return "SHARDS"
        try:
            return self.view_mode()
        except Exception:
            return "FLIGHT"

    def _add_ship_toggles_to_modes(self):
        """SHIP TOGGLES left CONFIG; they are ship controls, so they live in the MODES (ship) drawer."""
        cfg = getattr(self, "config", None)
        page = None
        if cfg is not None:
            nav = getattr(cfg, "navBtns", {}) or {}
            page = getattr(cfg, "shipPage", None)
        if page is None:
            return
        try:
            cfg.stack.removeWidget(page)
        except Exception:
            pass
        page.setParent(self.modesDrawer)
        self.modesDrawer.layout().addWidget(page, 0)
        self.modesShipToggles = page
        if page.layout() is not None:
            page.layout().setContentsMargins(0, 10, 0, 0)   # clear of the last mode button
        page.show()

    def _rebuild_modes_drawer(self):
        lay = self._modes_list
        self._clear_layout(lay)
        self.modeDrawerBtns = {}
        act = self._active_mode_key()
        for key, label, fn in self._mode_entries():
            b = self._drawer_btn(("● " if key == act else "") + label, 64)
            if key == act:
                b.set_base("mining" if key == "MINING" else "cyan")
            b.clicked.connect(lambda _=False, k=key, f=fn: self._pick_mode(k, f))
            lay.addWidget(b)
            self.modeDrawerBtns[key] = b

    def _pick_mode(self, key, fn):
        self.set_drawer("modes", False)
        if key in ("FLIGHT", "NAV", "MINING", "FPS"):
            self._hide_floating_panels()
        fn()
        self.dirty = True
        self._refresh_home_btn()

    # ------------------------------------------------------------ FPS upgrade: in-game minimap overlay
    def _fps_map_mgr(self):
        mgr = getattr(self, "overlays", None)
        if mgr is None or ov is None or "fpsmap" not in ov.KINDS:
            return None
        return mgr

    def _fps_on_foot(self) -> bool:
        try:
            return self.m.locomotion() in ("ON_FOOT", "EVA")
        except Exception:
            return False

    def fps_map_overlay_visible(self) -> bool:
        mgr = self._fps_map_mgr()
        if mgr is None:
            return False
        w = mgr.windows.get("fpsmap")
        return bool(w is not None and w.isVisible())

    def _fps_map_overlay_wanted(self) -> bool:
        mgr = self._fps_map_mgr()
        if mgr is None:
            return False
        foot = self._fps_on_foot()
        if not foot:
            self._fps_map_auto_off = False          # leaving on-foot clears a manual "off" of the auto overlay
        if hasattr(mgr, "is_chosen") and not mgr.is_chosen("fpsmap"):
            return False
        if mgr.is_enabled("fpsmap"):
            return True
        auto = bool(mgr.layout.get("fps_map_auto_foot"))
        return auto and foot and not getattr(self, "_fps_map_auto_off", False)

    def _show_fps_map_overlay(self, on: bool):
        mgr = self._fps_map_mgr()
        if mgr is None:
            return
        if on:
            w = mgr.window("fpsmap")
            if not getattr(w, "_fps_wired", False):
                w._fps_wired = True
                try:
                    w.closeRequested.disconnect()
                except Exception:
                    pass
                w.closeRequested.connect(lambda _k: self.set_fps_map_overlay(False))
                w.userClosed.connect(lambda: self.set_fps_map_overlay(False))
            if not w.isVisible():
                g = ov.clamp_geometry("fpsmap", mgr.layout["overlays"]["fpsmap"], mgr._screens)
                mgr.layout["overlays"]["fpsmap"].update(g)
                w.setGeometry(g["x"], g["y"], g["w"], g["h"])
                w.set_opacity_level(mgr.layout["opacity"])
                w.show()
                w.raise_()
                w.set_locked(mgr.layout["locked"])
            self._refresh_fps_map_overlay()
        else:
            w = mgr.windows.get("fpsmap")
            if w is not None and w.isVisible():
                w.hide()

    def sync_fps_map_overlay(self):
        """Apply manual state + optional auto-show on foot, and keep the MAP button label in sync."""
        mgr = self._fps_map_mgr()
        if mgr is None:
            return
        try:
            self._show_fps_map_overlay(self._fps_map_overlay_wanted())
        except Exception as ex:
            log(f"fps minimap overlay: {ex}")
        self._fps_map_btn_state()

    def set_fps_map_overlay(self, on: bool, report: bool = True):
        mgr = self._fps_map_mgr()
        if mgr is None:
            return False
        on = bool(on)
        if on and hasattr(mgr, "is_chosen") and not mgr.is_chosen("fpsmap"):
            self.toast(L("FPS MINIMAP is OFF in CONFIG → POP-OUT OVERLAYS."))
            on = False
        mgr.layout["overlays"]["fpsmap"]["enabled"] = on
        if not on and bool(mgr.layout.get("fps_map_auto_foot")) and self._fps_on_foot():
            self._fps_map_auto_off = True
        if on:
            self._fps_map_auto_off = False
        mgr._changed()
        self.sync_fps_map_overlay()
        if report:
            self._report_fps_map_overlay()
        return self.fps_map_overlay_visible()

    def toggle_fps_map(self):
        self.set_fps_map_overlay(not self.fps_map_overlay_visible())

    def _report_fps_map_overlay(self):
        mgr = self._fps_map_mgr()
        try:
            self.send({"type": "fps_map_overlay_state", "on": self.fps_map_overlay_visible(),
                       "auto_foot": bool(mgr.layout.get("fps_map_auto_foot")) if mgr is not None else False})
        except Exception:
            pass

    def apply_fps_map_overlay_cmd(self, m: dict):
        """Bridge command from the Kindle / browser MAP button (or a state sync)."""
        cmd = str(m.get("cmd") or "")
        if cmd == "toggle":
            self.set_fps_map_overlay(not self.fps_map_overlay_visible())
        elif cmd == "set":
            self.set_fps_map_overlay(bool(m.get("on")))
        else:
            self._report_fps_map_overlay()
        self._fps_map_btn_state()

    def _fps_map_btn_state(self):
        b = getattr(self, "fpsMapBtn", None)
        if b is not None:
            on = self.fps_map_overlay_visible()
            txt = L("MAP OVERLAY ON") if on else L("MAP OVERLAY OFF")
            if b.text() != txt:
                b.setText(txt)
            try:
                b.set_st("on" if on else "cyan")
            except Exception:
                pass

    def _refresh_fps_map_overlay(self):
        mgr = self._fps_map_mgr()
        if mgr is None:
            return
        w = mgr.windows.get("fpsmap")
        if w is not None and w.isVisible():
            try:
                w.refresh(self.vg, self._hdg_now())
            except Exception as ex:
                log(f"fps minimap refresh: {ex}")

    def open_nav_from_mini(self):
        self.close_drawers()
        self._hide_floating_panels()
        self.set_view_mode("NAV")

    def go_flight_home(self):
        self.close_drawers(("config", "modes", "power", "log"))
        self._hide_floating_panels()
        for pn in (getattr(self, "config", None), getattr(self, "presetPanel", None)):
            if pn is not None and not pn.isHidden():
                pn.hide()
        self.set_view_mode("FLIGHT")
        self._refresh_home_btn()

    def _refresh_home_btn(self):
        hb = getattr(self, "homeBtn", None)
        if hb is None:
            return
        try:
            away = self._active_mode_key() != "FLIGHT"
        except Exception:
            away = False
        if hb.isVisible() != away:
            hb.setVisible(away)

    # ---- combat log overlay helpers
    def _combat_sig(self):
        c = getattr(self, "combat", None) or {}
        evs = c.get("events") or []
        return tuple((e.get("kind"), e.get("ts_unix")) for e in evs if isinstance(e, dict))

    def _note_combat_events(self):
        sig = self._combat_sig()
        if self._combat_seen_sig is None:
            self._combat_seen_sig = sig
        elif sig != self._combat_seen_sig:
            if not self._drawer_open.get("log"):
                old = set(self._combat_seen_sig)
                self._combat_new += sum(1 for s in sig if s not in old)
            self._combat_seen_sig = sig
        self._refresh_log_btn()
        self._refresh_death_location()

    def _refresh_log_btn(self):
        b = getattr(self, "logBtn", None)
        if b is None:
            return
        n = int(getattr(self, "_combat_new", 0) or 0)
        txt = L("LOG") + (f"  ●{n}" if n > 0 and not self._drawer_open.get("log") else "")
        if b.text() != txt:
            b.setText(txt)
        if n > 0 and not self._drawer_open.get("log"):
            b.set_base("warn")

    def _refresh_death_location(self):
        dl_lbl = getattr(self, "deathLocLbl", None)
        if dl_lbl is None:
            return
        c = getattr(self, "combat", None) or {}
        dl = c.get("death_location") if isinstance(c, dict) else None
        lines = []
        if isinstance(dl, dict) and dl.get("ts_unix"):
            age = time.time() - float(dl.get("ts_unix") or 0)
            if -60 <= age <= 1800:
                head = L("SHIP LOST") if dl.get("kind") == "ship_loss" else L("DIED")
                where = dl.get("location") or dl.get("body") or ""
                lines.append(f"☠ {L('DEATH LOCATION')} · {head}" + (f" @ {where}" if where else ""))
                bits = []
                if dl.get("scar"):
                    bits.append(f"SCAR {dl['scar']}")
                if dl.get("lat") is not None and dl.get("lon") is not None:
                    try:
                        bits.append(f"LAT {float(dl['lat']):.4f}  LON {float(dl['lon']):.4f}")
                    except (TypeError, ValueError):
                        pass
                if dl.get("nearest_poi"):
                    bits.append(f"POI {dl['nearest_poi']}")
                if dl.get("zone"):
                    bits.append(str(dl["zone"]))
                bits.append(time.strftime("%H:%M", time.localtime(float(dl["ts_unix"]))))
                lines.append(" · ".join(bits))
        txt = "<br>".join(CombatLogPanel._esc(x) for x in lines)
        if dl_lbl.text() != txt:
            dl_lbl.setText(txt)
        dl_lbl.setVisible(bool(lines))

    # ---- placement
    def _place_drawers(self):
        if not hasattr(self, "configTab"):
            return
        W, H = self.width(), self.height()
        top = self.hdrw.geometry().bottom() + 6 if self.hdrw.height() else 52
        tw = self.EDGE_TAB_W - 4
        # Edge tabs are 50% taller than the original 300 px cap (playtest request 2026-12-27),
        # still centered in the band below the top bar and never clipped at the bottom.
        base_th = min(300, max(160, H - top - 40))
        th = min(int(round(base_th * 1.5)), max(60, H - top - 12))
        ty = top + max(0, (H - top - th) // 2)
        self.configTab.setGeometry(2, ty, tw, th)
        self.modesTab.setGeometry(W - tw - 2, ty, tw, th)
        dw = 400
        self.configDrawer.setGeometry(self.EDGE_TAB_W + 4, top, dw, H - top - 8)
        self.modesDrawer.setGeometry(W - self.EDGE_TAB_W - 4 - dw, top, dw, H - top - 8)
        # POWER pop-out: over the left column, beside the presets
        lp = self.leftPanel
        g = lp.geometry()
        org_ = lp.mapTo(self, lp.rect().topLeft())
        self.powerDrawer.setGeometry(org_.x(), org_.y(), max(560, g.width() + 40), g.height())
        lw = 760
        self.logOverlay.setGeometry(W - self.EDGE_TAB_W - 8 - lw, top, lw, H - top - 8)
        for t in (self.configTab, self.modesTab):
            t.raise_()

    def _raise_drawers(self):
        for w in (getattr(self, "powerDrawer", None), getattr(self, "logOverlay", None),
                  getattr(self, "configDrawer", None), getattr(self, "modesDrawer", None),
                  getattr(self, "configTab", None), getattr(self, "modesTab", None)):
            if w is not None and not w.isHidden():
                w.raise_()

    def _refresh_drawer_chrome(self):
        """Called from render(): keep relocated header buttons hidden, update badges/pills/mini map."""
        if not hasattr(self, "configTab"):
            return
        for w in self._hdr_moved:
            if not w.isHidden():
                w.hide()
        for name in ("orgBtn", "tacBtn"):
            b = getattr(self, name, None)
            if b is not None and not b.isHidden():
                b.hide()
        live = False
        try:
            live = bool(self.m.live())
        except Exception:
            pass
        txt = L("LIVE") if live else L("NO SIGNAL")
        if self.liveBadge.text() != txt:
            self.liveBadge.setText(txt)
        css = ("color:#04140c;background:#2de88a;border:1px solid #8dffbf;" if live else
               "color:#ffc2c6;background:#3b0912;border:1px solid #ff3b4e;")
        css += "font-weight:900;padding:1px 10px;border-radius:3px;"
        if self.liveBadge.styleSheet() != css:
            self.liveBadge.setStyleSheet(css)
        self._refresh_shard_pill()
        self._refresh_home_btn()
        act = self._active_mode_key()
        mt_ = "\n".join(L("MODES"))          # vertical letters, never clipped by the slim edge tab
        if self.modesTab.text() != mt_:
            self.modesTab.setText(mt_)
        self.modesTab.set_base("mining" if act == "MINING" else "cyan")
        if self.miniMap is not None:
            on_flight = self.flightWrap.isVisible() or not self.flightWrap.isHidden()
            if self.miniMap.vg is not self.vg or True:
                self.miniMap.set_vg(self.vg, self._hdg_now())
        if self._drawer_open.get("log"):
            self._refresh_death_location()
        self._refresh_bfs()
        if hasattr(self, "cmPresetV"):
            self._refresh_cfg_drawer_settings()

    def _refresh_shard_pill(self):
        pill = getattr(self, "shardPill", None)
        if pill is None:
            return
        snap = getattr(self, "shardsData", None) or {}
        cur = snap.get("current") if isinstance(snap, dict) else None
        if not isinstance(cur, dict) or not cur.get("in_pu"):
            return
        friendly = cur.get("friendly_name") or snap.get("friendly_name")
        if friendly:
            base = pill.text()
            pre = "⛔ " if base.startswith("⛔") else ("⚠ " if base.startswith("⚠") else "")
            want = pre + str(friendly)
            if pill.text() != want:
                pill.setText(want)

    def _drawer_outside_press(self, obj, ev):
        if not hasattr(self, "_drawer_open"):
            return
        if not any(self._drawer_open.get(k) for k in ("config", "modes", "power")):
            return
        if not isinstance(obj, QWidget) or obj.window() is not self:
            return
        try:
            gp = ev.globalPosition().toPoint()
        except AttributeError:
            gp = ev.globalPos()
        pos = self.mapFromGlobal(gp)

        def inside(w):
            return w is not None and not w.isHidden() and w.geometry().contains(pos)
        if self._drawer_open.get("config") and not inside(self.configDrawer) and not inside(self.configTab):
            self.set_drawer("config", False)
        if self._drawer_open.get("modes") and not inside(self.modesDrawer) and not inside(self.modesTab):
            self.set_drawer("modes", False)
        if self._drawer_open.get("power") and not inside(self.powerDrawer) and not inside(self.powerBtn) \
                and obj is not self.powerBtn and not self.powerBtn.isAncestorOf(obj):
            self.set_drawer("power", False)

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
""" + THM.qss_extra(P))
        # Original Apex mark (web/apex-a-180.png) on every theme; only the accent colours around it follow the theme.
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
        if ev.type() == QEvent.MouseButtonPress:
            try:
                self._drawer_outside_press(obj, ev)
            except Exception:
                pass
        if obj is getattr(self, "flightWrap", None) and ev.type() in (QEvent.Resize, QEvent.Show):
            self._place_flight_ready_overlay()
        if obj is getattr(self, "shieldLeg", None) and ev.type() in (QEvent.Resize, QEvent.Show):
            self._place_shield_buttons()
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
        try:
            if getattr(self, "qrfFollow", None) is not None and self.qrfFollow.isVisible():
                self._place_qrf_followup()
        except Exception:
            pass
        super().resizeEvent(e)
        if hasattr(self, "configTab"):
            self._place_drawers()
            self._raise_drawers()
        if getattr(self, "config", None) is not None:
            self.config.reposition()
        try:
            self.sync_fps_map_overlay()
        except Exception:
            pass
        if getattr(self, "presetPanel", None) is not None and not self.presetPanel.isHidden():
            self.presetPanel.reposition()
        if getattr(self, "txOverlay", None) is not None:
            self.txOverlay.place()
        if w1 is not None:
            w1.place_all(self)
        if org_ui is not None:
            org_ui.place_all(self)
        if tactical_ui is not None:
            tactical_ui.place_all(self)
        try:
            import shard_ui
            shard_ui.place_all(self)
        except Exception:
            pass
        try:
            import cz_maps_ui
            cz_maps_ui.place_all(self)
        except Exception:
            pass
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

    # ---- keyboard typing in CONFIG text fields -------------------------------------------------
    # The dash window is created with Qt.WindowDoesNotAcceptFocus + WS_EX_NOACTIVATE and answers
    # WM_MOUSEACTIVATE / WM_POINTERACTIVATE with MA_NOACTIVATE, so Windows never gives it keyboard focus
    # (Star Citizen keeps it). A QLineEdit inside a window that cannot be activated never receives key
    # presses, which is why the Org Relay URL field could not be typed into. While a CONFIG text field is
    # being edited, typing mode temporarily lifts that: clears WS_EX_NOACTIVATE, lets the activation
    # messages through, and activates the window. It is restored as soon as the field loses focus.
    def set_typing_mode(self, on: bool, field=None):
        on = bool(on)
        if on == bool(getattr(self, "_typing_mode", False)) and not (on and field is not None):
            if on and field is not None:
                field.setFocus(Qt.MouseFocusReason)
            return
        self._typing_mode = on
        if os.name == "nt":
            try:
                import ctypes
                u = ctypes.windll.user32
                hwnd = int(self.winId())
                get = getattr(u, "GetWindowLongPtrW", u.GetWindowLongW)
                setl = getattr(u, "SetWindowLongPtrW", u.SetWindowLongW)
                get.restype = ctypes.c_ssize_t
                setl.argtypes = (ctypes.c_void_p, ctypes.c_int, ctypes.c_ssize_t)
                ex = get(ctypes.c_void_p(hwnd), GWL_EXSTYLE)
                ex = (ex & ~WS_EX_NOACTIVATE) if on else (ex | WS_EX_NOACTIVATE)
                setl(ctypes.c_void_p(hwnd), GWL_EXSTYLE, ex)
                if on:
                    u.SetForegroundWindow(ctypes.c_void_p(hwnd))
            except Exception as ex:
                log(f"typing mode: {ex}")
        if on:
            self.activateWindow()
            if field is not None:
                field.setFocus(Qt.MouseFocusReason)

    def end_typing_if_idle(self):
        """Leave typing mode unless a CONFIG text field still has focus."""
        fw = QApplication.focusWidget()
        fields = getattr(getattr(self, "config", None), "_typing_fields", []) or []
        if fw is not None and fw in fields:
            return
        if getattr(self, "_typing_mode", False):
            self.set_typing_mode(False)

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

    def _handle_win_touch_pointer(self, msg):
        """Consume WM_POINTER* touch messages directly so Windows never promotes Xeneon Edge
        taps into legacy LMB mouse clicks (which Star Citizen Raw Input reads as Fire Weapon /
        Mining Laser while Star Citizen stays focused)."""
        import ctypes, ctypes.wintypes
        from PySide6.QtGui import QMouseEvent
        u = ctypes.windll.user32
        pid = int(msg.wParam) & 0xFFFF
        ptype = ctypes.c_uint32(0)
        if not u.GetPointerType(ctypes.c_uint32(pid), ctypes.byref(ptype)):
            return False
        if ptype.value != PT_TOUCH:
            return False
        lp = int(msg.lParam)
        sx = ctypes.c_int16(lp & 0xFFFF).value
        sy = ctypes.c_int16((lp >> 16) & 0xFFFF).value
        rect = ctypes.wintypes.RECT()
        if not u.GetWindowRect(ctypes.c_void_p(int(self.winId())), ctypes.byref(rect)):
            return False
        pw = max(1, rect.right - rect.left)
        ph = max(1, rect.bottom - rect.top)
        lx = (sx - rect.left) * (self.width() / pw)
        ly = (sy - rect.top) * (self.height() / ph)
        pt = QPointF(lx, ly)
        gpt = self.mapToGlobal(pt.toPoint())
        gpf = QPointF(gpt)

        m = msg.message
        if m == WM_POINTERDOWN:
            w = self.childAt(pt.toPoint()) or self
            self._touch_ptr_id = pid
            self._touch_target = w
            try:
                ev_probe = QMouseEvent(QEvent.MouseButtonPress, pt, gpf, Qt.LeftButton, Qt.LeftButton, Qt.NoModifier)
                self._drawer_outside_press(w, ev_probe)
            except Exception:
                pass
            lpt = QPointF(w.mapFrom(self, pt.toPoint()))
            ev = QMouseEvent(QEvent.MouseButtonPress, lpt, gpf, Qt.LeftButton, Qt.LeftButton, Qt.NoModifier)
            QApplication.sendEvent(w, ev)
            return True

        if getattr(self, "_touch_ptr_id", None) != pid:
            return True

        w = getattr(self, "_touch_target", None)
        if w is not None:
            try:
                import shiboken6
                if not shiboken6.isValid(w):
                    w = None
            except Exception:
                pass
        if m == WM_POINTERUPDATE:
            if w is not None:
                lpt = QPointF(w.mapFrom(self, pt.toPoint()))
                ev = QMouseEvent(QEvent.MouseMove, lpt, gpf, Qt.NoButton, Qt.LeftButton, Qt.NoModifier)
                QApplication.sendEvent(w, ev)
            return True

        if m in (WM_POINTERUP, WM_POINTERCAPTURECHANGED):
            self._touch_ptr_id = None
            self._touch_target = None
            if w is not None:
                lpt = QPointF(w.mapFrom(self, pt.toPoint()))
                ev = QMouseEvent(QEvent.MouseButtonRelease, lpt, gpf, Qt.LeftButton, Qt.NoButton, Qt.NoModifier)
                QApplication.sendEvent(w, ev)
            return True
        return False

    def nativeEvent(self, eventType, message):
        if os.name == "nt" and bytes(eventType) == b"windows_generic_MSG":
            try:
                import ctypes.wintypes
                msg = ctypes.wintypes.MSG.from_address(int(message))
                r = activate_reply(msg.message)
                if r[0] and not getattr(self, "_typing_mode", False):
                    return r
                if msg.message in (WM_POINTERDOWN, WM_POINTERUPDATE, WM_POINTERUP, WM_POINTERCAPTURECHANGED):
                    if self._handle_win_touch_pointer(msg):
                        return True, 0
            except Exception:
                pass
        return False, 0

    # ------------------------------------------------------------------ io

    # ---------------------------------------------------------- 5.0 batch extras
    def set_ui_language(self, code):
        """CONFIG language button: switch live, save to the bridge (dash_extras.json), fall back to the file."""
        code = str(code or "auto").lower()
        self._lang_pref = code
        if i18n is not None:
            i18n.set_language(code)
        self.extras["language"] = code
        self.retranslate()

        def saved(res):
            if not (isinstance(res, dict) and res.get("ok")):
                try:
                    f = Path(__file__).resolve().parent / "dash_extras.json"
                    d = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
                    d["language"] = code
                    f.write_text(json.dumps(d, indent=1), encoding="utf-8")
                except Exception:
                    pass
        self.extras_call("/api/extras/settings", {"language": code}, saved)

    def retranslate(self):
        """Re-label every widget from its current text (English or previous language) and repaint canvases."""
        app = QApplication.instance()
        widgets = list(app.allWidgets()) if app is not None else []
        for w in widgets + [self]:
            try:
                if isinstance(w, TwoLineBtn):
                    w.setText(w.primary())
                    w.update()
                elif isinstance(w, (QPushButton, QLabel)):
                    txt = w.text()
                    new = L(txt)
                    if new != txt:
                        if isinstance(w, I18nLabel) or isinstance(w, Btn):
                            w.setText(txt)          # hooks translate
                        else:
                            w.setText(new)
                if isinstance(w, QWidget):
                    w.update()
            except RuntimeError:
                pass
        cfg = getattr(self, "config", None)
        if cfg is not None:
            try:
                cfg.refresh_language_buttons()
                cfg.refresh_extras()
            except Exception:
                pass
        try:
            self.apply_extras()
        except Exception:
            pass

    def extras_call(self, path, body=None, done=None, method=None):
        """Call a bridge extras endpoint off the UI thread; deliver the JSON back on the UI thread."""
        base = self.api_base

        def work():
            res = extras_http(base, path, body, method=method)
            try:
                QTimer.singleShot(0, self, lambda: self._extras_done(res, done))
            except RuntimeError:
                pass   # window already closed
        threading.Thread(target=work, daemon=True).start()

    def _extras_done(self, res, done):
        if isinstance(res, dict) and (res.get("afk") or res.get("decoy") or res.get("voice")):
            for k in ("afk", "decoy", "voice", "actions", "telemetry_cfg", "language", "auto_actions"):
                if k in res:
                    self.extras[k] = res[k]
            self.apply_extras()
        if done:
            done(res)

    def apply_extras(self):
        if i18n is not None and "language" in self.extras:
            pref = str(self.extras.get("language") or "auto").lower()
            if pref != getattr(self, "_lang_pref", None):
                self._lang_pref = pref
                i18n.set_language(pref)
                QTimer.singleShot(0, self, self.retranslate)
        on = bool((self.extras.get("afk") or {}).get("on"))
        self._afk_on = on
        self.afkBtn.setText("AFK ON" if on else "AFK")
        fps_afk = getattr(self, "fpsAfkBtn", None)
        if fps_afk is not None:
            fps_afk.setText("AFK ON" if on else "AFK")
        if on and not self._afk_timer.isActive():
            self._afk_timer.start(700)
        elif not on:
            self._afk_timer.stop()
            self.afkBtn.set_base("")
            if fps_afk is not None:
                fps_afk.set_base("")
        cfg = getattr(self, "config", None)
        if cfg is not None and hasattr(cfg, "refresh_extras"):
            cfg.refresh_extras()

    def _afk_tick(self):
        self._afk_pulse = not self._afk_pulse
        self.afkBtn.set_base("warn" if self._afk_pulse else "mining")
        fps_afk = getattr(self, "fpsAfkBtn", None)
        if fps_afk is not None:
            fps_afk.set_base("warn" if self._afk_pulse else "mining")

    def _thin_div(self):
        d = QFrame()
        d.setFixedHeight(1)
        d.setStyleSheet("background:#1b4a66;border:0;")
        return d

    def _make_qrf_btn(self, height):
        b = QrfHazardBtn()
        b.setObjectName("qrfBtn")
        b.setFixedHeight(height)
        b.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        b.setToolTip("QRF / MAYDAY: press and hold for 1.5 s to send your location to the org #qrf Discord channel")
        b.holdDone.connect(self.qrf_hold_done)
        b.tapped.connect(self.qrf_bar_tap)
        b.hide()
        return b

    def _qrf_buttons(self):
        return [b for b in (getattr(self, "qrfBtn", None), getattr(self, "qrfBtnFlight", None),
                            getattr(self, "qrfBtnFps", None), getattr(self, "qrfBtnLog", None)) if b is not None]

    def sync_qrf_buttons(self):
        q = getattr(self, "qrf", None) or {}
        show = bool(q.get("configured")) and bool(q.get("enabled", True))
        try:
            vm = self.view_mode()
        except Exception:
            vm = "FLIGHT"
        for b, want in ((getattr(self, "qrfBtnFlight", None), vm not in ("FPS", "MINING")),
                        (getattr(self, "qrfBtnFps", None), vm == "FPS"),
                        (getattr(self, "qrfBtn", None), vm in ("MINING", "NAV")),   # NAV hides the center column
                        (getattr(self, "qrfBtnLog", None), bool(getattr(self, "_drawer_open", {}).get("log")))):
            if b is not None and b.isVisible() != (show and want):
                b.setVisible(show and want)

    # ------------------------------------------------------------ Discord QRF / MAYDAY (1.5 s hold-to-send)
    def apply_qrf(self, q):
        if not isinstance(q, dict):
            return
        self.qrf = {**(getattr(self, "qrf", None) or {}), **q}
        self.sync_qrf_buttons()
        show = bool(self.qrf.get("configured")) and bool(self.qrf.get("enabled", True))
        if True:
            if not show and getattr(self, "_qrf_state", "idle") != "idle":
                self._qrf_reset()
        cfg = getattr(self, "config", None)
        if cfg is not None and hasattr(cfg, "refresh_qrf"):
            cfg.refresh_qrf()
        self.sync_qrf_followup()

    def _qrf_reset(self):
        self._qrf_state = "idle"
        self._qrf_timer.stop()
        mini = self._qrf_minimized()
        for b in self._qrf_buttons():
            b.reset_hold()
            b.setText(QrfHazardBtn.MINI if mini else (FP.FOOT_MAYDAY if getattr(b, "foot", False) else QrfHazardBtn.REST))
            b.set_mode("mini" if mini else "idle")
        self.sync_qrf_followup()

    def qrf_tap(self):
        """Kept for compatibility: a plain tap never sends; only a completed 1.5 s hold does."""
        return

    def qrf_hold_done_foot(self):
        """FPS MAYDAY: same flow as qrf_hold_done, STATUS prefilled ON FOOT."""
        self.qrf_hold_done(status_hint="foot")

    def qrf_hold_done(self, status_hint=""):
        st = getattr(self, "_qrf_state", "idle")
        if st == "sending":
            return
        if self._qrf_alert_open():
            # an open MAYDAY: holding the bar posts ALL CLEAR (works minimized or with the strip open)
            self._qrf_timer.stop()
            self.qrf_all_clear_from_bar()
            return
        self._qrf_timer.stop()
        self._qrf_state = "sending"
        for b in self._qrf_buttons():
            b.reset_hold()
            b.setText(L("SENDING…"))
            b.set_mode("sending")

        def done(res):
            res = res or {}
            ok = bool(res.get("ok"))
            # The send reply already carries the open-alert state. Apply it here so the
            # MAYDAY SENT panel and ALL CLEAR appear even if the websocket update is missed.
            if isinstance(res.get("qrf"), dict):
                self.apply_qrf(res["qrf"])
            for b in self._qrf_buttons():
                b.setText((L("QRF SENT") + " ✓") if ok else L("QRF FAILED"))
                b.set_mode("sent" if ok else "failed")
            self.toast(L("QRF alert sent to Discord") if ok else str(res.get("error") or res.get("message") or L("QRF FAILED")))
            self._qrf_timer.start(2500)
        body = {"test": False}
        if status_hint == "foot":
            body["status"] = "foot"
        self.extras_call("/api/qrf/send", body, done=done)

    # ------------------------------------------------------------ NB-76: after a MAYDAY - threat chips + ALL CLEAR
    QRF_CHIPS = (("ships", "SHIPS"), ("mantis", "MANTIS SNARE"), ("bunker", "BUNKER"),
                 ("foot", "ON FOOT HOSTILES"), ("recovery", "RECOVERY"))

    def _build_qrf_followup(self):
        f = QFrame(self)
        f.setObjectName("qrfFollow")
        f.setStyleSheet("QFrame#qrfFollow{background:rgba(6,14,24,242);border:2px solid #ff5a6e;border-radius:8px;}"
                        "QLabel{color:#ffd0d0;font-size:15px;font-weight:800;background:transparent;border:none;}"
                        "QPushButton{min-height:52px;font-size:16px;font-weight:800;color:#ffe9e9;"
                        "background:#3a0d14;border:2px solid #ff5a6e;border-radius:6px;padding:4px 8px;}"
                        "QPushButton:checked{background:#8a1c2a;border-color:#ffd0d0;}"
                        "QPushButton#qrfAllClear{min-height:60px;font-size:20px;color:#eafff2;"
                        "background:#0f5a30;border:2px solid #3dff9a;}")
        v = QVBoxLayout(f)
        v.setContentsMargins(12, 10, 12, 12)
        v.setSpacing(8)
        head = QHBoxLayout()
        head.setSpacing(8)
        spacer = QWidget()
        spacer.setFixedWidth(190)
        spacer.setStyleSheet("background:transparent;border:none;")
        head.addWidget(spacer)
        self.qrfFollowTitle = QLabel(L("MAYDAY SENT") + " \u2713")
        self.qrfFollowTitle.setAlignment(Qt.AlignCenter)
        head.addWidget(self.qrfFollowTitle, 1)
        self.qrfMinBtn = QPushButton("\u2581 " + L("MINIMIZE"))
        self.qrfMinBtn.setObjectName("qrfMin")
        self.qrfMinBtn.setFocusPolicy(Qt.NoFocus)
        self.qrfMinBtn.setFixedSize(190, 46)
        self.qrfMinBtn.setStyleSheet("QPushButton#qrfMin{min-height:42px;font-size:16px;font-weight:800;color:#eaf4ff;"
                                     "background:#12304a;border:2px solid #6fb6e8;border-radius:6px;}")
        self.qrfMinBtn.clicked.connect(lambda _=False: self.qrf_set_minimized(True))
        head.addWidget(self.qrfMinBtn)
        v.addLayout(head)
        self.qrfThreatLbl = QLabel(L("THREAT (optional tap)"))
        self.qrfThreatLbl.setAlignment(Qt.AlignCenter)
        v.addWidget(self.qrfThreatLbl)
        row = QHBoxLayout()
        row.setSpacing(6)
        self.qrfChips = {}
        for key, lbl in self.QRF_CHIPS:
            b = QPushButton(L(lbl))
            b.setCheckable(True)
            b.setFocusPolicy(Qt.NoFocus)
            b.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            b.clicked.connect(lambda _=False, k=key: self.qrf_threat_tap(k))
            row.addWidget(b, 1)
            self.qrfChips[key] = b
        v.addLayout(row)
        bottom = QHBoxLayout()
        bottom.setSpacing(8)
        self.qrfAllClearBtn = QPushButton("\u2705 " + L("ALL CLEAR"))
        self.qrfAllClearBtn.setObjectName("qrfAllClear")
        self.qrfAllClearBtn.setFocusPolicy(Qt.NoFocus)
        self.qrfAllClearBtn.clicked.connect(self.qrf_all_clear)
        bottom.addWidget(self.qrfAllClearBtn, 1)
        v.addLayout(bottom)
        self.qrfFollowStat = QLabel("")
        self.qrfFollowStat.setAlignment(Qt.AlignCenter)
        self.qrfFollowStat.setWordWrap(True)
        v.addWidget(self.qrfFollowStat)
        f.hide()
        self.qrfFollow = f

    def _place_qrf_followup(self):
        f = self.qrfFollow
        w = min(max(520, int(self.width() * 0.62)), max(320, self.width() - 20))
        f.setFixedWidth(w)
        f.adjustSize()
        # top strip: keeps the middle of the dash (shields, combat log, NAV) visible
        tb = getattr(self, "topBar", None)
        top = (tb.height() + 4) if tb is not None else 40      # below the server / perf info bar
        f.move(max(0, (self.width() - f.width()) // 2), top)
        f.raise_()

    def sync_qrf_followup(self):
        if getattr(self, "qrfFollow", None) is None:
            try:
                self._build_qrf_followup()
            except Exception:
                return
        a = (getattr(self, "qrf", None) or {}).get("alert") or {}
        is_open = bool(a.get("open"))
        mini = is_open and bool(a.get("minimized"))
        show = is_open and not mini
        if not is_open:
            self._qrf_threat_pending = None
            t = getattr(self, "_qrf_threat_timer", None)
            if t is not None:
                t.stop()
        st = getattr(self, "_qrf_state", "idle")
        if st == "idle":
            for b in self._qrf_buttons():
                if mini:
                    b.setText(QrfHazardBtn.MINI)
                    b.set_mode("mini")
                elif getattr(b, "_mode", "") == "mini":
                    b.setText(FP.FOOT_MAYDAY if getattr(b, "foot", False) else QrfHazardBtn.REST)
                    b.set_mode("idle")
        if show:
            can_edit = bool(a.get("can_edit"))
            self.qrfThreatLbl.setVisible(can_edit)
            for k, b in self.qrfChips.items():
                b.setVisible(can_edit)
                pend = getattr(self, "_qrf_threat_pending", None)
                b.setChecked(k == (pend if pend is not None else a.get("threat")))
            self._place_qrf_followup()
        if self.qrfFollow.isVisible() != show:
            self.qrfFollow.setVisible(show)

    QRF_THREAT_DEBOUNCE_MS = 2000

    def _qrf_alert(self):
        return (getattr(self, "qrf", None) or {}).get("alert") or {}

    def _qrf_alert_open(self):
        return bool(self._qrf_alert().get("open"))

    def _qrf_minimized(self):
        a = self._qrf_alert()
        return bool(a.get("open")) and bool(a.get("minimized"))

    def qrf_bar_tap(self):
        """A plain tap does nothing, except reopening a minimized post-MAYDAY strip."""
        if self._qrf_minimized():
            self.qrf_set_minimized(False)

    def qrf_set_minimized(self, on):
        def done(res):
            res = res or {}
            if isinstance(res.get("qrf"), dict):
                self.apply_qrf(res["qrf"])
        self.extras_call("/api/qrf/minimize", {"minimized": bool(on)}, done=done)

    def qrf_all_clear_from_bar(self):
        self._qrf_state = "sending"
        for b in self._qrf_buttons():
            b.reset_hold()
            b.setText(L("SENDING…"))
            b.set_mode("sending")

        def done(res):
            res = res or {}
            ok = bool(res.get("ok"))
            for b in self._qrf_buttons():
                b.setText((L("ALL CLEAR POSTED") + " \u2713") if ok else L("QRF FAILED"))
                b.set_mode("sent" if ok else "failed")
            self.toast(L("ALL CLEAR POSTED") if ok else str(res.get("error") or L("QRF FAILED")))
            if isinstance(res.get("qrf"), dict):
                self.qrf = {**self.qrf, **res["qrf"]}
            self._qrf_timer.start(2500)
        self.extras_call("/api/qrf/all-clear", {}, done=done)

    def qrf_threat_tap(self, key):
        """Select a threat chip; the edit is sent ~2 s after the last tap (debounced)."""
        if not self._qrf_alert_open():
            return
        if not hasattr(self, "_qrf_threat_timer"):
            self._qrf_threat_timer = QTimer(self)
            self._qrf_threat_timer.setSingleShot(True)
            self._qrf_threat_timer.timeout.connect(self._qrf_threat_flush)
        cur = self._qrf_alert().get("threat") or ""
        pend = getattr(self, "_qrf_threat_pending", None)
        # tapping the chip that is already selected (and nothing pending) returns to AUTO
        if pend is None and key == cur:
            key = "auto"
        elif pend == key:
            return
        self._qrf_threat_pending = key
        self._qrf_threat_timer.start(self.QRF_THREAT_DEBOUNCE_MS)
        self.qrfFollowStat.setText(L("UPDATING..."))
        self.sync_qrf_followup()

    def _qrf_threat_flush(self):
        want = getattr(self, "_qrf_threat_pending", None)
        if want is None:
            return
        if not self._qrf_alert_open():
            self._qrf_threat_pending = None
            return

        def done(res):
            res = res or {}
            if getattr(self, "_qrf_threat_pending", None) == want:
                self._qrf_threat_pending = None
            self.qrfFollowStat.setText(L("THREAT UPDATED") + " \u2713" if res.get("ok")
                                       else str(res.get("error") or L("QRF FAILED")))
            if isinstance(res.get("qrf"), dict):
                self.apply_qrf(res["qrf"])
        self.extras_call("/api/qrf/threat", {"threat": want}, done=done)

    def qrf_all_clear(self):
        self.qrfAllClearBtn.setEnabled(False)
        self.qrfFollowStat.setText(L("SENDING…"))

        def done(res):
            res = res or {}
            self.qrfAllClearBtn.setEnabled(True)
            if res.get("ok"):
                self.toast(L("ALL CLEAR POSTED"))
                self.qrfFollowStat.setText("")
                if isinstance(res.get("qrf"), dict):
                    self.apply_qrf(res["qrf"])
                else:
                    self.qrfFollow.hide()
            else:
                self.qrfFollowStat.setText(str(res.get("error") or L("QRF FAILED")))
        self.extras_call("/api/qrf/all-clear", {}, done=done)

    def toggle_afk(self):
        self.extras_call("/api/afk", {"on": not self._afk_on})

    # ---------------------------------------------------------- Wave 1 local features
    def wave1_save(self, patch: dict):
        """Persist Wave 1 settings inside native_dash.json (keeps every other key, incl. mode)."""
        sec = self.prefs.get("wave1") if isinstance(self.prefs.get("wave1"), dict) else {}
        sec = dict(sec)
        sec.update(patch)
        self.prefs["wave1"] = sec
        self.wave1 = sec
        save_prefs(self.prefs)

    def wave1_atc_tap(self):
        if w1 is None or getattr(self, "wave1", None) is None:
            self.action("v_atc_request")
            return
        w1.atc_tap(self)

    def wave1_toggle_mining_tools(self):
        if getattr(self, "mineTools", None) is not None:
            self.mineTools.toggle()

    def wave1_toggle_panel(self, pid):
        if dt is None:
            return
        self.wave1_save({"hidden_panels": dt.toggle_hidden(self.wave1.get("hidden_panels"), pid)})
        self.dirty = True
        if getattr(self.config, "panelsPage", None) is not None:
            self.config.panelsPage.refresh()

    def wave1_show_all_panels(self):
        self.wave1_save({"hidden_panels": []})
        self.dirty = True
        if getattr(self.config, "panelsPage", None) is not None:
            self.config.panelsPage.refresh()

    def wave1_toggle_atc(self):
        on = bool(self.wave1.get("atc_reminder", True))
        self.wave1_save({"atc_reminder": not on})
        if getattr(self.config, "panelsPage", None) is not None:
            self.config.panelsPage.refresh()

    def wave1_toggle_adaptive(self):
        on = bool(self.wave1.get("adaptive", False))
        self.wave1_save({"adaptive": not on})
        if w1 is not None:
            w1.apply_adaptive(self)
        kt = getattr(self.config, "keyTools", None)
        if kt is not None:
            kt.refresh()

    def wave1_reset_adaptive(self):
        self.wave1_save({"adaptive_counts": {}})
        if w1 is not None:
            w1.apply_adaptive(self)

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


    def _build_shield_pad(self):
        """Face buttons sit around the shield dial, which keeps its full size."""
        import shield_faces
        host = self.shieldLeg
        self.shieldFaceBtns = {}
        for face in ("FRONT", "BACK", "LEFT", "RIGHT", "TOP", "BOTTOM"):
            b = Btn(face, cut=5.0)
            b.setParent(host)
            b.setMinimumSize(44, 44)
            b.setFixedSize(74, 44)
            b.setStyleSheet("font-size:12px;font-weight:900;")
            b.clicked.connect(lambda _=False, f=face: self.send_shield_face(f))
            b.show()
            self.shieldFaceBtns[face] = b
        reset = Btn("RESET", "warn", cut=5.0)
        reset.setParent(host)
        reset.setFixedSize(72, 44)
        reset.setStyleSheet("font-size:14px;font-weight:900;")
        reset.setToolTip("Recycle shields: balance every face")
        reset.clicked.connect(lambda: self.send_shield_face("RESET"))
        reset.show()
        self.shieldResetBtn = reset
        self.shieldPadStatus = lab("", "dim")
        self.shieldPadStatus.setParent(host)
        self.shieldPadStatus.setAlignment(Qt.AlignCenter)
        self.shieldPadStatus.setWordWrap(True)
        self.shieldPadStatus.hide()
        self._shield_faces_mod = shield_faces
        host.installEventFilter(self)
        self._place_shield_buttons()
        self.refresh_shield_pad()

    def _place_shield_buttons(self):
        host = getattr(self, "shieldLeg", None)
        btns = getattr(self, "shieldFaceBtns", None)
        if host is None or not btns:
            return
        w, h = host.width(), host.height()
        bw, bh = 74, 44
        def put(btn, x, y, ww=bw, hh=bh):
            x = max(2, min(int(x), max(2, w - ww - 2)))
            y = max(2, min(int(y), max(2, h - hh - 2)))
            btn.setGeometry(x, y, ww, hh)
            btn.raise_()
        ring = getattr(host, "_shield_ring", None)
        if ring:
            cx, cy, R = ring
        else:
            cx, cy, R = w / 2.0, h / 2.0, min(w, h) * 0.32
        def on_ring(btn, ang_deg, ww=bw, hh=bh):
            a = math.radians(ang_deg)
            put(btn, cx + R * math.cos(a) - ww / 2.0, cy - R * math.sin(a) - hh / 2.0, ww, hh)
        on_ring(btns["FRONT"], 90)
        on_ring(btns["BACK"], 270)
        on_ring(btns["LEFT"], 180)
        on_ring(btns["RIGHT"], 0)
        on_ring(btns["TOP"], 45)
        on_ring(btns["BOTTOM"], 315)
        rw, rh = 72, 44
        # RESET sits under the ring, below the BACK button, so the center HULL readout stays clear.
        reset_y = cy + R + bh / 2.0 + 6.0
        put(self.shieldResetBtn, cx - rw / 2.0, reset_y, rw, rh)
        msg = getattr(self, "shieldPadStatus", None)
        if msg is not None:
            msg.setGeometry(6, 2, 110, 18)
            msg.raise_()

    def send_shield_face(self, face: str):
        import shield_faces
        action = shield_faces.SHIELD_ACTIONS[face]
        bind = shield_faces.SHIELD_BINDS[face]
        self.action(action, fallback_bind=bind)
        if hasattr(self, "shieldPadStatus"):
            self.shieldPadStatus.setText(face if face != "RESET" else "RESET")

    def refresh_shield_pad(self):
        btns = getattr(self, "shieldFaceBtns", None)
        if not btns:
            return
        import shield_faces
        levels = shield_faces.face_levels(self.m.S)
        shown = set(shield_faces.visible_faces(self.m.S))
        self.shieldLeg._shield_button_faces = shown
        for face, b in btns.items():
            b.setVisible(face in shown)
            if face in levels:
                b.setText(f"{face}\n{round(levels[face] * 100)}%")
            else:
                b.setText(face)
        self._place_shield_buttons()
        self.shieldLeg.update()
        if getattr(self, "shieldResetBtn", None) is not None:
            self.shieldResetBtn.show()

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
        self.quitBtn.setText("QUIT DASH")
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
        if getattr(self, "overlays", None) is not None:
            self.overlays.close_all()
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
        self.auto_view.manual(time.monotonic())
        if getattr(self, "auto_mining", None) is not None:
            self.auto_mining.manual()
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

    def auto_view_on(self) -> bool:
        return bool(self.prefs.get("auto_view"))

    def auto_mining_tab_on(self) -> bool:
        return bool(self.prefs.get("auto_mining_tab", True))

    def open_demo_config(self):
        if self.config.isHidden():
            self.config.open()
        try:
            self.config.show_section("pair")
        except Exception:
            pass

    def apply_demo(self, d):
        if isinstance(d, dict):
            self.demo = d
            self.dirty = True

    def refresh_tx(self, tx):
        """Remaining 5.0 telemetry extras: header pills (auto-hidden when inactive) + floating mission card."""
        vc = dm.tx_verse_clock(tx.get("verse_time_ms"))
        set_text(self.txVerse, (L("VERSE") + " " + vc) if vc else "")
        self.txVerse.setVisible(bool(vc))
        set_text(self.txArm, L("ARMISTICE"))
        self.txArm.setVisible(bool(tx.get("armistice")))
        set_text(self.txNvg, L("NVG"))
        self.txNvg.setVisible(bool(tx.get("light_amp")))
        bits = []
        tr_ = tx.get("transformation") or ""
        if tr_ and tr_ != "RETRACTED":
            col = "#2de88a" if tr_ == "DEPLOYED" else "#ffc24a"
            bits.append(f"<span style='color:#7fa8c4'>{L('WINGS')}</span> <span style='color:{col};font-weight:900'>{tr_}</span>")
        ffb = tx.get("ffb") or {}
        sh = float(ffb.get("stick_shaker") or 0.0)
        if sh > 0.05:
            n = max(1, min(8, int(round(sh * 8))))
            pulse = "#ff3b4e" if (sh > 0.6 and self.flash_on) else ("#ff7a3b" if sh > 0.6 else "#ffc24a")
            lab_ = L("STALL") if sh > 0.6 else L("BUFFET")
            bits.append(f"<span style='color:{pulse};font-weight:900'>{lab_} {'▮' * n}</span>"
                        f"<span style='color:#23384a'>{'▯' * (8 - n)}</span>")
        if float(ffb.get("gunfire") or 0.0) > 0.05:
            bits.append("<span style='color:%s;font-weight:900'>● FIRE</span>" % ("#ff9a4a" if self.flash_on else "#a8552a"))
        fl = tx.get("ifcs_extra") or {}
        seated_ship = bool(M_has_vehicle(self.m))
        if seated_ship:
            fb = []
            for key, name in dm.TX_IFCS_LABELS:
                on = bool(fl.get(key)) or (key == "adv_hud_scm" and bool(fl.get("adv_hud_nav")))
                fb.append(f"<span style='color:#9fe8ff'>{name}</span>" if on else f"<span style='color:#34506a'>{name}</span>")
            bits.append("<span style='color:#5f8aa8'>" + L("IFCS") + "</span> " + " ".join(fb))
        h = " <span style='color:#2a5573'>·</span> ".join(bits)
        if self.txFlags.text() != h:
            self.txFlags.setText(h)
        self.txFlags.setVisible(bool(bits))
        cfg_open = getattr(self, "config", None) is not None and self.config.isVisible()
        self.txOverlay.hide()      # floating mission overlay removed for now (telemetry_extras still decoded)
        if cfg_open:
            self.config.raise_()

    def refresh_pills(self):
        av = self.auto_view_on()
        if self.autoPill.isVisible() != av:
            self.autoPill.setVisible(av)
        act = bool(self.demo.get("active"))
        if self.demoPill.isVisible() != act:
            self.demoPill.setVisible(act)
        if self.statusl.isVisible() == act:      # DEMO pill already says it; keeps the header uncluttered
            self.statusl.setVisible(not act)
        if act:
            ph = str(self.demo.get("phase") or "")
            set_text(self.demoPill, "DEMO" + (f" · {ph}" if ph else ""))

    def view_mode(self) -> str:
        base = self._view_mode_base()
        if self.auto_view_on():
            base = self.auto_view.choose(self.m.S, base, time.monotonic(), True, self.m.live(), "edge",
                                         self.m.APEX.get("manual_mode") or "")
        return self._auto_mining_view(base)

    def _auto_mining_view(self, base: str) -> str:
        """AUTO MINING TAB: display only. Never sends a mode command or a game key."""
        ctl = getattr(self, "auto_mining", None)
        if ctl is None:
            return base
        loco = self.m.locomotion()
        if loco and self._amt_loco and loco != self._amt_loco:
            ctl.locomotion_changed()
        if loco:
            self._amt_loco = loco
        shown = ctl.hold_view or base
        kind = self._amt_mod.ship_mode_kind(
            self.m.tel_op(), self.m.en(dm.V + "masterMode.mode"), self.m.ship_names(), loco)
        enabled = self.auto_mining_tab_on()
        want = ctl.update(time.monotonic(), enabled, kind, shown)
        if want:
            return want
        # The older base rule opens MINING by itself for mining mode. With AUTO MINING TAB off,
        # leave that choice to the user.
        if not enabled and base == "MINING" and self.view_override != "MINING":
            return "FLIGHT"
        return base

    def _view_mode_base(self) -> str:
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
            self._mining_since = None
            return "FPS"
        # Require live telemetry MINING on an actual mining vehicle (held >= 2.5s) so non-mining ships never flash MINING on seat enter/exit
        # ...and never while the master mode is NAV or the pilot is not seated (bogus seat-transition MINING)
        _is_miner = dm.mining_is_real(self.m.tel_op(), self.m.en(dm.V + "masterMode.mode"), self.m.ship_names(),
                                      self.m.locomotion())
        if _is_miner:
            now_m = time.monotonic()
            if self._mining_since is None:
                self._mining_since = now_m
            if now_m - self._mining_since >= 2.5:
                return "MINING"
        else:
            self._mining_since = None
        return "FLIGHT"

    def toggle_mode(self):
        self.auto_view.manual(time.monotonic())
        if getattr(self, "auto_mining", None) is not None:
            self.auto_mining.manual()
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

    def set_status(self, text, level=None):
        # Top bar shows a short label only (LIVE / DEMO / REPLAY / CONNECTING ...) so it never covers the
        # server health / FPS / ping / perf stats; the full bridge text stays in the tooltip and bridge.log.
        self._status_full = (text, level)
        short = short_status(text, level)
        fm = self.statusl.fontMetrics()
        self.statusl.setToolTip(text)
        self.statusl.setText(fm.elidedText(short, Qt.ElideRight, int(self.width() * 0.16)))

    def on_message(self, m):
        if m.get("type") == "shutdown":
            QApplication.quit()
            return
        t = self.m.feed(m)
        if m.get("type") == "hello":
            if m.get("status"):
                self.set_status(str(m["status"].get("text", "")), m["status"].get("level"))
            if self.prefs.get("mode"):
                self.send({"type": "apex", "cmd": "mode", "mode": self.prefs["mode"]})
            if isinstance(m.get("extras"), dict):
                self._extras_done(m["extras"], None)
            if isinstance(m.get("vg"), dict):
                self.apply_vg(m["vg"])
            if isinstance(m.get("wingman"), dict):
                self.apply_wingman(m["wingman"])
            if isinstance(m.get("combat"), dict):
                self.apply_combat(m["combat"])
            if isinstance(m.get("session"), dict):
                self.session = m["session"]
            if isinstance(m.get("shards"), dict):
                try:
                    import shard_ui
                    shard_ui.apply_shards(self, m["shards"])
                except Exception:
                    pass
            if isinstance(m.get("bfs"), dict):
                self.apply_bfs(m["bfs"])
            if isinstance(m.get("qrf_pins"), dict):
                self.apply_qrf_pins(m["qrf_pins"])
            if isinstance(m.get("qrf"), dict):
                self.apply_qrf(m["qrf"])
            if isinstance(m.get("demo"), dict):
                self.apply_demo(m["demo"])
            if isinstance(m.get("combat_mode"), dict):
                self.apply_combat_mode(m["combat_mode"])
        elif m.get("type") == "extras":
            self._extras_done(m, None)
        elif m.get("type") == "verseguide":
            self.apply_vg(m.get("vg"))
        elif m.get("type") == "status":
            self.set_status(str((m.get("status") or {}).get("text", "")), (m.get("status") or {}).get("level"))
        elif m.get("type") == "sync_controls_result":
            self.config.on_sync_result(m)
        elif m.get("type") == "action_result" and m.get("ok") is False and m.get("text"):
            self.toast(str(m.get("text")))
            if hasattr(self, "shieldPadStatus") and "not sent" in str(m.get("text")).lower():
                self.shieldPadStatus.setText(str(m.get("text")))
        elif m.get("type") == "wingman":
            self.apply_wingman(m.get("wingman"))
        elif m.get("type") == "qrf":
            self.apply_qrf(m.get("qrf"))
        elif m.get("type") == "demo":
            self.apply_demo(m.get("demo"))
            self.extras_call("/api/combat", done=self.apply_combat)
        elif m.get("type") == "combat":
            self.apply_combat(m.get("combat"))
        elif m.get("type") == "shards":
            try:
                import shard_ui
                shard_ui.apply_shards(self, m["shards"])
            except Exception:
                pass
        elif m.get("type") == "bfs":
            self.apply_bfs(m.get("bfs"))
        elif m.get("type") == "qrf_pins":
            self.apply_qrf_pins(m.get("qrf_pins"))
        elif m.get("type") == "combat_mode":
            self.apply_combat_mode(m.get("combat_mode"))
        elif m.get("type") == "session":
            self.session = m.get("session") if isinstance(m.get("session"), dict) else None
            if getattr(self, "sessionPanel", None) is not None and self.sessionPanel.isVisible():
                self.sessionPanel.refresh()
        elif m.get("type") == "fps_map_overlay":
            try:
                self.apply_fps_map_overlay_cmd(m)
            except Exception as ex:
                log(f"fps minimap overlay command: {ex}")
        elif m.get("type") == "power_preset_apply":
            try:
                self.recall_preset(str(m.get("slot")))
            except Exception:
                pass
        if t:
            self.toast(t)
        self.dirty = True

    def apply_combat(self, snap):
        if isinstance(snap, dict) and "combat" in snap and "events" not in snap:
            snap = snap.get("combat")
        self.combat = snap if isinstance(snap, dict) else None
        for pn in (getattr(self, "combatFlight", None), getattr(self, "combatFps", None)):
            if pn is not None:
                pn.set_combat(self.combat)
        self.update_hot_pill()
        if hasattr(self, "_drawer_open"):
            self._note_combat_events()

    def update_hot_pill(self):
        hp = getattr(self, "hotPill", None)
        if hp is None:
            return
        hg = (getattr(self, "combat", None) or {}).get("hot_grid") or {}
        active = bool(hg.get("active"))
        ts = hg.get("last_ts")
        if active and ts and time.time() - float(ts) > 300.0:
            active = False                      # expired locally between snapshots
        if active:
            set_text(hp, f"🔥 {L('HOT GRID')} · {int(hg.get('count') or 0)}")
        hp.setVisible(active)

    def toggle_session(self):
        if getattr(self, "sessionPanel", None) is None:
            self.sessionPanel = SessionPanel(self)
        self.sessionPanel.toggle()

    def clear_combat(self):
        self.extras_call("/api/combat/clear", {}, done=self.apply_combat)

    def sync_combat(self):
        """Manual SYNC: ask the bridge to re-read Game.log right now, then flash SYNCED on both panels."""
        self.extras_call("/api/combat/refresh", {}, done=self._combat_synced)

    def _combat_synced(self, res):
        self.apply_combat(res)
        ok = isinstance(res, dict) and res.get("ok", True) is not False
        for pn in (getattr(self, "combatFlight", None), getattr(self, "combatFps", None)):
            if pn is not None:
                pn.flash_synced(ok)

    def apply_wingman(self, wm):
        if not isinstance(wm, dict):
            return
        self.wingman = wm
        cfg = getattr(self, "config", None)
        if cfg is not None and hasattr(cfg, "refresh_wingman"):
            cfg.refresh_wingman()

    def fps_pos_fix(self):
        """FPS POS FIX: same manual /showlocation path as the NAV POS FIX button."""
        nav = getattr(self, "navPanel", None)
        if nav is not None and hasattr(nav, "pos_fix"):
            nav.pos_fix()
            return
        self.extras_call("/api/nav/pos-fix", {})

    def _refresh_fps_pos(self):
        lbl = getattr(self, "fpsPosLbl", None)
        if lbl is None:
            return
        vg = getattr(self, "vg", None) or {}
        spot = vg.get("spot") if isinstance(vg, dict) else None
        link = vg.get("link") if isinstance(vg, dict) else None
        text = "NO POSITION FIX"
        if isinstance(spot, dict) and spot.get("lat_deg") is not None and spot.get("lon_deg") is not None:
            body = spot.get("body_name") or ""
            try:
                coords = f"LAT {float(spot['lat_deg']):.4f}  LON {float(spot['lon_deg']):.4f}"
            except (TypeError, ValueError):
                coords = ""
            hint = ""
            if isinstance(link, dict) and link.get("hint"):
                hint = str(link.get("hint"))
            bits = [b for b in (body, coords, hint) if b]
            text = " · ".join(bits) if bits else text
        elif isinstance(link, dict) and link.get("hint"):
            text = str(link.get("hint"))
        if lbl.text() != text:
            lbl.setText(text)

    def apply_vg(self, vg):
        if not isinstance(vg, dict):
            return
        self.vg = vg
        self._refresh_fps_pos()
        for c in (getattr(self, "compass", None), getattr(self, "fpsCompass", None)):
            if c is not None:
                c.set_vg(vg)
        if getattr(self, "navPanel", None) is not None and self.navPanel.isVisible():
            self.navPanel.set_vg(vg, self._hdg_now())
        self.dirty = True

    def _hdg_now(self):
        try:
            return self.compass.snap.get("hdg_num")
        except Exception:
            return None

    def open_overlays_config(self):
        """Header OVL: jump straight to CONFIG -> OVERLAYS."""
        self.config.open()
        if "overlays" in getattr(self.config, "navBtns", {}):
            self.config.show_section("overlays")

    def toggle_config(self):
        if not self.config.isHidden():
            self.config.close_panel()
        else:
            self.config.open()

    def apply_combat_mode(self, cm):
        if not isinstance(cm, dict):
            return
        self.combat_mode_on = bool(cm.get("enabled"))
        b = getattr(self, "combatModeBtn", None)
        if b is None:
            return
        on = self.combat_mode_on
        b.setText("COMBAT ON" if on else "COMBAT MODE")
        b.set_base("off" if on else "")
        b.set_led("off" if on else "")

    def toggle_combat_mode(self):
        b = getattr(self, "combatModeBtn", None)
        if getattr(self, "_combat_mode_busy", False):
            return
        self._combat_mode_busy = True

        def done(res):
            self._combat_mode_busy = False
            res = res if isinstance(res, dict) else {}
            if isinstance(res.get("combat_mode"), dict):
                self.apply_combat_mode(res["combat_mode"])
            txt = res.get("text") or res.get("error") or res.get("message") or "COMBAT MODE: bridge not reachable"
            self.toast(str(txt))
        self.extras_call("/api/flight/combat-mode", {}, done=done)

    def toast(self, text):
        self.toastl.setText(text)
        self.toastl.adjustSize()
        self.toastl.move((self.width() - self.toastl.width()) // 2, self.hdrw.geometry().bottom() + 8)   # top: never covers the BFS board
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

    def update_helmet_flash(self):
        """Flash the FPS HELMET button red while the bridge reports the on-foot 'Check Helmet!' warning
        (no breathable atmosphere and suit O2 falling)."""
        b = self.fpsBtns.get("helmet")
        if b is None:
            return
        on = bool((self.m.APEX or {}).get("check_helmet"))
        if on and not hasattr(self, "_helmetFlashTimer"):
            self._helmetFlashTimer = QTimer(self)
            self._helmetFlashTimer.setInterval(350)
            self._helmetFlashTimer.timeout.connect(self._helmet_flash_tick)
            self._helmetFlashPhase = False
        if on:
            if not self._helmetFlashTimer.isActive():
                self._helmetFlashPhase = True
                self._helmetFlashTimer.start()
                self._helmet_flash_apply(True)
        elif getattr(self, "_helmetFlashTimer", None) is not None and self._helmetFlashTimer.isActive():
            self._helmetFlashTimer.stop()
            b.setProperty("helmetWarn", False)
            b.set_st(b.base)
            b.style().unpolish(b); b.style().polish(b)
            b.update()

    def _helmet_flash_tick(self):
        if not bool((self.m.APEX or {}).get("check_helmet")):
            self.update_helmet_flash()
            return
        self._helmetFlashPhase = not self._helmetFlashPhase
        self._helmet_flash_apply(self._helmetFlashPhase)

    def _helmet_flash_apply(self, lit: bool):
        b = self.fpsBtns.get("helmet")
        if b is None:
            return
        b.setProperty("helmetWarn", bool(lit))
        b.set_st("off" if lit else b.base)
        b.style().unpolish(b); b.style().polish(b)
        b.update()

    def render_fps(self, loc):
        M = self.m
        vt = M.vitals()
        self.vitalsPanel.set_vitals(vt)

        env = M.environment()
        ai = M.actor_info()
        loco = ai["locomotion"]
        self.atmoBanner.set(env["breathable"], ("EVA" if loco == "EVA" else ("ON FOOT" if loco == "ON_FOOT" else "")))
        et = env["external_temperature"]
        self.envPanel.set_env(et, vt["pressure"], vt["gravity"], env["ambient_radiation_rate"], env["breathable"])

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
        # FPS upgrade panels
        try:
            self.vitalsRing.set_data(FP.vitals_from_model(M))
            self.fpsJurBadge.set_state(FP.jurisdiction_state(loc), cs)
            self.squadPanel.set_pins(self.active_qrf_pins())
            self.vitalsPanel.set_law(cs, uec)
            self.sync_fps_map_overlay()
            self.update_helmet_flash()
        except Exception as ex:
            log(f"fps panels: {ex}")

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
        self._auto_theme_tick()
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
        tx = M.telemetry_extras()
        ptxt = dm.tx_perf_text(tx["perf"])
        if ptxt:
            bn = tx["perf"].get("bottleneck")
            if bn:
                ptxt = ptxt.replace(bn + " ", f"<span style='color:#ffd27a'>{bn}</span> ", 1)
            hb.append(ptxt)
        set_text(self.telemStrip, sep.join(hb))
        self.refresh_tx(tx)

        self.refresh_pills()
        view = self.view_mode()
        mining = view == "MINING"
        fps_mode = view == "FPS"
        for mk, b in self.modeSel.items():
            b.set_base(("mining" if mk == "MINING" else "cyan") if mk == view else "")
        nav_mode = view == "NAV"

        self.nt.setVisible(not M.live())
        self.modeBtn.hide()

        # 2x5 Annunciator Caution Light Bank
        for bank in (self.ann, self.annCenter):
            for k, lamp in bank.items():
                c = M.ann(k)
                st = c.split()[0] if c and not c.startswith(" ") else ""
                if ("flash" in c or (k == "misl" and "MAJOR" in c)) and not self.flash_on:
                    st = "dim"
                if critical_system_off(M, k):
                    st = "off"
                lamp.set_state(st)
                if k != "misl":
                    lamp.set_text(lamp.label + " OFF" if st == "off" else lamp.label)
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
        dlock = M.en(dm.V + "doors.lockState")
        locked = ("LOCKED" in dlock and "UNLOCKED" not in dlock)
        if "lock_doors" in self.utilBtns:
            self.utilBtns["lock_doors"].set_led("warn" if locked else "")
            self.utilBtns["lock_doors"].set_base("warn" if locked else "")
            set_text(self.utilBtns["lock_doors"], "LOCKED" if locked else L("LOCK DOORS"))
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
            "o2_frac": (M.vitals().get("oxygen") or {}).get("frac"),
            "env": {**M.environment(), "gravity": M.vitals().get("gravity")},
            "flight_env": M.flight_env(),
            "chips": M.chips(),
        }
        self._ov_snap = snap
        if getattr(self, "overlays", None) is not None:
            try:
                preset = None
                if getattr(self, "active_preset", None):
                    slot = self.presets.slot(self.current_ship_name(), self.active_preset)
                    preset = {s: (pp.MAX_PIPS if slot[s]["mode"] == "max" else (0 if slot[s]["mode"] == "off" else int(slot[s]["pips"])))
                              for s in ("wpn", "eng", "shld")}
                    preset["label"] = f"PRESET {self.active_preset}"
                self.overlays.update(M, snap, getattr(self, "combat", None), getattr(self, "vg", None),
                                     flash_on=self.flash_on, preset=preset)
            except Exception as ex:
                log(f"overlay update failed: {ex}")
        self.shipMfd.set_snapshot(snap)
        self.bottomCards.set_snapshot(snap)
        self.refresh_shield_pad()
        self.navCard.set_snapshot(snap)
        self.fuelLeg.set_snapshot(snap)
        self.ribbon.set_snapshot(snap)
        fe = snap.get("flight_env") or {}
        self.ifcsPills["atmo"].set_value(fe.get("density"))
        self.ifcsPills["grav"].set_value(fe.get("grav_comp"))
        self.ifcsPills["wind"].set_value(fe.get("wind_comp"))
        self.compass.set_heading(snap["hdg_num"])
        if getattr(self, "fpsCompass", None) is not None:
            self.fpsCompass.set_heading(snap["hdg_num"])

        # Betty / Config
        if not self.config.isHidden():
            self.config.refresh()
            self.config.refresh_ship()
        muted = bool(M.APEX.get("muted"))
        self.mute.set_base("off" if muted else "on")
        self.mute.setText("MUTED" if muted else "BETTY")

        self._refresh_drawer_chrome()
        # Flight / Mining / FPS view swap
        ship_view = not fps_mode
        self.flightWrap.setVisible(ship_view and not mining and not nav_mode)
        show_fr = ship_view and not mining and not nav_mode and not M.is_ground_vehicle() and M.power("powerplants") is not True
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
        self.sync_fps_map_overlay()
        self.sync_qrf_buttons()
        if getattr(self, "navPanel", None) is not None:
            was = self.navPanel.isVisible()
            self.navPanel.setVisible(nav_mode)
            if nav_mode and (not was or self.navPanel.vg is not self.vg):
                self.navPanel.set_vg(self.vg, self._hdg_now())
        set_text(self.rightTitle, L("CAUTION & SYSTEMS BANK" if mining else (
            "ON-FOOT & UTILITY CONTROLS" if fps_mode else "SHIP SYSTEMS & FLIGHT TOGGLES")))
        if fps_mode:
            self.render_fps(loc)

        self.render_sig()
        pct, src = M.mining_power()
        self.mpSrc.setText(src)
        if pct is not None and time.monotonic() > self.mp_busy_until and not self.mp.is_down():
            self.mp.set_value(int(pct))
        ore_html = M.ore_html(P)
        if mt is not None and getattr(self, "wave1", None) is not None:
            try:
                ore_html = mt.highlight_ore_html(ore_html, self.wave1.get("ore_targets"))
            except Exception:
                pass
        set_text(self.ore, ore_html)
        if w1 is not None and getattr(self, "wave1", None) is not None:
            w1.apply_layout(self, view)



def drop_offscreen_platform(snapshot: bool = False) -> str:
    """A normal start must use the real screen. QT_QPA_PLATFORM=offscreen is only for --snapshot.

    If a parent process left offscreen in the environment, Qt creates a window that never appears
    on the desktop (hwnd looks like 0x1 and the Windows exstyle stays 0x0).
    """
    if snapshot:
        return ""
    plat = str(os.environ.get("QT_QPA_PLATFORM") or "").strip()
    if plat.lower().split(":", 1)[0] in ("offscreen", "minimal"):
        os.environ.pop("QT_QPA_PLATFORM", None)
        return plat
    return ""


def window_really_visible(widget) -> bool:
    """True when the widget is shown on a real screen. On Windows also checks IsWindow/IsWindowVisible."""
    try:
        if not widget.isVisible():
            return False
    except Exception:
        return False
    plat = str(os.environ.get("QT_QPA_PLATFORM") or "").strip().lower()
    if plat.split(":", 1)[0] in ("offscreen", "minimal"):
        return False
    if os.name != "nt":
        return True
    try:
        import ctypes
        hwnd = int(widget.winId())
        u = ctypes.windll.user32
        if not hwnd or not u.IsWindow(ctypes.c_void_p(hwnd)):
            return False
        return bool(u.IsWindowVisible(ctypes.c_void_p(hwnd)))
    except Exception:
        return False


def release_single_instance() -> None:
    h = getattr(single_instance, "h", None)
    if not h or os.name != "nt":
        return
    try:
        import ctypes
        ctypes.windll.kernel32.CloseHandle(h)
    except Exception:
        pass
    single_instance.h = None


def relaunch_native(argv) -> None:
    """Start a fresh native dash with the real screen platform, after this process exits."""
    import subprocess
    env = dict(os.environ)
    env.pop("QT_QPA_PLATFORM", None)
    env["APEX_DASH_RELAUNCHED"] = "1"
    args = [sys.executable, str(Path(__file__).resolve()), *list(argv if argv is not None else sys.argv[1:])]
    waiter = chr(10).join([
        "import os, sys, time, subprocess",
        "pid = int(sys.argv[1])",
        "args = sys.argv[2:]",
        "if os.name == 'nt':",
        "    import ctypes",
        "    h = ctypes.windll.kernel32.OpenProcess(0x00100000, False, pid)",
        "    if h:",
        "        ctypes.windll.kernel32.WaitForSingleObject(h, 15000)",
        "        ctypes.windll.kernel32.CloseHandle(h)",
        "else:",
        "    time.sleep(1)",
        "subprocess.Popen(args, env=os.environ.copy())",
    ])
    subprocess.Popen([sys.executable, "-c", waiter, str(os.getpid()), *args], env=env,
                     cwd=str(Path(__file__).resolve().parent),
                     creationflags=0x08000000 if os.name == "nt" else 0)


def single_instance() -> bool:
    if os.name != "nt":
        return True
    import ctypes
    k = ctypes.windll.kernel32
    single_instance.h = k.CreateMutexW(None, False, "Local\\ApexDynamicsNativeDash")
    return k.GetLastError() != 183



# ---------------------------------------------------------------- UX upgrades: pairing QR, auto-view, demo mode, setup guide
class QrWidget(QWidget):
    """Draws a QR boolean matrix crisply with QPainter (no QtSvg needed), with a 4-module quiet zone."""

    def __init__(self, side=250, parent=None):
        super().__init__(parent)
        self.matrix = None
        self.setFixedSize(side, side)

    def set_matrix(self, m):
        self.matrix = m if isinstance(m, list) and m else None
        self.update()

    def paintEvent(self, _e):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor("#ffffff"))
        m = self.matrix
        if not m:
            p.setPen(QColor("#335577"))
            p.drawText(self.rect(), Qt.AlignCenter, "QR…")
            return
        n = len(m)
        cell = max(1, int(min(self.width(), self.height()) // (n + 8)))
        off_x = (self.width() - cell * n) // 2
        off_y = (self.height() - cell * n) // 2
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#000000"))
        for r, row in enumerate(m):
            c = 0
            while c < n:
                if row[c]:
                    c2 = c
                    while c2 < n and row[c2]:
                        c2 += 1
                    p.drawRect(off_x + c * cell, off_y + r * cell, (c2 - c) * cell, cell)
                    c = c2
                else:
                    c += 1


class SetupGuideDialog(QFrame):
    """Scrollable in-app SETUP GUIDE (content shared with the Kindle page via setup_guide.py)."""

    def __init__(self, dash):
        super().__init__(dash)
        self.d = dash
        self.setObjectName("cfg")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setAutoFillBackground(True)
        root = QVBoxLayout(self)
        root.setContentsMargins(14, 8, 14, 10)
        top = QHBoxLayout()
        self.title = lab("SETUP GUIDE", "cfgtitle")
        top.addWidget(self.title)
        top.addStretch(1)
        close = Btn("✕  CLOSE", "off")
        close.setObjectName("cfgclose")
        close.clicked.connect(self.hide)
        top.addWidget(close)
        root.addLayout(top)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setStyleSheet("QScrollArea{background:#050d18;border:1px solid #153a54;}")
        self.body = QWidget()
        self.bv = QVBoxLayout(self.body)
        self.bv.setContentsMargins(12, 10, 12, 10)
        self.bv.setSpacing(10)
        self.bv.addStretch(1)
        self.scroll.setWidget(self.body)
        try:
            QScroller.grabGesture(self.scroll.viewport(), QScroller.ScrollerGestureType.LeftMouseButtonGesture)
        except Exception:
            pass
        root.addWidget(self.scroll, 1)
        self.hide()

    def set_guide(self, data):
        import html as _html
        if not isinstance(data, dict) or not isinstance(data.get("cards"), list):
            return
        while self.bv.count() > 1:
            it = self.bv.takeAt(0)
            if it.widget():
                it.widget().deleteLater()
        self.title.setText(L(str(data.get("title") or "SETUP GUIDE")))
        for i, c in enumerate(data["cards"]):
            card = QFrame()
            card.setStyleSheet("QFrame{border:1px solid #1f4a6b;background:#071625;}")
            cv = QVBoxLayout(card)
            cv.setContentsMargins(14, 8, 14, 10)
            t = QLabel(f"{i + 1}  ·  " + L(str(c.get("title") or "")))
            t.setStyleSheet("color:#8fe3ff;font-weight:900;font-size:17px;letter-spacing:2px;border:0;")
            cv.addWidget(t)
            steps = "".join(f"<li style='margin:3px 0'>{_html.escape(str(s))}</li>" for s in c.get("steps") or [])
            body = QLabel(f"<ol style='margin:0'>{steps}</ol>")
            body.setWordWrap(True)
            body.setTextFormat(Qt.RichText)
            body.setTextInteractionFlags(Qt.TextSelectableByMouse)
            body.setStyleSheet("color:#d6ecff;font-size:15px;border:0;")
            cv.addWidget(body)
            self.bv.insertWidget(self.bv.count() - 1, card)
        self._add_guide_links(data)

    def _add_guide_links(self, data):
        from PySide6.QtGui import QDesktopServices
        from PySide6.QtCore import QUrl
        row = QWidget()
        lay = QHBoxLayout(row)
        lay.setContentsMargins(0, 4, 0, 0)
        again = Btn(L("RUN SETUP AGAIN"), "cyan")
        again.setMinimumHeight(44)
        again.setMinimumWidth(240)
        again.clicked.connect(lambda: __import__("setup_wizard_ui").rerun(self.d))
        lay.addWidget(again)
        invite = str((data or {}).get("tester_invite") or "")
        if invite:
            join = Btn(L("JOIN TESTERS DISCORD"), "cyan")
            join.setMinimumHeight(44)
            join.setMinimumWidth(280)
            join.clicked.connect(lambda _=False, u=invite: QDesktopServices.openUrl(QUrl(u)))
            lay.addWidget(join)
        lay.addStretch(1)
        self.bv.insertWidget(self.bv.count() - 1, row)

    def open(self):
        p = self.d
        self.setGeometry(int(p.width() * 0.01), 2, int(p.width() * 0.98), p.height() - 4)
        if not getattr(self, "_loaded", False):
            try:
                import setup_guide
                self.set_guide(setup_guide.guide())
                self._loaded = True
            except Exception:
                pass
        self.raise_()
        self.show()
        self.d.extras_call("/api/setup-guide", done=lambda res: self.set_guide(res) if isinstance(res, dict) else None)



def verify_native_window(w, argv=None, relaunched=False):
    """After show: confirm the window is really visible. If not, show it again, then relaunch once."""
    if window_really_visible(w):
        log("native window visible")
        return True
    log("native window not visible after show; showing it again")
    try:
        w.show()
        w.raise_()
    except Exception as e:
        log(f"native window re-show failed: {e}")
    if window_really_visible(w):
        log("native window visible after re-show")
        return True
    if relaunched or os.environ.get("APEX_DASH_RELAUNCHED") == "1":
        log("native window still not visible; not relaunching again")
        return False
    log("native window still not visible; restarting the native dash window")
    os.environ["APEX_DASH_RELAUNCHED"] = "1"
    try:
        release_single_instance()
        relaunch_native(argv)
    except Exception as e:
        log(f"native window relaunch failed: {e}")
        return False
    QApplication.quit()
    return False


def answer_show_request(w):
    """A second launch asks this window to show itself and writes an ack with the visibility result."""
    req = HERE / ".dash_show_request"
    if not req.exists():
        return
    try:
        data = json.loads(req.read_text(encoding="utf-8"))
    except Exception:
        data = {}
    nonce = str((data or {}).get("nonce") or "")
    try:
        req.unlink()
    except OSError:
        pass
    try:
        w.show()
        w.raise_()
    except Exception:
        pass
    visible = window_really_visible(w)
    ack = {"nonce": nonce, "visible": bool(visible), "pid": os.getpid()}
    try:
        (HERE / ".dash_show_ack").write_text(json.dumps(ack), encoding="utf-8")
    except OSError:
        pass
    log(f"show request answered: visible={visible}")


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
    ap.add_argument("--voice", default="hornet", help="with --config: sample voice")
    ap.add_argument("--pad", help="with --snapshot: open the manual pad and type these digits")
    a = ap.parse_args(argv)
    if a.snapshot:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    else:
        dropped = drop_offscreen_platform(False)
        if dropped:
            log(f"ignored QT_QPA_PLATFORM={dropped}; using the real screen")
    if not a.snapshot and not single_instance():
        log("already running - bringing the existing dash window to the front")
        try:
            import apex_instance
            apex_instance.focus_dash_windows()
        except Exception:
            pass
        return 0
    if not any(x == "--port" or x.startswith("--port=") for x in (sys.argv[1:] if argv is None else argv)):
        try:
            import apex_instance
            a.port = apex_instance.current_port(Path(__file__).resolve().parent, a.port)
        except Exception:
            pass
    QGuiApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    app = QApplication(sys.argv[:1])
    app.setQuitOnLastWindowClosed(True)
    client = BridgeClient(f"ws://{a.host}:{a.port}/ws", autostart=False)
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
        try:
            import setup_wizard_ui
            QTimer.singleShot(1200, lambda: setup_wizard_ui.maybe_show(w))
        except Exception as e:
            log(f"setup wizard not started: {e}")
        QTimer.singleShot(1800, lambda: verify_native_window(w, argv))
        poll = QTimer(w)
        poll.setInterval(400)
        poll.timeout.connect(lambda: answer_show_request(w))
        poll.start()
    return app.exec()



# --------------------------------------------------------------------------- VerseGuide NAV (Local API)
VG_HOME = "https://verseguide.com/"


def vg_num(v):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    if isinstance(v, bool) or not math.isfinite(f):
        return None
    return f


def vg_values(vg) -> dict:
    return (vg or {}).get("values") or {} if isinstance(vg, dict) else {}


def vg_target_bearing(vg):
    """Target bearing for the compass pip: guide.bearing_deg, else route.heading_deg while a route is active."""
    if not isinstance(vg, dict):
        return None
    b = vg_num(vg.get("target_bearing_deg"))
    if b is not None:
        return b % 360.0
    v = vg_values(vg)
    b = vg_num(v.get("guide.bearing_deg"))
    if b is None and v.get("route.active") is True:
        b = vg_num(v.get("route.heading_deg"))
    return None if b is None else b % 360.0


def nav_3d_cue(vg):
    """(cue text, color) for 3D / deep-space guidance ('DEEP SPACE · 4.25 Gm', 'CLOSING · 1.82 Gm',
    'WRONG WAY · +450 km', 'QT TO NYX I · 12.4 Gm', 'ARRIVED'), or None when the guide is surface steering."""
    if not isinstance(vg, dict):
        return None
    g = vg.get("guide") if isinstance(vg.get("guide"), dict) else {}
    v = vg_values(vg)
    if (g.get("mode") or v.get("guide.mode")) != "3d" or g.get("state") not in ("steer", "arrived"):
        return None
    txt = str(g.get("cue_text") or g.get("instruction") or "").strip()
    if not txt:
        return None
    parts = [L(q.strip()) for q in txt.split(" · ")]
    col = str(g.get("color") or v.get("guide.color") or "#ffb62e")
    if not (len(col) == 7 and col.startswith("#")):
        col = "#ffb62e"
    return " · ".join(parts), col


def vg_steer_cue(vg) -> tuple[str, str]:
    """(text, color) compact steering cue, e.g. '12° RIGHT · 14.2 km'. Empty when there is nothing to steer by."""
    v = vg_values(vg)
    if not isinstance(vg, dict) or not (vg.get("link") or {}).get("connected"):
        return "", ""
    c3 = nav_3d_cue(vg)
    if c3:
        return c3
    if v.get("guide.arrived") is True or v.get("route.arrived") is True:
        return L("ARRIVED"), "#3dff9a"
    if v.get("guide.state") != "steer":
        return "", ""
    ins = str(v.get("guide.instruction") or "").strip()
    if not ins:
        return "", ""
    dist = v.get("guide.distance_text") or v.get("route.distance_text")
    txt = nav_cue_text(vg) or L(ins.upper())
    txt = txt + (f"  ·  {dist}" if dist else "")
    col = str(v.get("guide.color") or "")
    if not (len(col) == 7 and col.startswith("#")):
        col = "#3dff9a" if v.get("guide.on_course") is True else "#ffb62e"
    return txt, col


def nav_cue_parts(vg):
    """(kind, turn_deg, base instruction) for the active Guide Me target, or (None, None, "")."""
    if not isinstance(vg, dict):
        return None, None, ""
    g = vg.get("guide") if isinstance(vg.get("guide"), dict) else {}
    v = vg_values(vg)
    ins = str(g.get("instruction") or v.get("guide.instruction") or "").strip().upper()
    if g.get("arrived") is True or v.get("guide.arrived") is True:
        ins = "ARRIVED"
    if not ins:
        return None, None, ""
    delta = vg_num(g.get("delta_deg"))
    if delta is None:
        delta = vg_num(v.get("guide.delta_deg"))
    kind = g.get("cue")
    turn = g.get("turn_deg")
    if not kind:
        try:
            import verseguide as _vgm
            sc = _vgm.steer_cue(ins, delta)
        except Exception:
            sc = {"cue": None, "turn_deg": None if delta is None else int(round(abs(delta)))}
        kind, turn = sc.get("cue"), sc.get("turn_deg")
    return kind, turn, ins


def nav_cue_text(vg) -> str:
    """Localized inline steering cue: 'TURN LEFT 36°', 'TURN RIGHT 12°', 'ON COURSE', 'BEHIND YOU', 'ARRIVED'."""
    c3 = nav_3d_cue(vg)
    if c3:
        return c3[0]
    kind, turn, ins = nav_cue_parts(vg)
    if not kind:
        return ""
    if kind == "behind":
        return L("BEHIND YOU")
    if kind in ("left", "right"):
        base = L("TURN LEFT" if kind == "left" else "TURN RIGHT")
        return base if turn is None else f"{base} {int(turn)}°"
    if kind == "on_course":
        return L("ON COURSE")
    if kind == "arrived":
        return L("ARRIVED")
    return L(ins)


def nav_cue_color(vg) -> str:
    c3 = nav_3d_cue(vg)
    if c3:
        return c3[1]
    kind = nav_cue_parts(vg)[0]
    if kind in ("on_course", "arrived"):
        return "#3dff9a"
    if kind == "behind":
        return "#ff6a4d"
    return "#ffb62e"


def nav_qt_lines(vg):
    """(headline, detail) for the Nearest QT jump point of the active target, or ("", "")."""
    nq = (vg or {}).get("nearest_qt") if isinstance(vg, dict) else None
    if not isinstance(nq, dict) or not nq.get("name"):
        return "", ""
    head = f"{L('NEAREST QT')}: {nq['name']}"
    bits = []
    if nq.get("distance_text"):
        bits.append(f"{nq['distance_text']} {L('FROM PIN')}")
    if nq.get("bearing_deg") is not None:
        bits.append(f"{L('HDG')} {int(round(nq['bearing_deg'])) % 360:03d}° {L('TO PIN')}")
    if nq.get("from_ship_text"):
        bits.append(f"{nq['from_ship_text']} {L('FROM YOU')}")
    return head, "  ·  ".join(bits)


def vg_open_url(vg) -> str:
    v = vg_values(vg)
    u = v.get("route.url")
    if v.get("route.active") is True and isinstance(u, str) and u.startswith(("https://verseguide.com", "https://www.verseguide.com")):
        return u
    return VG_HOME


def vg_open_browser(url: str):
    try:
        from PySide6.QtGui import QDesktopServices
        from PySide6.QtCore import QUrl
        if QDesktopServices.openUrl(QUrl(url)):
            return
    except Exception:
        pass
    try:
        import webbrowser
        webbrowser.open(url)
    except Exception:
        pass


def _vg_nice_step(span: float) -> float:
    for s in (0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1, 2, 5, 10, 15, 30, 45, 60, 90):
        if span / s <= 8:
            return s
    return 90


def _vg_fmt_deg(v: float) -> str:
    return f"{v:.2f}".rstrip("0").rstrip(".") if abs(v) < 10 else f"{v:.1f}".rstrip("0").rstrip(".")


NAV_MAP_OPACITY = 0.78          # terrain image
NAV_MAP_DIM = 60               # + dark overlay alpha (0..255) so markers/grid stay crisp
NAV_MAP_MAX_W = 4096           # downscale huge PlanetFab exports (8192/16384 wide) once on load


def nav_fetch_bytes(base: str, path: str, timeout: float = 20.0):
    import urllib.request
    try:
        with urllib.request.urlopen(base.rstrip("/") + path, timeout=timeout) as r:
            return r.read()
    except Exception:
        return None


def nav_map_tiles(img_w, img_h, lon_lo, lon_hi, lat_lo, lat_hi, px_of_lon, py_of_lat):
    """Pieces of an equirectangular image (lon -180..180 left->right, lat +90..-90 top->bottom) that
    cover the viewport [lon_lo, lon_hi] x [lat_lo, lat_hi] (unwrapped longitudes allowed).
    Returns [(src QRectF args, dst rect args)] as tuples of floats; splits at the antimeridian."""
    out = []
    lat_hi_c, lat_lo_c = min(90.0, lat_hi), max(-90.0, lat_lo)
    if lat_hi_c <= lat_lo_c or lon_hi <= lon_lo:
        return out
    y0 = (90.0 - lat_hi_c) / 180.0 * img_h
    y1 = (90.0 - lat_lo_c) / 180.0 * img_h
    # walk the viewport in pieces that stay inside one world copy [k*360-180, k*360+180]
    a = lon_lo
    guard = 0
    while a < lon_hi - 1e-12 and guard < 16:
        guard += 1
        k = math.floor((a + 180.0) / 360.0)
        seg_end = min(lon_hi, k * 360.0 + 180.0)
        if seg_end <= a:
            seg_end = min(lon_hi, a + 360.0)
        u0 = (a - k * 360.0 + 180.0) / 360.0
        u1 = (seg_end - k * 360.0 + 180.0) / 360.0
        sx0, sx1 = max(0.0, u0) * img_w, min(1.0, u1) * img_w
        dx0, dx1 = px_of_lon(a), px_of_lon(seg_end)
        dy0, dy1 = py_of_lat(lat_hi_c), py_of_lat(lat_lo_c)
        if sx1 > sx0 and dx1 > dx0:
            out.append(((sx0, y0, sx1 - sx0, y1 - y0), (dx0, dy0, dx1 - dx0, dy1 - dy0)))
        a = seg_end
    return out



NAV_ZOOMS = (("5", "5KM", 5.0), ("25", "25KM", 25.0), ("100", "100KM", 100.0), ("planet", "PLANET", None))
NAV_RINGS = {"5": (2.5, 5.0), "25": (10.0, 25.0), "100": (50.0, 100.0)}


def nav_radius_m(vg_all):
    spot = vg_all.get("spot") if isinstance(vg_all.get("spot"), dict) else {}
    r = vg_num(spot.get("radius_m"))
    return r if r and r > 1000 else 300000.0


def nav_local_km(lat, lon, clat, clon, radius_m):
    """Local tangent-plane offsets (east km, north km) from (clat, clon)."""
    dlon = ((lon - clon + 540.0) % 360.0) - 180.0
    k = radius_m / 1000.0 * math.pi / 180.0
    return dlon * math.cos(math.radians(max(-89.0, min(89.0, clat)))) * k, (lat - clat) * k

_NAV_QT_TYPES = {
    "outpost", "security outpost", "colonial outpost", "derelict outpost", "abandoned outpost",
    "mining base", "landing zone", "spaceport", "distribution center", "orbital station",
    "underground facility", "onyx facility", "forward operating base", "comm array",
    "planetary alignment facility", "prison", "colonial bunker", "asteroidbase", "orbital laser platform",
}


def _nav_is_qt(q) -> bool:
    t = str((q or {}).get("type") or "").strip().lower()
    name = str((q or {}).get("name") or "").upper()
    return t in _NAV_QT_TYPES or name.startswith("OM-") or name.startswith("OM ") or "ORBITAL MARKER" in name


def nav_ortho(lat, lon, lat0, lon0):
    """Orthographic projection of (lat, lon) onto a unit globe centred at (lat0, lon0).
    Returns (x, y, visible): x east, y north, both in -1..1."""
    la, lo = math.radians(lat), math.radians(lon - lon0)
    la0 = math.radians(lat0)
    cosc = math.sin(la0) * math.sin(la) + math.cos(la0) * math.cos(la) * math.cos(lo)
    x = math.cos(la) * math.sin(lo)
    y = math.cos(la0) * math.sin(la) - math.sin(la0) * math.cos(la) * math.cos(lo)
    return x, y, cosc >= -0.02


def _nav_overlap(a: QRectF, b: QRectF) -> bool:
    return not (a.right() <= b.left() or b.right() <= a.left() or a.bottom() <= b.top() or b.bottom() <= a.top())



def qrf_flash_on() -> bool:
    import time as _t
    return int(_t.time() * 2) % 2 == 0


def draw_qrf_marker(p, qx, qy, label, flash=True, big=False):
    """High-priority flashing red QRF / MAYDAY pin with its 'QRF: <Callsign>' label."""
    r = 11.0 if big else 8.0
    ring = QColor(255, 60, 60, 230 if flash else 90)
    p.setBrush(Qt.NoBrush)
    p.setPen(QPen(ring, 2.4 if big else 1.8))
    p.drawEllipse(QPointF(qx, qy), r + (4.0 if flash else 1.0), r + (4.0 if flash else 1.0))
    p.setBrush(QColor("#ff2a2a") if flash else QColor("#8a1414"))
    p.setPen(QPen(QColor("#ffffff"), 1.6))
    p.drawPolygon(QPolygonF([QPointF(qx, qy - r), QPointF(qx + r, qy), QPointF(qx, qy + r), QPointF(qx - r, qy)]))
    p.setPen(QPen(QColor("#ffffff"), 2.0))
    p.drawLine(QPointF(qx, qy - r * 0.5), QPointF(qx, qy + r * 0.1))
    p.drawPoint(QPointF(qx, qy + r * 0.45))
    p.setFont(QFont(UI_FONT, 10 if big else 8, QFont.Black))
    fm = QFontMetrics(p.font())
    tw = fm.horizontalAdvance(label) + 10
    box = QRectF(qx + r + 6, qy - 9, tw, 18)
    p.setPen(QPen(QColor("#ff4a4a"), 1.2))
    p.setBrush(QColor(40, 4, 6, 220))
    p.drawRoundedRect(box, 3, 3)
    p.setPen(QColor("#ffffff") if flash else QColor("#ffb0b0"))
    p.drawText(box, Qt.AlignCenter, label)


class NavMap(QWidget):
    """Live 2D planetary lat/lon map: ship + heading vector + uncertainty, destination pin, dashed track."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.vg = None
        self.hdg_fallback = None
        self.dash = parent.dash if hasattr(parent, "dash") else None
        self._map_imgs: dict = {}        # body slug -> QImage (scaled) or None while loading/missing
        self._map_loading: set = set()
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setMinimumHeight(160)
        self.zoom_sel = None       # None = auto (25KM with a fix, PLANET without), else 5/25/100/planet
        self.hdg_up = False
        self._hits = []
        self._labels: list = []
        self._avoid: list = []
        self.setCursor(Qt.PointingHandCursor)

    def set_vg(self, vg, hdg_fallback=None):
        self.vg, self.hdg_fallback = vg, hdg_fallback
        self.update()

    # ---- PlanetFab terrain background
    def _map_image(self, body):
        if not body or body in self._map_imgs:
            return self._map_imgs.get(body)
        if body not in self._map_loading and self.dash is not None:
            self._map_loading.add(body)
            base = self.dash.api_base

            def work():
                data = nav_fetch_bytes(base, "/api/nav/map/" + body)
                QTimer.singleShot(0, self, lambda: self._map_loaded(body, data))
            threading.Thread(target=work, daemon=True).start()
        return None

    def _map_loaded(self, body, data):
        img = None
        if data:
            from PySide6.QtGui import QImage
            im = QImage.fromData(data)
            if not im.isNull():
                if im.width() > NAV_MAP_MAX_W:
                    im = im.scaledToWidth(NAV_MAP_MAX_W, Qt.SmoothTransformation)
                img = im
        self._map_imgs[body] = img
        self._map_loading.discard(body)
        self.update()

    def _draw_terrain(self, p, img, lon_lo, lon_hi, lat_lo, lat_hi, px_of_lon, py_of_lat, area):
        tiles = nav_map_tiles(img.width(), img.height(), lon_lo, lon_hi, lat_lo, lat_hi, px_of_lon, py_of_lat)
        if not tiles:
            return
        p.save()
        p.setRenderHint(QPainter.SmoothPixmapTransform, True)
        p.setOpacity(NAV_MAP_OPACITY)
        for (sx, sy, sw, sh), (dx, dy, dw, dh) in tiles:
            p.drawImage(QRectF(dx, dy, dw, dh), img, QRectF(sx, sy, sw, sh))
        p.setOpacity(1.0)
        p.fillRect(area, QColor(4, 10, 18, NAV_MAP_DIM))
        p.restore()

    # ---- tactical view state (client-side only)
    def zoom_mode(self):
        if self.zoom_sel is not None:
            return self.zoom_sel
        v = vg_values(self.vg)
        known = vg_num(v.get("spot.lat_deg")) is not None and vg_num(v.get("spot.lon_deg")) is not None
        return "25" if known else "planet"

    def set_zoom(self, key):
        self.zoom_sel = key
        self.update()

    def toggle_hdg_up(self):
        self.hdg_up = not self.hdg_up
        self.update()

    @staticmethod
    def _hide_3d_target(vg_all) -> bool:
        """True when the active target is a deep-space pin or guidance is 3D (don't plot it on the surface map)."""
        rto = ((vg_all or {}).get("route") or {}).get("to") or {}
        g = (vg_all or {}).get("guide") or {}
        spot = (vg_all or {}).get("spot") or {}
        return bool(rto.get("deep_space") or g.get("mode") == "3d" or spot.get("deep_space"))

    def _pois_for_map(self, vg_all):
        """[(lat, lon, id, name, kind)] saved + StarMap POIs (map_pois within 120 km, else nearby)."""
        out, seen = [], set()
        aid = vg_all.get("active_poi_id")
        for q in vg_all.get("pois") or []:
            if isinstance(q, dict) and q.get("id") and q.get("id") != aid and not q.get("deep_space"):
                la, lo = vg_num(q.get("lat")), vg_num(q.get("lon"))
                if la is not None and lo is not None:
                    out.append((la, lo, str(q["id"]), str(q.get("name") or ""), "saved"))
                    seen.add(str(q["id"]))
        near = vg_all.get("map_pois") if isinstance(vg_all.get("map_pois"), list) else vg_all.get("nearby")
        qt_ids = {str(q.get("id")) for q in (vg_all.get("qt_markers") or []) if isinstance(q, dict)}
        nq = vg_all.get("nearest_qt") if isinstance(vg_all.get("nearest_qt"), dict) else None
        nq_id = str(nq.get("id")) if nq and nq.get("id") else None
        for q in near or []:
            if isinstance(q, dict) and q.get("id") and q.get("id") != aid and str(q["id"]) not in seen:
                la, lo = vg_num(q.get("lat")), vg_num(q.get("lon"))
                if la is not None and lo is not None:
                    kind = "near"
                    if str(q["id"]) in qt_ids or _nav_is_qt(q):
                        kind = "qtnear" if str(q["id"]) == nq_id else "qt"
                    out.append((la, lo, str(q["id"]), str(q.get("name") or ""), kind))
                    seen.add(str(q["id"]))
        for q in vg_all.get("qt_markers") or []:
            if isinstance(q, dict) and q.get("id") and str(q["id"]) not in seen and str(q["id"]) != aid:
                la, lo = vg_num(q.get("lat")), vg_num(q.get("lon"))
                if la is not None and lo is not None:
                    out.append((la, lo, str(q["id"]), str(q.get("name") or ""),
                                "qtnear" if str(q["id"]) == nq_id else "qt"))
                    seen.add(str(q["id"]))
        return out

    def _mission_item(self, vg_all):
        mp = vg_all.get("mission_poi") if isinstance(vg_all, dict) else None
        if not isinstance(mp, dict):
            return None
        la, lo = vg_num(mp.get("lat")), vg_num(mp.get("lon"))
        if la is None or lo is None:
            return None
        return (la, lo, "mission_obj", str(mp.get("name") or "MISSION OBJ"), "mission", mp)

    def _draw_mission(self, p, vg_all, xy, area):
        it = self._mission_item(vg_all)
        if not it:
            return
        la, lo, pid, name, _k, mp = it
        qx, qy = xy(la, lo)
        if not area.adjusted(-12, -12, 12, 12).contains(QPointF(qx, qy)):
            return
        r = 10.0
        pts = []
        for i in range(10):
            a = math.radians(-90 + i * 36)
            rr = r if i % 2 == 0 else r * 0.45
            pts.append(QPointF(qx + math.cos(a) * rr, qy + math.sin(a) * rr))
        p.setBrush(QColor(255, 210, 80, 220))
        p.setPen(QPen(QColor("#28e0ff"), 2.0))
        p.drawPolygon(QPolygonF(pts))
        self._label(p, area, qx, qy, ("★ " + L("MISSION"))[:30], "#ffe08a", None, QColor(4, 12, 22, 150), 10)
        self._hits.append((qx, qy, pid, mp))

    def _label(self, p, area, ax, ay, text, color, border, bg, px=9, candidates=None, bold=True):
        """Draw a small label chip next to (ax, ay) at the first candidate offset that does not
        overlap an earlier label / reserved area and stays inside the map."""
        f = QFont(UI_FONT, px, QFont.Bold if bold else QFont.Normal)
        p.setFont(f)
        fm = QFontMetrics(f)
        tw, th = fm.horizontalAdvance(text) + 10, px + 8
        if candidates is None:
            candidates = [(9, -th / 2.0), (-9 - tw, -th / 2.0), (-tw / 2.0, 8), (-tw / 2.0, -th - 22),
                          (9, 8), (-9 - tw, 8), (9, -th - 8), (-9 - tw, -th - 8)]
        best = None
        for dx, dy in candidates:
            r = QRectF(ax + dx, ay + dy, tw, th)
            inside = area.adjusted(2, 2, -2, -2).contains(r)
            clash = any(_nav_overlap(r.adjusted(-2, -2, 2, 2), o) for o in self._labels + self._avoid)
            if inside and not clash:
                best = r
                break
            if best is None and inside:
                best = r
        if best is None:
            best = QRectF(ax + 9, ay - th / 2.0, tw, th)
        self._labels.append(best)
        p.setPen(QPen(QColor(border), 1.1) if border else Qt.NoPen)
        p.setBrush(QColor(bg))
        p.drawRoundedRect(best, 3, 3)
        p.setPen(QColor(color))
        p.drawText(best, Qt.AlignCenter, text)
        return best

    def _flush_qt_label(self, p, area):
        q = getattr(self, "_pending_qt_label", None)
        self._pending_qt_label = None
        if q:
            self._label(p, area, q[0], q[1], q[2], "#9fe8ff", "#2a7fa0", QColor(4, 12, 22, 200), 9)

    def _draw_qt_link(self, p, vg_all, xy, area, dest, dlat, dlon):
        """Dashed cyan leg from the nearest QT jump point to the active target pin."""
        nq = vg_all.get("nearest_qt") if isinstance(vg_all.get("nearest_qt"), dict) else None
        if not dest or not nq:
            return
        qlat, qlon = vg_num(nq.get("lat")), vg_num(nq.get("lon"))
        if qlat is None or qlon is None:
            return
        a, b = xy(qlat, qlon), xy(dlat, dlon)
        if abs(a[0] - b[0]) > area.width() * 0.75:
            return
        pen = QPen(QColor(80, 220, 255, 190), 1.6, Qt.DashLine)
        p.setPen(pen)
        p.drawLine(QPointF(*a), QPointF(*b))
        if area.adjusted(-10, -10, 10, 10).contains(QPointF(*a)):
            qx, qy = a
            r = 7.0
            p.setBrush(QColor(10, 40, 60, 220))
            p.setPen(QPen(QColor("#50dcff"), 2.0))
            p.drawPolygon(QPolygonF([QPointF(qx, qy - r), QPointF(qx + r, qy), QPointF(qx, qy + r), QPointF(qx - r, qy)]))
            self._pending_qt_label = (qx, qy, "QT · " + str(nq.get("name") or ""))

    def _draw_pois(self, p, items, xy, area):
        self._hits = []
        for la, lo, pid, name, kind in items:
            qx, qy = xy(la, lo)
            if not area.adjusted(-10, -10, 10, 10).contains(QPointF(qx, qy)):
                continue
            if kind in ("qt", "qtnear"):
                rr = 5.0 if kind == "qtnear" else 4.0
                p.setBrush(QColor(8, 30, 46, 210))
                p.setPen(QPen(QColor("#50dcff") if kind == "qtnear" else QColor(80, 200, 240, 170),
                              1.8 if kind == "qtnear" else 1.2))
                p.drawPolygon(QPolygonF([QPointF(qx, qy - rr), QPointF(qx + rr, qy), QPointF(qx, qy + rr),
                                         QPointF(qx - rr, qy)]))
                if kind == "qtnear":
                    self._hits.append((qx, qy, pid))
                    continue
                self._hits.append((qx, qy, pid))
                continue
            if kind == "near":
                p.setBrush(QColor(32, 196, 180, 150))
                p.setPen(QPen(QColor("#7ff5e6"), 1.2))
                p.drawEllipse(QPointF(qx, qy), 3.6, 3.6)
            else:
                # saved pin: teardrop map pin
                p.setBrush(QColor("#7fd4ff"))
                p.setPen(QPen(QColor("#04121e"), 1.4))
                path = QPainterPath()
                path.moveTo(qx, qy)
                path.cubicTo(qx - 6.5, qy - 7.0, qx - 6.0, qy - 14.0, qx, qy - 14.0)
                path.cubicTo(qx + 6.0, qy - 14.0, qx + 6.5, qy - 7.0, qx, qy)
                p.drawPath(path)
                p.setBrush(QColor("#04121e"))
                p.setPen(Qt.NoPen)
                p.drawEllipse(QPointF(qx, qy - 9.0), 2.3, 2.3)
                self._label(p, area, qx, qy - 8, name[:22], "#c8ecff", None, QColor(4, 12, 22, 170), 9)
            self._hits.append((qx, qy, pid))

    def _draw_qrf_pins(self, p, xy, area):
        dash = getattr(self, "dash", None)
        if dash is None or not hasattr(dash, "active_qrf_pins"):
            return
        try:
            pins = dash.active_qrf_pins()
        except Exception:
            return
        self.painted_qrf = 0
        for q in pins:
            qx, qy = xy(float(q["lat"]), float(q["lon"]))
            if not area.adjusted(-14, -14, 14, 14).contains(QPointF(qx, qy)):
                continue
            draw_qrf_marker(p, qx, qy, str(q.get("label") or "QRF"), qrf_flash_on(), big=True)
            self.painted_qrf += 1

    def _draw_trail(self, p, vg_all, xy):
        tr = vg_all.get("trail") if isinstance(vg_all.get("trail"), list) else []
        pts = []
        for q in tr:
            if isinstance(q, (list, tuple)) and len(q) >= 2:
                la, lo = vg_num(q[0]), vg_num(q[1])
                if la is not None and lo is not None:
                    pts.append(xy(la, lo))
        n = len(pts)
        if n < 2:
            return
        p.save()
        p.setBrush(Qt.NoBrush)
        for i in range(1, n):
            a = int(35 + 200 * i / (n - 1))
            p.setPen(QPen(QColor(40, 224, 255, a), 1.4 + 1.4 * i / (n - 1), Qt.SolidLine, Qt.RoundCap))
            p.drawLine(QPointF(*pts[i - 1]), QPointF(*pts[i]))
        p.setPen(Qt.NoPen)
        for i, (x, y) in enumerate(pts[:-1]):
            p.setBrush(QColor(40, 224, 255, int(50 + 170 * (i + 1) / n)))
            p.drawEllipse(QPointF(x, y), 2.2, 2.2)
        p.restore()

    def _draw_route(self, p, a, b):
        """Yellow dashed Guide Me line from the ship (a) to the target (b), Spooner style."""
        ax, ay = a
        bx, by = b
        ln = math.hypot(bx - ax, by - ay)
        if ln < 4:
            return
        p.save()
        glow = QPen(QColor(255, 200, 60, 60), 7.0, Qt.SolidLine, Qt.RoundCap)
        p.setPen(glow)
        p.drawLine(QPointF(ax, ay), QPointF(bx, by))
        pen = QPen(QColor("#ffd23c"), 2.6, Qt.CustomDashLine, Qt.FlatCap)
        pen.setDashPattern([4.0, 3.0])
        p.setPen(pen)
        p.drawLine(QPointF(ax, ay), QPointF(bx, by))
        p.restore()

    def _draw_target(self, p, xy, dlat, dlon, name):
        dx, dy = xy(dlat, dlon)
        # target pin with a pulsing-style ring
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor(255, 210, 60, 120), 1.5))
        p.drawEllipse(QPointF(dx, dy), 15.0, 15.0)
        path = QPainterPath()
        path.moveTo(dx, dy)
        path.cubicTo(dx - 9.0, dy - 9.5, dx - 8.5, dy - 19.0, dx, dy - 19.0)
        path.cubicTo(dx + 8.5, dy - 19.0, dx + 9.0, dy - 9.5, dx, dy)
        p.setBrush(QColor("#ffd23c"))
        p.setPen(QPen(QColor("#3a2600"), 1.4))
        p.drawPath(path)
        p.setBrush(QColor("#3a2600"))
        p.setPen(Qt.NoPen)
        p.drawEllipse(QPointF(dx, dy - 12.5), 3.2, 3.2)
        f = QFont(UI_FONT, 10, QFont.Bold)
        tw = QFontMetrics(f).horizontalAdvance(name[:28].upper()) + 10
        th = 18
        self._label(p, self._area, dx, dy - 19, name[:28].upper(), "#ffe58a", "#ffd23c", QColor(20, 16, 4, 215), 10,
                    candidates=[(-tw / 2.0, -th - 3), (12, -th / 2.0), (-12 - tw, -th / 2.0),
                                (-tw / 2.0, 22), (12, -th - 3), (-12 - tw, -th - 3)])

    def _draw_ship(self, p, sx, sy, hdg, screen_hdg, cone_len=None):
        if hdg is not None and cone_len:
            a0 = screen_hdg - 22.0
            path = QPainterPath()
            path.moveTo(sx, sy)
            for i in range(13):
                a = math.radians(a0 + 44.0 * i / 12.0)
                path.lineTo(sx + math.sin(a) * cone_len, sy - math.cos(a) * cone_len)
            path.closeSubpath()
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(40, 224, 255, 38))
            p.drawPath(path)
        if hdg is not None:
            a = math.radians(screen_hdg)
            ln = 46.0 if not cone_len else min(46.0, cone_len * 0.55)
            ex, ey = sx + math.sin(a) * ln, sy - math.cos(a) * ln
            p.setPen(QPen(QColor("#28e0ff"), 2.0))
            p.drawLine(QPointF(sx, sy), QPointF(ex, ey))
            p.setBrush(QColor("#28e0ff"))
            p.setPen(Qt.NoPen)
            p.drawPolygon(QPolygonF([QPointF(ex + math.sin(a) * 7, ey - math.cos(a) * 7),
                                     QPointF(ex + math.sin(a + 2.5) * 6, ey - math.cos(a + 2.5) * 6),
                                     QPointF(ex + math.sin(a - 2.5) * 6, ey - math.cos(a - 2.5) * 6)]))
        # YOU: yellow ship arrow pointing along the heading
        a = math.radians(screen_hdg if hdg is not None else 0.0)
        def rp(fwd, side):
            return QPointF(sx + math.sin(a) * fwd + math.cos(a) * side,
                           sy - math.cos(a) * fwd + math.sin(a) * side)
        p.setPen(QPen(QColor(255, 220, 90, 90), 5.0))
        p.setBrush(Qt.NoBrush)
        p.drawEllipse(QPointF(sx, sy), 13.0, 13.0)
        arrow = QPolygonF([rp(15, 0), rp(-9, 9.5), rp(-4.5, 0), rp(-9, -9.5)])
        p.setBrush(QColor("#ffd23c"))
        p.setPen(QPen(QColor("#2a1c00"), 1.6))
        p.drawPolygon(arrow)
        vg_all = self.vg if isinstance(self.vg, dict) else {}
        est = vg_values(vg_all).get("spot.source") == "estimate"
        lab_ = L("YOU, ABOUT HERE") if est else L("YOU")
        f = QFont(UI_FONT, 9, QFont.Bold)
        tw = QFontMetrics(f).horizontalAdvance(lab_) + 10
        larea = getattr(self, "_area", None) or QRectF(self.rect()).adjusted(8, 26, -8, -24)
        self._label(p, larea, sx, sy, lab_, "#ffe58a", None, QColor(30, 24, 4, 215), 9,
                    candidates=[(-tw / 2.0, 17), (-tw / 2.0, -34), (16, -8), (-16 - tw, -8)])
        self._labels.append(QRectF(sx - 16, sy - 16, 32, 32))

    def _terrain(self, vg_all):
        if vg_all.get("map_available") and vg_all.get("map_body"):
            return self._map_image(str(vg_all.get("map_body")))
        return None

    # ---- orthographic globe (PLANET zoom)
    def _globe_image(self, img, lat0, lon0, size):
        """Warp an equirectangular PlanetFab image onto an orthographic globe (cached)."""
        key = (id(img), round(lat0, 1), round(lon0, 1), int(size))
        cache = self.__dict__.setdefault("_globe_cache", {})
        if key in cache:
            return cache[key]
        try:
            import numpy as np
            from PySide6.QtGui import QImage
            src = img.convertToFormat(QImage.Format_RGB888)
            w, h, bpl = src.width(), src.height(), src.bytesPerLine()
            buf = np.frombuffer(src.constBits(), dtype=np.uint8, count=bpl * h).reshape(h, bpl)[:, :w * 3]
            arr = buf.reshape(h, w, 3)
            n = int(size)
            g = (np.arange(n) + 0.5) / n * 2.0 - 1.0
            x = g[None, :].repeat(n, 0)
            y = -g[:, None].repeat(n, 1)
            rr = x * x + y * y
            inside = rr <= 1.0
            z = np.sqrt(np.clip(1.0 - rr, 0.0, 1.0))
            la0, lo0 = math.radians(lat0), math.radians(lon0)
            lat = np.arcsin(np.clip(y * math.cos(la0) + z * math.sin(la0), -1.0, 1.0))
            lon = lo0 + np.arctan2(x, z * math.cos(la0) - y * math.sin(la0))
            px = ((np.degrees(lon) + 180.0) % 360.0) / 360.0 * w
            py = (90.0 - np.degrees(lat)) / 180.0 * h
            xi = np.clip(px.astype(np.int64), 0, w - 1)
            yi = np.clip(py.astype(np.int64), 0, h - 1)
            rgb = arr[yi, xi].astype(np.float32)
            shade = (0.45 + 0.55 * z)[..., None]          # limb darkening
            rgb = np.clip(rgb * shade, 0, 255).astype(np.uint8)
            out = np.zeros((n, n, 4), dtype=np.uint8)
            out[..., 0] = rgb[..., 2]
            out[..., 1] = rgb[..., 1]
            out[..., 2] = rgb[..., 0]
            out[..., 3] = np.where(inside, 255, 0)
            qim = QImage(out.data, n, n, n * 4, QImage.Format_ARGB32).copy()
        except Exception:
            qim = None
        if len(cache) > 12:
            cache.clear()
        cache[key] = qim
        return qim

    def _paint_planet(self, p, area, vg_all, v, ship, dest, slat, slon, dlat, dlon):
        # Spooner-style orthographic globe centred on the ship (or the target / 0,0)
        if ship:
            lat0, lon0 = slat, slon
        elif dest:
            lat0, lon0 = dlat, dlon
        else:
            lat0, lon0 = 0.0, 0.0
        lat0 = max(-89.0, min(89.0, lat0))
        R = max(20.0, min(area.width(), area.height()) / 2.0 - 14.0)
        cx, cy = area.center().x(), area.center().y()
        disc = QRectF(cx - R, cy - R, 2 * R, 2 * R)

        def xy(lat, lon):
            x, y, vis = nav_ortho(lat, lon, lat0, lon0)
            if not vis:   # far side: push off the clip so markers/hits are skipped
                return -1e6, -1e6
            return cx + x * R, cy - y * R

        self._reserve_card(area, vg_all, v)
        p.save()
        p.setClipRect(area)
        # sphere base
        base = QRadialGradient(QPointF(cx - R * 0.35, cy - R * 0.35), R * 1.6)
        base.setColorAt(0.0, QColor("#12304a"))
        base.setColorAt(0.7, QColor("#0a1c2e"))
        base.setColorAt(1.0, QColor("#040c16"))
        p.setPen(Qt.NoPen)
        p.setBrush(base)
        p.drawEllipse(disc)
        img = self._terrain(vg_all)
        if img is not None:
            g = self._globe_image(img, lat0, lon0, int(2 * R))
            if g is not None:
                p.save()
                p.setRenderHint(QPainter.SmoothPixmapTransform, True)
                p.setOpacity(0.92)
                p.drawImage(disc, g)
                p.restore()
                p.setBrush(QColor(4, 10, 18, 40))
                p.setPen(Qt.NoPen)
                p.drawEllipse(disc)
        # graticule
        clip = QPainterPath()
        clip.addEllipse(disc)
        p.save()
        p.setClipPath(clip, Qt.IntersectClip)
        p.setBrush(Qt.NoBrush)
        for gl in range(-180, 180, 30):
            path, pen_on = QPainterPath(), False
            for k in range(0, 181, 3):
                x, y = xy(k - 90.0, float(gl))
                if x < -1e5:
                    pen_on = False
                    continue
                if not pen_on:
                    path.moveTo(x, y)
                    pen_on = True
                else:
                    path.lineTo(x, y)
            p.setPen(QPen(QColor(120, 200, 240, 95) if gl == 0 else QColor(120, 190, 230, 55), 1.0))
            p.drawPath(path)
        for gl in range(-60, 61, 30):
            path, pen_on = QPainterPath(), False
            for k in range(0, 361, 3):
                x, y = xy(float(gl), k - 180.0)
                if x < -1e5:
                    pen_on = False
                    continue
                if not pen_on:
                    path.moveTo(x, y)
                    pen_on = True
                else:
                    path.lineTo(x, y)
            p.setPen(QPen(QColor(120, 200, 240, 95) if gl == 0 else QColor(120, 190, 230, 55), 1.0))
            p.drawPath(path)
        p.restore()
        # limb + atmosphere glow
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor(80, 200, 255, 60), 6.0))
        p.drawEllipse(disc)
        p.setPen(QPen(QColor("#3fb6e6"), 1.6))
        p.drawEllipse(disc)
        # compass ring ticks + cardinal labels around the globe
        p.setFont(QFont(UI_FONT, 10, QFont.Bold))
        for deg in range(0, 360, 10):
            a = math.radians(deg)
            r1 = R + 4.0
            r2 = R + (11.0 if deg % 30 == 0 else 7.0)
            p.setPen(QPen(QColor(140, 215, 250, 200 if deg % 90 == 0 else 120), 1.4))
            p.drawLine(QPointF(cx + math.sin(a) * r1, cy - math.cos(a) * r1),
                       QPointF(cx + math.sin(a) * r2, cy - math.cos(a) * r2))
        p.restore()

        p.save()
        p.setClipRect(area)
        self._draw_trail(p, vg_all, xy)
        if ship and dest:
            a_, b_ = xy(slat, slon), xy(dlat, dlon)
            if a_[0] > -1e5 and b_[0] > -1e5:
                self._draw_route(p, a_, b_)
        self._draw_qt_link(p, vg_all, xy, area, dest, dlat, dlon)
        self._draw_pois(p, self._pois_for_map(vg_all), xy, area)
        self._draw_mission(p, vg_all, xy, area)
        self._draw_qrf_pins(p, xy, area)   # NB-77: QRF pins (incl. pins dropped from MAYDAY links) on the 3D globe too
        if dest and xy(dlat, dlon)[0] > -1e5:
            self._draw_target(p, xy, dlat, dlon, str(v.get("route.to.name") or L("DESTINATION")))
        if ship:
            sx, sy = xy(slat, slon)
            hdg = vg_num(v.get("guide.heading_deg"))
            if hdg is None:
                hdg = vg_num(self.hdg_fallback)
            self._draw_ship(p, sx, sy, hdg, hdg or 0.0)
        p.restore()
        p.setFont(QFont(UI_FONT, 9, QFont.Bold))
        p.setPen(QColor("#7fb4d4"))
        p.drawText(QRectF(area.right() - 150, area.top() + 2, 146, 16), Qt.AlignRight | Qt.AlignVCenter,
                   L("PLANET") + " · " + L("GLOBE"))
        self._flush_qt_label(p, area)
        self._draw_guide_card(p, area, vg_all, v)

    def _paint_tactical(self, p, area, vg_all, v, mode, slat, slon, dest, dlat, dlon):
        rng = dict((k, r) for k, _l, r in NAV_ZOOMS)[mode]
        cx, cy = area.center().x(), area.center().y()
        ppk = (min(area.width(), area.height()) / 2.0 - 6.0) / (rng * 1.06)     # px per km
        R = nav_radius_m(vg_all)
        hdg = vg_num(v.get("guide.heading_deg"))
        if hdg is None:
            hdg = vg_num(self.hdg_fallback)
        rot = self.hdg_up and hdg is not None
        th = math.radians(hdg) if rot else 0.0
        cs, sn = math.cos(th), math.sin(th)

        def xy(lat, lon):
            dx, dy = nav_local_km(lat, lon, slat, slon, R)
            if rot:   # rotate by -heading so the nose points straight up
                dx, dy = dx * cs - dy * sn, dx * sn + dy * cs
            return cx + dx * ppk, cy - dy * ppk

        self._reserve_card(area, vg_all, v)
        p.save()
        p.setClipRect(area)
        img = self._terrain(vg_all)
        if img is not None:
            ext = math.hypot(area.width(), area.height()) / 2.0 / ppk * 1.02       # km, covers rotation
            k = R / 1000.0 * math.pi / 180.0
            dlat_e = ext / k
            dlon_e = ext / (k * max(0.05, math.cos(math.radians(max(-89.0, min(89.0, slat))))))
            p.save()
            p.translate(cx, cy)
            if rot:
                p.rotate(-hdg)
            lat_hi, lat_lo = min(90.0, slat + dlat_e), max(-90.0, slat - dlat_e)
            if lat_hi > lat_lo:
                self._draw_terrain(p, img, slon - dlon_e, slon + dlon_e, lat_lo, lat_hi,
                                   lambda L: (L - slon) * k * math.cos(math.radians(max(-89.0, min(89.0, slat)))) * ppk,
                                   lambda La: -(La - slat) * k * ppk, area)
            p.restore()
        # range rings
        for rr in NAV_RINGS[mode]:
            rp = rr * ppk
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(QColor(127, 212, 255, 120), 1.2, Qt.DashLine if rr != rng else Qt.SolidLine))
            p.drawEllipse(QPointF(cx, cy), rp, rp)
            lab_a = math.radians(225.0 if not rot else 225.0 - hdg)
            lx, ly = cx + math.sin(lab_a) * rp, cy - math.cos(lab_a) * rp
            p.setFont(QFont(MONO_FONT, 8, QFont.Bold))
            p.setPen(QColor("#7fb4d4"))
            txt = (f"{rr:g} km")
            p.drawText(QRectF(lx - 30, ly - 8, 60, 16), Qt.AlignCenter, txt)
        # north arrow when heading-up
        if rot:
            na = math.radians(-hdg)      # direction of north on screen
            rad = min(area.width(), area.height()) / 2.0 - 16.0
            nx, ny = cx + math.sin(na) * rad, cy - math.cos(na) * rad
            p.setPen(QPen(QColor("#28e0ff"), 2.0))
            bx, by = cx + math.sin(na) * (rad - 18.0), cy - math.cos(na) * (rad - 18.0)
            p.drawLine(QPointF(bx, by), QPointF(nx, ny))
            p.setBrush(QColor("#28e0ff"))
            p.drawPolygon(QPolygonF([QPointF(nx + math.sin(na) * 6, ny - math.cos(na) * 6),
                                     QPointF(nx + math.sin(na + 2.5) * 5, ny - math.cos(na + 2.5) * 5),
                                     QPointF(nx + math.sin(na - 2.5) * 5, ny - math.cos(na - 2.5) * 5)]))
            tx, ty = cx + math.sin(na) * (rad - 30.0), cy - math.cos(na) * (rad - 30.0)
            p.setFont(QFont(UI_FONT, 11, QFont.Bold))
            p.drawText(QRectF(tx - 10, ty - 10, 20, 20), Qt.AlignCenter, "N")
        self._draw_trail(p, vg_all, xy)
        if dest:
            dx, dy = xy(dlat, dlon)
            self._draw_route(p, (cx, cy), (dx, dy))
        self._draw_qt_link(p, vg_all, xy, area, dest, dlat, dlon)
        self._draw_pois(p, self._pois_for_map(vg_all), xy, area)
        self._draw_mission(p, vg_all, xy, area)
        self._draw_qrf_pins(p, xy, area)
        if dest:
            self._draw_target(p, xy, dlat, dlon, str(v.get("route.to.name") or L("DESTINATION")))
        screen_hdg = 0.0 if rot else (hdg or 0.0)
        self._draw_ship(p, cx, cy, hdg, screen_hdg, cone_len=rng * ppk * 0.62)
        # heading vector: thin cyan line ahead of the nose out to the outer ring
        if hdg is not None:
            a = math.radians(screen_hdg)
            l0, l1 = 20.0, rng * ppk * 1.0
            pen = QPen(QColor(40, 224, 255, 150), 1.4, Qt.DashLine)
            p.setPen(pen)
            p.drawLine(QPointF(cx + math.sin(a) * l0, cy - math.cos(a) * l0),
                       QPointF(cx + math.sin(a) * l1, cy - math.cos(a) * l1))
        p.restore()
        self._draw_compass_rose(p, area, hdg if rot else 0.0, vg_target_bearing(vg_all))
        p.setFont(QFont(UI_FONT, 9, QFont.Bold))
        p.setPen(QColor("#7fb4d4"))
        p.drawText(QRectF(area.right() - 150, area.top() + 2, 146, 16), Qt.AlignRight | Qt.AlignVCenter,
                   f"{mode} KM · " + (L("HDG-UP") if rot else L("N-UP")))
        self._flush_qt_label(p, area)
        self._draw_guide_card(p, area, vg_all, v)

    def _draw_compass_rose(self, p, area, north_offset, target_brg):
        """Compass ring around the tactical view: ticks every 10°, N/E/S/W labels, amber target pip."""
        cx, cy = area.center().x(), area.center().y()
        R = min(area.width(), area.height()) / 2.0 - 3.0
        if R < 40:
            return
        p.save()
        p.setClipRect(area)
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor(60, 150, 200, 110), 1.2))
        p.drawEllipse(QPointF(cx, cy), R, R)
        off = north_offset or 0.0
        for deg in range(0, 360, 10):
            a = math.radians(deg - off)
            major = deg % 30 == 0
            r1 = R - (9.0 if major else 5.0)
            p.setPen(QPen(QColor(150, 220, 255, 210 if deg % 90 == 0 else (150 if major else 90)), 1.4 if major else 1.0))
            p.drawLine(QPointF(cx + math.sin(a) * r1, cy - math.cos(a) * r1),
                       QPointF(cx + math.sin(a) * R, cy - math.cos(a) * R))
        p.setFont(QFont(UI_FONT, 10, QFont.Bold))
        for deg, lab_ in ((0, "N"), (90, "E"), (180, "S"), (270, "W")):
            a = math.radians(deg - off)
            rr = R - 19.0
            x, y = cx + math.sin(a) * rr, cy - math.cos(a) * rr
            p.setPen(QColor("#ff6a4d") if deg == 0 else QColor("#bfe6ff"))
            p.drawText(QRectF(x - 10, y - 9, 20, 18), Qt.AlignCenter, lab_)
        tb = vg_num(target_brg)
        if tb is not None:
            a = math.radians(tb - off)
            tx, ty = cx + math.sin(a) * (R - 2.0), cy - math.cos(a) * (R - 2.0)
            p.setPen(QPen(QColor("#3a2600"), 1.0))
            p.setBrush(QColor("#ffd23c"))
            p.drawPolygon(QPolygonF([
                QPointF(tx - math.sin(a) * 11, ty + math.cos(a) * 11),
                QPointF(tx + math.cos(a) * 6, ty + math.sin(a) * 6),
                QPointF(tx - math.cos(a) * 6, ty - math.sin(a) * 6)]))
        # own heading lubber mark at the top when heading-up
        if north_offset:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor("#28e0ff"))
            p.drawPolygon(QPolygonF([QPointF(cx, cy - R + 10), QPointF(cx - 6, cy - R - 1), QPointF(cx + 6, cy - R - 1)]))
        p.restore()

    def _guide_card_rect(self, area):
        cw = min(380.0, area.width() - 24.0)
        ch = 92.0
        return QRectF(area.center().x() - cw / 2.0, area.bottom() - ch - 6.0, cw, ch)

    def _reserve_card(self, area, vg_all, v):
        route = vg_all.get("route") if isinstance(vg_all.get("route"), dict) else {}
        if v.get("route.to.name") and route.get("active"):
            self._avoid.append(self._guide_card_rect(area).adjusted(-4, -4, 4, 4))

    def _draw_guide_card(self, p, area, vg_all, v):
        """Floating Guide Me card at the top of the map: heading tape + target diamond,
        '<dist> · TARGET', and the inline cue ('Turn left 36°' / 'Behind you' / 'On course')."""
        route = vg_all.get("route") if isinstance(vg_all.get("route"), dict) else {}
        name = v.get("route.to.name")
        if not name or not route.get("active"):
            return
        hdg = vg_num(v.get("guide.heading_deg"))
        if hdg is None:
            hdg = vg_num(self.hdg_fallback)
        card = self._guide_card_rect(area)
        cw, ch = card.width(), card.height()
        p.save()
        p.setPen(QPen(QColor("#3a5a2a") if False else QColor("#6b5a1e"), 1.4))
        p.setBrush(QColor(6, 10, 14, 225))
        p.drawRoundedRect(card, 6, 6)
        tape = QRectF(card.left() + 8, card.top() + 5, cw - 16, 30)
        if hdg is not None:
            p.save()
            p.setClipRect(tape)
            cx = tape.center().x()
            ppd = tape.width() / 120.0
            h = hdg % 360.0
            start = int(math.floor((h - 60) / 5.0) * 5)
            cards = {0: "N", 45: "NE", 90: "E", 135: "SE", 180: "S", 225: "SW", 270: "W", 315: "NW"}
            for deg in range(start, start + 130, 5):
                x = cx + (deg - h) * ppd
                dd = deg % 360
                major = dd % 15 == 0
                p.setPen(QPen(QColor("#d8e6ee") if major else QColor("#6f8594"), 1.2 if major else 1.0))
                p.drawLine(QPointF(x, tape.bottom()), QPointF(x, tape.bottom() - (9 if major else 5)))
                if major:
                    p.setFont(QFont(MONO_FONT, 9, QFont.Bold))
                    p.setPen(QColor("#f2f7fa") if dd in cards else QColor("#b8c8d2"))
                    p.drawText(QRectF(x - 18, tape.top(), 36, 16), Qt.AlignCenter, cards.get(dd, f"{dd:03d}"))
            brg = vg_target_bearing(vg_all)
            if brg is not None:
                delta = ((brg - h + 540.0) % 360.0) - 180.0
                x = cx + delta * ppd
                yb = tape.bottom() + 1
                p.setPen(QPen(QColor("#3a2600"), 1.0))
                p.setBrush(QColor("#ffd23c"))
                if x < tape.left() + 7 or x > tape.right() - 7:
                    left = x < tape.left() + 7
                    ex = tape.left() + 2 if left else tape.right() - 2
                    sg = -1.0 if left else 1.0
                    p.drawPolygon(QPolygonF([QPointF(ex + sg * 9, yb - 7), QPointF(ex, yb - 13), QPointF(ex, yb - 1)]))
                else:
                    r = 6.0
                    p.drawPolygon(QPolygonF([QPointF(x, yb - 2 * r), QPointF(x + r, yb - r), QPointF(x, yb),
                                             QPointF(x - r, yb - r)]))
            p.restore()
            p.setPen(QPen(QColor("#ffffff"), 1.4))
            p.drawLine(QPointF(tape.center().x(), tape.top() + 14), QPointF(tape.center().x(), tape.bottom() + 2))
        dist = v.get("guide.distance_text") or v.get("route.distance_text") or ""
        line = (f"{dist} · " if dist else "") + str(name).upper()
        p.setFont(QFont(UI_FONT, 13, QFont.Black))
        fm = QFontMetrics(p.font())
        p.setPen(QColor("#ffd23c"))
        p.drawText(QRectF(card.left() + 8, card.top() + 37, cw - 16, 22), Qt.AlignCenter,
                   fm.elidedText(line, Qt.ElideRight, int(cw - 16)))
        cue = nav_cue_text(vg_all)
        kind = nav_cue_parts(vg_all)[0]
        c3 = nav_3d_cue(vg_all)
        if c3:
            kind = "arrived" if c3[0] == L("ARRIVED") else "3d"
        if not cue:
            cue = L(str(v.get("guide.note"))) if v.get("guide.note") else L("TARGET SET")
        eta = v.get("guide.eta_text")
        if eta and kind not in (None, "arrived"):
            cue += f"   ·   {L('ETA')} {eta}"
        col = nav_cue_color(vg_all) if kind else "#ffb62e"
        if kind == "left":
            cue = "◀  " + cue
        elif kind == "right":
            cue = cue + "  ▶"
        elif kind == "behind":
            cue = "◀▶  " + cue
        p.setFont(QFont(UI_FONT, 12, QFont.Bold))
        p.setPen(QColor(col))
        p.drawText(QRectF(card.left() + 8, card.top() + 62, cw - 16, 22), Qt.AlignCenter, cue)
        p.restore()

    def mousePressEvent(self, e):
        try:
            pos = e.position()
        except AttributeError:
            pos = e.pos()
        best, bd, bhit = None, 18.0, None
        for hit in getattr(self, "_hits", []):
            hx, hy, pid = hit[0], hit[1], hit[2]
            d = math.hypot(pos.x() - hx, pos.y() - hy)
            if d <= bd:
                best, bd, bhit = pid, d, hit
        if best and self.dash is not None:
            panel = self.parent()
            done = panel._after if hasattr(panel, "_after") else None
            if best == "mission_obj" and bhit is not None and len(bhit) > 3:
                mp = bhit[3]
                self.dash.extras_call("/api/nav/target", {"lat": mp.get("lat"), "lon": mp.get("lon"),
                                                          "name": "★ " + str(mp.get("name") or "MISSION OBJ"),
                                                          "body": mp.get("body")}, done)
            else:
                self.dash.extras_call("/api/nav/target", {"id": best}, done)
            e.accept()
            return
        super().mousePressEvent(e)

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        W, H = float(self.width()), float(self.height())
        THM.fill_bg(p, self.rect(), self, QColor("#040a12"))
        p.setPen(QPen(QColor("#153c59"), 1.0))
        p.drawRect(QRectF(0.5, 0.5, W - 1, H - 1))
        self._hits = []
        self._labels = []
        self._avoid = []
        self._area = None
        v = vg_values(self.vg)
        link = (self.vg or {}).get("link") or {}
        vg_all = self.vg if isinstance(self.vg, dict) else {}
        slat, slon = vg_num(v.get("spot.lat_deg")), vg_num(v.get("spot.lon_deg"))
        dlat, dlon = vg_num(v.get("route.to.lat_deg")), vg_num(v.get("route.to.lon_deg"))
        ship = slat is not None and slon is not None
        dest = dlat is not None and dlon is not None
        if dest and self._hide_3d_target(vg_all):
            dest = False          # deep-space / 3D target: its lat/lon is not a spot on this map
        top, bot = 26.0, 24.0
        area = QRectF(8, top, max(10.0, W - 16), max(10.0, H - top - bot))
        self._area = area
        mode = self.zoom_mode()
        if mode != "planet" and not ship:
            mode = "planet"
        if not ship and not dest and not isinstance(vg_all.get("mission_poi"), dict):
            p.setFont(QFont(UI_FONT, 13, QFont.Bold))
            p.setPen(QColor("#7fb4d4"))
            msg = L("READY · HIT PING LOC") if link.get("connected") else (link.get("hint") or L("READY · HIT PING LOC"))
            p.drawText(area, Qt.AlignCenter | Qt.TextWordWrap, msg)
            if link.get("connected"):
                p.setFont(QFont(UI_FONT, 10))
                p.setPen(C_MUTED)
                p.drawText(area.adjusted(0, 56, 0, 0), Qt.AlignHCenter | Qt.AlignTop | Qt.TextWordWrap,
                           L("Tap PING LOC to copy your position"))
        elif mode == "planet":
            self._paint_planet(p, area, vg_all, v, ship, dest, slat, slon, dlat, dlon)
        else:
            self._paint_tactical(p, area, vg_all, v, mode, slat, slon, dest, dlat, dlon)
        body = v.get("spot.body_name") or v.get("route.body_name") or ""
        p.setFont(QFont(UI_FONT, 11, QFont.Bold))
        p.setPen(C_CYAN)
        p.drawText(QRectF(8, 3, W * 0.5, 20), Qt.AlignLeft | Qt.AlignVCenter, str(body).upper() or L("NAV MAP"))
        sun = v.get("sun.line")
        if sun:
            p.setPen(QColor("#ffe3a8") if v.get("sun.is_day") is not False else QColor("#8fb8ff"))
            p.setFont(QFont(UI_FONT, 10, QFont.Bold))
            p.drawText(QRectF(W * 0.4, 3, W * 0.6 - 8, 20), Qt.AlignRight | Qt.AlignVCenter, str(sun))
        if ship:
            alt = vg_num(v.get("spot.alt_m"))
            spot_d = vg_all.get("spot") if isinstance(vg_all.get("spot"), dict) else {}
            if spot_d.get("deep_space") and spot_d.get("xyz_text"):
                txt = L("DEEP SPACE") + "   " + str(spot_d["xyz_text"])
            else:
                txt = f"LAT {slat:.4f}°   LON {slon:.4f}°" + (f"   ALT {alt:,.0f} m" if alt is not None else "")
            scar = spot_d.get("scar")
            if scar:
                txt += f"   SCAR {scar}"
            if v.get("spot.source") == "estimate":
                txt += "   ~EST"
            p.setFont(QFont(MONO_FONT, 9, QFont.Bold))
            p.setPen(QColor("#bfe6ff"))
            p.drawText(QRectF(8, H - 20, W - 16, 18), Qt.AlignLeft | Qt.AlignVCenter, txt)
        p.end()


def b_font():
    f = QFont(UI_FONT, 11, QFont.Bold)
    return f


class NavPanel(QWidget):
    """NAV view for the Edge: 2D map (left) + steering + standalone POI controls/list (right)."""

    def __init__(self, dash):
        super().__init__(dash)
        self.dash = dash
        self.vg = None
        h = QHBoxLayout(self)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(8)
        self.map = NavMap(self)
        mapcol = QVBoxLayout()
        mapcol.setSpacing(4)
        tb = QHBoxLayout()
        tb.setSpacing(4)
        self.zoomBtns = {}
        for key, label, _r in NAV_ZOOMS:
            b = Btn(label if key != "planet" else L("PLANET"), "cyan" if key == "25" else "", cut=5.0)
            b.setFixedHeight(30)
            b.clicked.connect(lambda _=False, k=key: self.pick_zoom(k))
            tb.addWidget(b, 1)
            self.zoomBtns[key] = b
        self.orientBtn = Btn(L("N-UP"), cut=5.0)
        self.orientBtn.setFixedHeight(30)
        self.orientBtn.setToolTip("North-up / heading-up (tactical zoom)")
        self.orientBtn.clicked.connect(self.toggle_orient)
        tb.addWidget(self.orientBtn, 1)
        self.trkBtn = Btn(L("CLR TRK"), cut=5.0)
        self.trkBtn.setFixedHeight(30)
        self.trkBtn.setToolTip("Clear the breadcrumb trail")
        self.trkBtn.clicked.connect(self.clear_trail)
        tb.addWidget(self.trkBtn, 1)
        mapcol.addLayout(tb, 0)
        mapcol.addWidget(self.map, 1)
        h.addLayout(mapcol, 58)

        side = QVBoxLayout()
        side.setSpacing(6)
        ghead = QHBoxLayout()
        ghead.setSpacing(6)
        self.guideTitle = QLabel(L("GUIDE ME"))
        self.guideTitle.setStyleSheet("color:#ffd23c;font-size:12px;font-weight:900;letter-spacing:.16em")
        ghead.addWidget(self.guideTitle, 0)
        self.dest = lab(L("NO DESTINATION"), "h3")
        self.dest.setStyleSheet("color:#ffe3a8;font-size:14px;font-weight:800;letter-spacing:0px")
        self.dest.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        ghead.addWidget(self.dest, 1)
        side.addLayout(ghead, 0)
        self.cue = QLabel("—")
        self.cue.setAlignment(Qt.AlignCenter)
        self.cue.setMinimumHeight(52)
        self.cue.setMaximumHeight(58)
        self.cue.setWordWrap(True)
        side.addWidget(self.cue, 0)
        self.stats = QLabel("")
        self.stats.setTextFormat(Qt.RichText)
        self.stats.setAlignment(Qt.AlignCenter)
        self.stats.setStyleSheet("font-family:Consolas;font-size:14px;color:#cfe7ff")
        side.addWidget(self.stats, 0)

        # QRF / MAYDAY pins from orgmates (Org Relay): info + 1-tap GUIDE ME / DISMISS
        self.qrfCard = QFrame()
        self.qrfCard.setObjectName("qrfNavCard")
        self.qrfCard.setStyleSheet("QFrame#qrfNavCard{background:#2a0608;border:2px solid #ff3b3b;border-radius:6px;}")
        qc = QVBoxLayout(self.qrfCard)
        qc.setContentsMargins(8, 6, 8, 6)
        qc.setSpacing(4)
        self.qrfInfo = QLabel("")
        self.qrfInfo.setWordWrap(True)
        self.qrfInfo.setStyleSheet("color:#ffd0d0;font-size:13px;font-weight:800;background:transparent;border:none;")
        qc.addWidget(self.qrfInfo)
        qrow = QHBoxLayout()
        qrow.setSpacing(6)
        self.qrfGuideBtn = Btn(L("GUIDE ME"), "warn", cut=5.0)
        self.qrfGuideBtn.setMinimumHeight(38)
        self.qrfGuideBtn.clicked.connect(self.guide_qrf)
        qrow.addWidget(self.qrfGuideBtn, 2)
        self.qrfDismissBtn = Btn("DISMISS", cut=5.0)
        self.qrfDismissBtn.setMinimumHeight(38)
        self.qrfDismissBtn.clicked.connect(self.dismiss_qrf)
        qrow.addWidget(self.qrfDismissBtn, 1)
        qc.addLayout(qrow)
        side.addWidget(self.qrfCard, 0)
        self.qrfCard.hide()

        row = QHBoxLayout()
        row.setSpacing(6)
        self.posFixBtn = Btn("POS FIX", "cyan", cut=8.0)
        self.posFixBtn.setStyleSheet("font-size:14px;")
        self.posFixBtn.setToolTip("Manual position fix: runs /showlocation in chat to grab planetary lat/lon.")
        self.posFixBtn.setMinimumHeight(50)
        self.posFixBtn.clicked.connect(self.pos_fix)
        row.addWidget(self.posFixBtn, 3)
        self.autoBtn = Btn("AUTO: OFF", cut=6.0)
        self.autoBtn.setMinimumHeight(50)
        self.autoBtn.setToolTip("Optional auto /showlocation every 30 s or 60 s (OFF by default; only while Star Citizen is focused)")
        self.autoBtn.clicked.connect(self.cycle_autoping)
        row.addWidget(self.autoBtn, 2)
        self.chatBtn = Btn(L("CHAT"), cut=6.0)
        self.chatBtn.setMinimumHeight(50)
        self.chatBtn.setToolTip("Toggle Star Citizen chat (F12)")
        self.chatBtn.clicked.connect(self.chat_toggle)
        row.addWidget(self.chatBtn, 1)
        self.vgBtn = Btn("VG POI", "warn", cut=6.0)
        self.vgBtn.setMinimumHeight(50)
        self.vgBtn.setToolTip("Open VerseGuide POI search in the browser")
        self.vgBtn.clicked.connect(self.open_vg)
        row.addWidget(self.vgBtn, 1)
        side.addLayout(row, 0)

        row2 = QHBoxLayout()
        row2.setSpacing(6)
        self.saveBtn = Btn("◆ " + L("SAVE SHIP/BASE"), "warn", cut=6.0)
        self.saveBtn.setStyleSheet("font-size:14px;")
        self.saveBtn.setToolTip(L("SAVE HERE"))
        self.saveBtn.setMinimumHeight(42)
        self.saveBtn.clicked.connect(self.save_here)
        row2.addWidget(self.saveBtn, 1)
        self.pasteBtn = Btn(L("+ PASTE POI"), cut=6.0)
        self.pasteBtn.setMinimumHeight(42)
        self.pasteBtn.clicked.connect(self.toggle_paste)
        row2.addWidget(self.pasteBtn, 1)
        self.clearBtn = Btn(L("CLEAR"), cut=6.0)
        self.clearBtn.setMinimumHeight(42)
        self.clearBtn.clicked.connect(self.clear_target)
        row2.addWidget(self.clearBtn, 1)
        side.addLayout(row2, 0)

        # inline "paste a POI" form (touch friendly; no modal dialog)
        self.pasteBox = QWidget()
        pf = QVBoxLayout(self.pasteBox)
        pf.setContentsMargins(0, 0, 0, 0)
        pf.setSpacing(4)
        edit_css = ("QLineEdit{background:#050d18;color:#dff8ff;border:1px solid #2a6a94;padding:4px 6px;"
                    "font-size:14px;selection-background-color:#1f5a80}")
        self.nameEdit = QLineEdit()
        self.nameEdit.setPlaceholderText(L("POI name (optional)"))
        self.nameEdit.setStyleSheet(edit_css)
        self.nameEdit.setMinimumHeight(34)
        pf.addWidget(self.nameEdit)
        cr = QHBoxLayout()
        cr.setSpacing(4)
        self.coordEdit = QLineEdit()
        self.coordEdit.setPlaceholderText(L("lat, lon  /  x, y, z  /  /showlocation x y z  /  SCAR 12T-NF47 / G"))
        self.coordEdit.setStyleSheet(edit_css)
        self.coordEdit.setMinimumHeight(34)
        self.coordEdit.returnPressed.connect(self.add_pasted)
        cr.addWidget(self.coordEdit, 1)
        self.addBtn = Btn(L("ADD"), "cyan", cut=5.0)
        self.addBtn.setFixedSize(70, 34)
        self.addBtn.clicked.connect(self.add_pasted)
        cr.addWidget(self.addBtn, 0)
        pf.addLayout(cr)
        self.pasteBox.hide()
        side.addWidget(self.pasteBox, 0)

        nhead = QHBoxLayout()
        self.nearTitle = QLabel(L("NEARBY"))
        self.nearTitle.setStyleSheet("color:#5fd8c8;font-size:11px;font-weight:800;letter-spacing:.1em")
        nhead.addWidget(self.nearTitle, 1)
        self.dbBtn = Btn("↻ " + L("POI DB"), cut=4.0)
        self.dbBtn.setFixedHeight(24)
        self.dbBtn.setToolTip("Refresh the StarMap POI database (starmap.space)")
        self.dbBtn.clicked.connect(self.refresh_db)
        nhead.addWidget(self.dbBtn, 0)
        side.addLayout(nhead, 0)
        self.nearList = QWidget()
        self.nearLay = QVBoxLayout(self.nearList)
        self.nearLay.setContentsMargins(0, 0, 0, 0)
        self.nearLay.setSpacing(3)
        self.nearLay.addStretch(1)
        nsc = QScrollArea()
        nsc.setWidgetResizable(True)
        nsc.setFrameShape(QFrame.NoFrame)
        nsc.setStyleSheet("QScrollArea{background:#040a12;border:none} QScrollArea>QWidget>QWidget{background:#040a12}")
        nsc.viewport().setStyleSheet("background:#040a12")
        self.nearList.setStyleSheet("background:#040a12")
        nsc.setWidget(self.nearList)
        nsc.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        nsc.setMinimumHeight(70)
        QScroller.grabGesture(nsc.viewport(), QScroller.LeftMouseButtonGesture)
        side.addWidget(nsc, 1)
        self.nearEmpty = QLabel("")
        self.nearEmpty.setStyleSheet("color:#5d84a6;font-size:12px")
        self.nearEmpty.setAlignment(Qt.AlignCenter)
        self.nearEmpty.setWordWrap(True)
        side.addWidget(self.nearEmpty, 0)

        head = QHBoxLayout()
        self.poiTitle = QLabel(L("SAVED POIS"))
        self.poiTitle.setStyleSheet("color:#7fb4d4;font-size:11px;font-weight:800;letter-spacing:.1em")
        head.addWidget(self.poiTitle, 1)
        side.addLayout(head, 0)
        self.poiList = QWidget()
        self.poiLay = QVBoxLayout(self.poiList)
        self.poiLay.setContentsMargins(0, 0, 0, 0)
        self.poiLay.setSpacing(4)
        self.poiLay.addStretch(1)
        sc = QScrollArea()
        sc.setWidgetResizable(True)
        sc.setFrameShape(QFrame.NoFrame)
        sc.setStyleSheet("QScrollArea{background:#040a12;border:none} QScrollArea>QWidget>QWidget{background:#040a12}")
        sc.viewport().setStyleSheet("background:#040a12")
        self.poiList.setStyleSheet("background:#040a12")
        sc.setWidget(self.poiList)
        sc.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        QScroller.grabGesture(sc.viewport(), QScroller.LeftMouseButtonGesture)
        side.addWidget(sc, 1)
        self.empty = QLabel(L("No saved POIs yet"))
        self.empty.setStyleSheet("color:#5d84a6;font-size:12px")
        self.empty.setAlignment(Qt.AlignCenter)
        side.addWidget(self.empty, 0)

        self.link = QLabel("")
        self.link.setWordWrap(True)
        self.link.setStyleSheet("font-size:12px;color:#7fb4d4;font-weight:700")
        side.addWidget(self.link, 0)
        h.addLayout(side, 42)
        self._cue_style = ""
        self._poi_key = None
        self._near_key = None

    # ---- actions
    def _after(self, res):
        if isinstance(res, dict):
            if isinstance(res.get("vg"), dict):
                self.dash.apply_vg(res["vg"])
            txt = res.get("text") or res.get("error") or res.get("message")
            if txt:
                self.dash.toast(str(txt))

    def ping(self):
        self.dash.extras_call("/api/nav/radar-ping", {}, self._after)

    def pos_fix(self):
        self.dash.extras_call("/api/nav/pos-fix", {}, self._after)

    def guide_qrf(self):
        pins = self.dash.active_qrf_pins()
        if not pins:
            return
        q = pins[0]
        self.dash.extras_call("/api/nav/target", {"lat": q.get("lat"), "lon": q.get("lon"),
                                                  "name": str(q.get("label") or "QRF"),
                                                  "body": q.get("body") or None}, self._after)

    def dismiss_qrf(self):
        pins = self.dash.active_qrf_pins()
        if pins:
            self.dash.dismiss_qrf_pin(pins[0].get("id"))

    def refresh_qrf_card(self):
        pins = self.dash.active_qrf_pins()
        if not pins:
            self.qrfCard.hide()
            return
        lines = []
        for q in pins[:2]:
            bits = [str(q.get("label") or "QRF")]
            if q.get("distance_text"):
                bits.append(str(q["distance_text"]))
            if q.get("bearing_deg") is not None:
                bits.append(f"BRG {int(round(q['bearing_deg'])) % 360:03d}°")
            if q.get("nearest_qt"):
                bits.append("near " + str(q["nearest_qt"]))
            if q.get("ship"):
                bits.append(str(q["ship"]))
            left = q.get("expires_in_s")
            if left is not None:
                bits.append(f"{max(0, int(left // 60))} min left")
            lines.append("  ·  ".join(bits))
        if len(pins) > 2:
            lines.append(f"+{len(pins) - 2} more QRF")
        self.qrfInfo.setText("\n".join(lines))
        self.qrfCard.show()

    def cycle_autoping(self):
        cur = int((self.vg or {}).get("autoping_s") or 0)
        nxt = {0: 30, 30: 60}.get(cur, 0)
        self.dash.extras_call("/api/nav/autoping", {"interval_s": nxt}, self._after)

    def pick_zoom(self, key):
        self.map.set_zoom(key)
        self._sync_toolbar()

    def toggle_orient(self):
        self.map.toggle_hdg_up()
        self._sync_toolbar()

    def clear_trail(self):
        self.dash.extras_call("/api/nav/trail/clear", {}, self._after)

    def _sync_toolbar(self):
        mode = self.map.zoom_mode()
        for k, b in self.zoomBtns.items():
            b.set_st("cyan" if k == mode else "")
        up = bool(self.map.hdg_up)
        self.orientBtn.setText(L("HDG-UP") if up else L("N-UP"))
        self.orientBtn.set_st("cyan" if up else "")
        ap = int((self.vg or {}).get("autoping_s") or 0)
        self.autoBtn.setText(L("AUTO: OFF") if ap <= 0 else L(f"AUTO: {ap}s"))
        self.autoBtn.set_st("warn" if ap > 0 else "")

    def open_vg(self):
        vg_open_browser(VG_HOME)

    def chat_toggle(self):
        self.dash.extras_call("/api/chat-toggle", {}, self._after)

    def save_here(self):
        name = self.nameEdit.text().strip() if self.pasteBox.isVisible() else ""
        self.dash.extras_call("/api/nav/poi", {"name": name} if name else {}, self._after)
        if name:
            self.nameEdit.clear()

    def toggle_paste(self):
        self.pasteBox.setVisible(self.pasteBox.isHidden())
        if self.pasteBox.isVisible():
            self.coordEdit.setFocus()

    def add_pasted(self):
        coords = self.coordEdit.text().strip()
        if not coords:
            self.dash.toast(L("Paste lat, lon, /showlocation or SCAR text first"))
            return
        body = {"name": self.nameEdit.text().strip(), "coords": coords}

        def done(res, _coords=coords):
            self._after(res)
            if isinstance(res, dict) and res.get("ok"):
                if self.coordEdit.text().strip() == _coords:
                    self.coordEdit.clear()
                    self.nameEdit.clear()
            elif self.coordEdit.text().strip() == "":
                self.coordEdit.setText(_coords)     # rejected: keep the text so it can be fixed

        self.dash.extras_call("/api/nav/poi", body, done)

    def clear_target(self):
        self.dash.extras_call("/api/nav/target", {"id": None}, self._after)

    def target_poi(self, pid):
        self.dash.extras_call("/api/nav/target", {"id": pid}, self._after)

    def delete_poi(self, pid):
        self.dash.extras_call(f"/api/nav/poi/{pid}/delete", {}, self._after)

    def save_nearby(self, pid):
        self.dash.extras_call("/api/nav/poi", {"id": pid}, self._after)

    def refresh_db(self):
        self.dash.extras_call("/api/nav/poi-db/refresh", {}, self._after)

    def _rebuild_nearby(self, near, db, has_fix):
        key = json.dumps([[q.get("id"), q.get("name"), q.get("type"), q.get("distance_text"),
                           q.get("bearing_deg"), bool(q.get("active"))] for q in near]
                         + [db.get("loaded"), db.get("count"), bool(has_fix)], default=str)
        if key == self._near_key:
            return
        self._near_key = key
        while self.nearLay.count() > 1:
            it = self.nearLay.takeAt(0)
            w = it.widget()
            if w is not None:
                w.deleteLater()
        for q in near:
            pid = str(q.get("id"))
            on = bool(q.get("active"))
            rw = QWidget()
            rl = QHBoxLayout(rw)
            rl.setContentsMargins(0, 0, 0, 0)
            rl.setSpacing(4)
            label = str(q.get("name") or "POI")
            fm_ = QFontMetrics(b_font())
            if q.get("type") and fm_.horizontalAdvance(label + f"  ·  {q['type']}") < 250:
                label += f"  ·  {q['type']}"
            if fm_.horizontalAdvance(label) > 250:
                label = fm_.elidedText(label, Qt.ElideRight, 250)
            if q.get("distance_text"):
                label += f"   {q['distance_text']}"
            if q.get("bearing_deg") is not None:
                label += f" @ {int(round(q['bearing_deg'])) % 360:03d}°"
            b = Btn(("▶ " if on else "") + label, "warn" if on else "", cut=5.0)
            b.setMinimumHeight(34)
            b.setStyleSheet(b.styleSheet() + "text-align:left;padding-left:10px;color:#bff7ee;")
            b.clicked.connect(lambda _=False, k=pid: self.target_poi(k))
            rl.addWidget(b, 1)
            sv = Btn("+", "", cut=5.0)
            sv.setFixedSize(36, 34)
            sv.setToolTip(L("Save to POIs"))
            sv.clicked.connect(lambda _=False, k=pid: self.save_nearby(k))
            rl.addWidget(sv, 0)
            self.nearLay.insertWidget(self.nearLay.count() - 1, rw)
        if near:
            msg = ""
        elif not db.get("loaded"):
            msg = L("POI database not loaded — tap ↻ POI DB")
        elif not has_fix:
            msg = L("Nearby POIs appear after PING LOC")
        else:
            msg = L("No nearby POIs on this body")
        self.nearEmpty.setText(msg)
        self.nearEmpty.setVisible(bool(msg))
        cnt = db.get("count")
        self.nearTitle.setText(L("NEARBY") + (f"  ·  {cnt} POIs" if db.get("loaded") and cnt else ""))

    # ---- POI list
    def _rebuild_pois(self, pois, active):
        key = json.dumps([[q.get("id"), q.get("name"), q.get("body"), q.get("distance_text"), q.get("id") == active,
                           bool(q.get("deep_space"))] for q in pois], default=str)
        if key == self._poi_key:
            return
        self._poi_key = key
        while self.poiLay.count() > 1:
            it = self.poiLay.takeAt(0)
            w = it.widget()
            if w is not None:
                w.deleteLater()
        for q in pois:
            pid = str(q.get("id"))
            on = pid == active
            rw = QWidget()
            rl = QHBoxLayout(rw)
            rl.setContentsMargins(0, 0, 0, 0)
            rl.setSpacing(4)
            label = str(q.get("name") or "POI")
            if q.get("deep_space"):
                label += f"   [{L('SPACE')}]"
            elif q.get("scar"):
                label += f"   {q['scar']}"
            if q.get("distance_text"):
                label += f"   {q['distance_text']}"
            b = Btn(("◆ " if not on else "▶ ◆ ") + label, "warn" if on else "", cut=5.0)
            b.setMinimumHeight(38)
            b.setStyleSheet(b.styleSheet() + "text-align:left;padding-left:10px;")
            b.clicked.connect(lambda _=False, k=pid: self.target_poi(k))
            rl.addWidget(b, 1)
            gm = Btn(L("GUIDING") if on else L("GUIDE ME"), "on" if on else "cyan", cut=5.0)
            gm.setFixedSize(104, 38)
            gm.setToolTip(L("GUIDE ME"))
            gm.clicked.connect(lambda _=False, k=pid: self.target_poi(k))
            rl.addWidget(gm, 0)
            x = Btn("×", "off", cut=5.0)
            x.setFixedSize(40, 38)
            x.clicked.connect(lambda _=False, k=pid: self.delete_poi(k))
            rl.addWidget(x, 0)
            self.poiLay.insertWidget(self.poiLay.count() - 1, rw)
        self.empty.setVisible(not pois)

    # ---- render
    def set_vg(self, vg, hdg_fallback=None):
        self.vg = vg if isinstance(vg, dict) else None
        self.map.set_vg(self.vg, hdg_fallback)
        self._sync_toolbar()
        v = vg_values(self.vg)
        link = (self.vg or {}).get("link") or {}
        dest = v.get("route.to.name")
        _rto = (((self.vg or {}).get("route") or {}).get("to") or {}) if dest else {}
        tscar = _rto.get("scar") if dest else None
        tdeep = bool(dest and (_rto.get("deep_space") or v.get("route.to.deep_space")))
        _dtxt = ((str(dest).upper() if dest else L("NO DESTINATION")) +
                          (f"  ·  {L('SPACE')}" if tdeep else "") +
                          (f"  ·  {v.get('route.body_name')}" if dest and v.get("route.body_name") and not tdeep else "") +
                          (f"  ·  SCAR {tscar}" if tscar and not tdeep else ""))
        self.dest.setText(QFontMetrics(self.dest.font()).elidedText(_dtxt, Qt.ElideRight, max(20, self.dest.width() - 4)))
        self.dest.setToolTip(_dtxt)
        cue, col = vg_steer_cue(self.vg)
        _kind = nav_cue_parts(self.vg)[0]
        _c3 = nav_3d_cue(self.vg)
        if _c3:
            cue, col = _c3
        elif cue and _kind:
            cue = nav_cue_text(self.vg)
            col = nav_cue_color(self.vg)
            if _kind == "left":
                cue = "◀  " + cue
            elif _kind == "right":
                cue = cue + "  ▶"
            elif _kind == "behind":
                cue = "◀▶  " + cue
        if not cue:
            if v.get("guide.note"):
                cue, col = L(str(v.get("guide.note"))), "#ffb62e"
            elif dest:
                cue, col = L("TARGET SET"), "#ffb62e"
            elif not (self.vg or {}).get("spot"):
                cue, col = L("READY · HIT PING LOC"), "#7fb4d4"
            else:
                cue, col = L("NO TARGET") + " — " + L("TAP A SAVED POI"), "#5d84a6"
        self.cue.setText(cue)
        st = (f"QLabel{{background:#050d18;border:2px solid {col};color:{col};font-size:26px;"
              f"font-weight:900;letter-spacing:.06em;font-family:Bahnschrift}}")
        if st != self._cue_style:
            self.cue.setStyleSheet(st)
            self._cue_style = st
        g = (self.vg or {}).get("guide") or {}
        parts = []
        if isinstance(g, dict) and g.get("bearing_deg") is not None:
            parts.append(f"<span style='color:#7fb4d4'>{L('BRG')}</span> <b>{int(round(g['bearing_deg'])) % 360:03d}°</b>")
        dist = v.get("guide.distance_text") or v.get("route.distance_text") or "—"
        eta = v.get("guide.eta_text") or "—"
        parts += [f"<span style='color:#7fb4d4'>{L('DIST')}</span> <b>{dist}</b>",
                  f"<span style='color:#7fb4d4'>{L('ETA')}</span> <b>{eta}</b>"]
        self.stats.setText("   ".join(parts))
        pois = (self.vg or {}).get("pois")
        self._rebuild_pois(pois if isinstance(pois, list) else [], (self.vg or {}).get("active_poi_id"))
        near = (self.vg or {}).get("nearby")
        db = (self.vg or {}).get("poi_db")
        self._rebuild_nearby(near if isinstance(near, list) else [], db if isinstance(db, dict) else {},
                             bool((self.vg or {}).get("spot")))
        self.clearBtn.setEnabled(bool((self.vg or {}).get("active_poi_id")))
        txt = str(link.get("hint") or L("READY · HIT PING LOC"))
        if txt != self.link.text():
            self.link.setText(txt)


if __name__ == "__main__":
    sys.exit(main())
