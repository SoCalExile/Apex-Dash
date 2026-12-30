"""CONFIG regrouping for the native Edge dash.

Turns the old CONFIG sections (BETTY, PAIRING & DEMO, ADD-ONS, SHIP TOGGLES, CONTROLS / KEYBINDS,
5.0 FEATURES, OVERLAYS, PANELS, ORG RELAY) into five plain sections:

    SETUP | DISPLAY | BETTY | ADD-ONS | ADVANCED

Existing widgets are moved, not rebuilt, so every handler and saved setting keeps working.
Old section keys still work with show_section() (they open the new section that holds them).
"""
from __future__ import annotations

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (QVBoxLayout as _Q, QWidget, QVBoxLayout, QHBoxLayout, QLabel, QScrollArea, QFrame,
                               QTabWidget, QStackedWidget, QSizePolicy)

NEW_SECTIONS = [("setup", "SETUP"), ("display", "DISPLAY"), ("betty", "BETTY"),
                ("addons", "ADD-ONS"), ("advanced", "ADVANCED")]

OLD_TO_NEW = {
    "betty": ("betty", None),
    "pair": ("advanced", "pair"),
    "addons": ("addons", "addons"),
    "orgrelay": ("addons", "orgrelay"),
    "ship": ("advanced", "ship"),
    "controls": ("advanced", "controls"),
    "batch": ("advanced", "batch"),
    "overlays": ("display", "overlays"),
    "panels": ("display", "panels"),
}


def _scroll(inner: QWidget) -> QScrollArea:
    sa = QScrollArea()
    sa.setWidgetResizable(True)
    sa.setFrameShape(QFrame.NoFrame)
    sa.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    sa.setStyleSheet("QScrollArea{background:transparent;border:0;} QScrollArea > QWidget > QWidget{background:transparent;}")
    sa.setWidget(inner)
    return sa


def _lab(cfg, text, name="cfghint"):
    x = QLabel(text)
    x.setObjectName(name)
    x.setWordWrap(True)
    return x


def _buttons(page):
    from nativedash import Btn
    return page.findChildren(Btn) if page is not None else []


def _find_btn(page, prefix):
    for b in _buttons(page):
        if b.text().replace("⟳", "").strip().upper().startswith(prefix.upper()):
            return b
    return None


def _chip(text=""):
    c = QLabel(text)
    c.setAlignment(Qt.AlignCenter)
    c.setMinimumWidth(190)
    c.setMinimumHeight(36)
    _set_chip(c, "warn", text)
    return c


def _set_chip(c, kind, text):
    css = {
        "ok": "background:#0f3d25;color:#7ff0a8;border:1px solid #39c27a;",
        "bad": "background:#4a1420;color:#ff9aa8;border:1px solid #d0455a;",
        "warn": "background:#4a3a10;color:#ffd97a;border:1px solid #d0a040;",
    }[kind]
    c.setStyleSheet("QLabel{" + css + "font-weight:900;font-size:16px;padding:4px 10px;}")
    c.setText(text)


def _row(cfg, title, help_text):
    f = QFrame()
    f.setObjectName("setupcard")
    f.setStyleSheet("QFrame#setupcard{border:1px solid #1f4a6b;background:#071625;}")
    h = QHBoxLayout(f)
    h.setContentsMargins(12, 6, 12, 6)
    h.setSpacing(10)
    box = QVBoxLayout()
    box.setSpacing(2)
    t = QLabel(title)
    t.setObjectName("h3f")
    d = _lab(cfg, help_text)
    box.addWidget(t)
    box.addWidget(d)
    h.addLayout(box, 1)
    return f, h, d


class Layout:
    pass


class SubTabs(QWidget):
    """A row of plain tab buttons above a stack of pages (replaces QTabWidget, whose tab bar was hidden)."""

    def __init__(self):
        super().__init__()
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(6)
        self.bar = QHBoxLayout()
        self.bar.setSpacing(8)
        v.addLayout(self.bar)
        self.stack = QStackedWidget()
        v.addWidget(self.stack, 1)
        self.btns = []

    def addTab(self, page, title):
        from nativedash import Btn
        i = self.stack.addWidget(page)
        b = Btn(title, "on" if i == 0 else "")
        b.setObjectName("cfgpreset")
        b.setFixedHeight(40)
        # Btn paints with the styled (larger) font and wraps, so size from the styled font
        b.ensurePolished()
        need = b.fontMetrics().horizontalAdvance(title)
        b.setFixedWidth(int(need * 1.9) + 56)
        b.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        b.clicked.connect(lambda _=False, n=i: self.setCurrentIndex(n))
        self.bar.addWidget(b)
        self.btns.append(b)
        # keep tabs left-aligned: one stretch at the end of the bar
        for n in reversed(range(self.bar.count())):
            if self.bar.itemAt(n).spacerItem() is not None:
                self.bar.takeAt(n)
        self.bar.addStretch(1)
        return i

    def count(self):
        return self.stack.count()

    def setCurrentIndex(self, i):
        self.stack.setCurrentIndex(i)
        for n, b in enumerate(self.btns):
            b.set_base("on" if n == i else "")


def install(cfg):
    """Regroup cfg (a ConfigPanel). Safe to call more than once."""
    if getattr(cfg, "_regrouped", False):
        return
    cfg._regrouped = True
    from nativedash import Btn, L

    nav = cfg.navBtns
    stack = cfg.stack
    saved = getattr(cfg, "sectionPages", {}) or {}
    old_pages = {k: saved.get(k) or stack.widget(i) for k, (_b, i) in nav.items()}

    # ---- header: SETUP GUIDE, version, QUIT DASH, CLOSE
    top = cfg.layout().itemAt(0).layout()
    cfg.hdrGuide = Btn(L("SETUP GUIDE"), "cyan")
    cfg.hdrGuide.clicked.connect(cfg.open_guide)
    # Btn paints with the styled (larger) font and wraps, so size generously from the text
    cfg.hdrGuide.ensurePolished()
    cfg.hdrGuide.setMinimumWidth(int(cfg.hdrGuide.fontMetrics().horizontalAdvance(cfg.hdrGuide.text()) * 1.9) + 56)
    cfg.hdrGuide.setFixedHeight(44)
    cfg.hdrGuide.setMinimumHeight(40)
    cfg.hdrVersion = QLabel("")
    cfg.hdrVersion.setObjectName("cfghint")
    cfg.hdrQuit = Btn(L("QUIT DASH"), "off")
    cfg.hdrQuit.setToolTip("Stops the whole Dash: bridge, windows, OCR and overlays")
    cfg.hdrQuit.clicked.connect(cfg.d.on_quit_click)
    cfg.hdrQuit.ensurePolished()
    cfg.hdrQuit.setMinimumWidth(int(cfg.hdrQuit.fontMetrics().horizontalAdvance(cfg.hdrQuit.text()) * 1.9) + 56)
    cfg.hdrQuit.setFixedHeight(44)
    # top layout: title, stretch, close
    top.insertWidget(2, cfg.hdrGuide)
    top.insertWidget(3, cfg.hdrVersion)
    top.insertWidget(4, cfg.hdrQuit)
    for wdg in (cfg.hdrGuide, cfg.hdrVersion, cfg.hdrQuit):
        wdg.show()
    try:
        ver = (cfg.d.HERE / "VERSION").read_text(encoding="utf-8").strip()
    except Exception:
        ver = ""
    cfg.hdrVersion.setText(f"v{ver}" if ver and not ver.startswith("v") else ver)
    _check_update(cfg)

    # ---- hide old nav buttons, add new ones
    for k, (b, _i) in nav.items():
        b.hide()
    cfg._oldNav = dict(nav)
    cfg.newNav = {}
    cfg.tabs = {}
    navlay = cfg.nav

    def add_new(key, title):
        b = Btn(L(title))
        b.setObjectName("cfgnav")
        b.setMinimumWidth(cfg.d.px(24))
        b.clicked.connect(lambda _=False, k=key: pick(cfg, k))
        navlay.insertWidget(len(cfg.newNav), b)
        cfg.newNav[key] = b

    # ---- SETUP page (new controls that call the existing handlers; originals are hidden)
    setup = QWidget()
    sv = QVBoxLayout(setup)
    sv.setContentsMargins(0, 0, 8, 0)
    sv.setSpacing(6)
    sv.setSizeConstraint(QVBoxLayout.SetMinimumSize)
    cfg.setupSummary = QLabel("")
    cfg.setupSummary.setObjectName("h3f")
    sv.addWidget(cfg.setupSummary)
    cfg.setupChips = {}
    cfg.setupDetails = {}
    batch = old_pages.get("batch")
    pair = old_pages.get("pair")

    def card_base(title, help_text, key):
        f = QFrame()
        f.setObjectName("setupcard")
        f.setStyleSheet("QFrame#setupcard{border:1px solid #1f4a6b;background:#071625;}")
        v = QVBoxLayout(f)
        v.setContentsMargins(12, 6, 12, 6)
        v.setSpacing(4)
        h = QHBoxLayout()
        h.setSpacing(10)
        box = QVBoxLayout()
        box.setSpacing(2)
        t = QLabel(title)
        t.setObjectName("h3f")
        d = _lab(cfg, help_text)
        box.addWidget(t)
        box.addWidget(d)
        h.addLayout(box, 1)
        chip = _chip()
        cfg.setupChips[key] = chip
        cfg.setupDetails[key] = d
        h.addWidget(chip)
        v.addLayout(h)
        f.setMinimumHeight(96)
        sv.addWidget(f)
        return f, v, h

    def mkbtn(text, fn, st=""):
        b = Btn(L(text), st)
        b.setObjectName("cfgpreset")
        b.setMinimumHeight(38)
        b.setMinimumWidth(b.fontMetrics().horizontalAdvance(L(text)) + 36)
        b.clicked.connect(fn)
        return b

    # 1 folder
    f, v, h = card_base(L("1 · STAR CITIZEN FOLDER"), L("Where Star Citizen is installed. Found automatically; use BROWSE only if it says not found."), "folder")
    from PySide6.QtWidgets import QLineEdit
    fr = QHBoxLayout()
    cfg.setupFolder = QLineEdit()
    cfg.setupFolder.setPlaceholderText(L("Or type the folder, e.g. D:\\Games\\Roberts Space Industries\\StarCitizen"))
    cfg.setupFolder.setFixedHeight(40)
    cfg.setupFolder.setStyleSheet("QLineEdit{background:#050d18;color:#e8fbff;border:2px solid #2f6f9b;font-size:15px;padding:3px 8px;}")
    fr.addWidget(cfg.setupFolder, 4)

    def save_folder():
        path = cfg.setupFolder.text().strip()
        if not path:
            return
        cfg.d.extras_call("/api/sc-folder", {"action": "save", "path": path},
                          done=lambda res: (cfg.setupFolder.clear(), refresh_status(cfg), cfg.load_sc_folder()))
    fr.addWidget(mkbtn("SAVE", save_folder, "on"), 1)
    if hasattr(cfg.d, "browse_sc_folder_native") or True:
        fr.addWidget(mkbtn("BROWSE", lambda: (cfg.sc_folder_action({"action": "browse"}), QTimer.singleShot(2500, lambda: refresh_status(cfg))), "cyan"), 1)
    fr.addWidget(mkbtn("RESET TO AUTO", lambda: (cfg.sc_folder_action({"action": "reset"}), QTimer.singleShot(1500, lambda: refresh_status(cfg)))), 1)
    v.addLayout(fr)
    if batch is not None:
        for b in _buttons(batch):
            tx = b.text().strip().upper()
            if tx in ("BROWSE", "RESET TO AUTO") or (tx == "SAVE" and _near_folder(cfg, b)):
                b.hide()
        for attr in ("scFolder", "scFolderNow", "scFolderStat"):
            wdg = getattr(cfg, attr, None)
            if wdg is not None:
                wdg.hide()
        for lb in batch.findChildren(QLabel):
            if lb.text().strip().upper() == "STAR CITIZEN FOLDER":
                lb.hide()

    # 2 telemetry
    f, v, h = card_base(L("2 · GAME TELEMETRY"), L("Lets the Dash read your ship data. Turn it on once."), "telemetry")
    h.addWidget(mkbtn("TURN ON TELEMETRY", lambda: (cfg._bx_tele(True), QTimer.singleShot(1500, lambda: refresh_status(cfg))), "cyan"))
    h.addWidget(mkbtn("TURN OFF", lambda: (cfg._bx_tele(False), QTimer.singleShot(1500, lambda: refresh_status(cfg)))))
    if batch is not None:
        seen_tele = False
        for b in _buttons(batch):
            tx = b.text().strip().upper()
            if tx.startswith("ENABLE SC 5.0 TELEMETRY"):
                b.hide()
                seen_tele = True
            elif tx == "DISABLE" and seen_tele:
                b.hide()
        for lb in batch.findChildren(QLabel):
            if lb.text().strip().upper() == "SC 5.0 TELEMETRY":
                lb.hide()
        if getattr(cfg, "bxTeleStat", None) is not None:
            cfg.bxTeleStat.hide()

    # 3 phone / tablet
    f, v, h = card_base(L("3 · PHONE / TABLET"), L("Scan with a tablet or phone to open Dash"), "pairing")
    chip = cfg.setupChips["pairing"]
    h.removeWidget(chip)
    if getattr(cfg, "qr", None) is not None:
        cfg.qr.setFixedSize(140, 140)
        h.addWidget(cfg.qr)
        col = QVBoxLayout()
        if getattr(cfg, "lanUrl", None) is not None:
            col.addWidget(cfg.lanUrl)
        if getattr(cfg, "lanPortNote", None) is not None:
            col.addWidget(cfg.lanPortNote)
        h.addLayout(col)
    h.addWidget(chip)

    # 4 discord
    f, v, h = card_base(L("4 · DISCORD QRF"), L("Connect Discord once so the QRF button can call your org for help."), "discord")
    b = mkbtn("CONNECT DISCORD", cfg.connect_qrf, "cyan")
    h.addWidget(b)
    cfg.setupDiscordBtn = b

    # keybinds
    f, v, h = card_base(L("STAR CITIZEN KEYBINDS"), L("Copy your key bindings so the Dash buttons press the right keys."), "keybinds")
    h.addWidget(mkbtn("SYNC SC CONTROLS", lambda: (cfg.sync_controls(), QTimer.singleShot(2500, lambda: refresh_status(cfg))), "cyan"))
    rerun_row = QHBoxLayout()
    cfg.rerunWizardBtn = mkbtn("RUN SETUP AGAIN", lambda: __import__("setup_wizard_ui").rerun(cfg.d), "cyan")
    cfg.rerunWizardBtn.setMinimumHeight(44)
    rerun_row.addWidget(cfg.rerunWizardBtn)
    rerun_row.addStretch(1)
    sv.addLayout(rerun_row)
    sv.addStretch(1)
    setup_page = _scroll(setup)

    # ---- DISPLAY: theme + language on top, then tabs for panels / overlays
    disp = QWidget()
    dv = QVBoxLayout(disp)
    dv.setContentsMargins(0, 0, 0, 0)
    dv.setSpacing(6)
    theme_settings = getattr(cfg.d, "cfgDrawerSettings", None)
    if theme_settings is not None:
        pass
    _add_display_theme(cfg, dv)
    lang_row = QHBoxLayout()
    lang_row.addWidget(_lab(cfg, L("LANGUAGE"), "h3f"))
    if batch is not None:
        for lb in batch.findChildren(QLabel):
            if lb.text().strip().upper() == "LANGUAGE" and lb.parentWidget() is not None:
                lb.hide()
    for code, b in (getattr(cfg, "langBtns", {}) or {}).items():
        b.setSizePolicy(QSizePolicy.Minimum, QSizePolicy.Fixed)
        lang_row.addWidget(b)
    if getattr(cfg, "langStat", None) is not None:
        lang_row.addWidget(cfg.langStat)
    lang_row.addStretch(1)
    dv.addLayout(lang_row)
    dtabs = SubTabs()
    dtabs.setObjectName("cfgtabs")
    cfg.tabs["display"] = dtabs
    dv.addWidget(dtabs, 1)

    # ---- ADD-ONS tabs
    atabs = SubTabs()
    cfg.tabs["addons"] = atabs
    # ---- ADVANCED tabs
    vtabs = SubTabs()
    cfg.tabs["advanced"] = vtabs

    pages_new = {"setup": setup_page, "display": disp, "addons": atabs, "advanced": vtabs}
    for key, title in NEW_SECTIONS:
        add_new(key, title)
        cfg.newPages = getattr(cfg, "newPages", {})
        if key == "betty":
            cfg.newPages["betty"] = old_pages["betty"]
            continue
        stack.addWidget(pages_new[key])
        cfg.newPages[key] = pages_new[key]

    def move(key, tabs, title):
        pg = old_pages.get(key)
        if pg is None:
            return
        stack.removeWidget(pg)
        tabs.addTab(pg, L(title))
        cfg._tabOf = getattr(cfg, "_tabOf", {})
        cfg._tabOf[key] = (tabs, tabs.count() - 1)

    move("panels", dtabs, "PANELS")
    move("overlays", dtabs, "POP-OUT OVERLAYS")
    move("addons", atabs, "ADD-ONS")
    move("orgrelay", atabs, "ORG RELAY")
    move("controls", vtabs, "KEYBINDS")
    move("batch", vtabs, "AUTOMATION")
    move("pair", vtabs, "DEMO & OBS")
    # SHIP TOGGLES leaves CONFIG (moved to the MODES drawer by nativedash)

    # hide duplicate SETUP GUIDE buttons inside pages
    for pg in (pair, old_pages.get("addons")):
        if pg is None:
            continue
        for b in _buttons(pg):
            if b.text().strip().upper() == "SETUP GUIDE":
                b.hide()
    if getattr(cfg, "guideBtn", None) is not None:
        cfg.guideBtn.hide()
    if getattr(cfg, "addonsGuideBtn", None) is not None:
        cfg.addonsGuideBtn.hide()
    # hide the QUIT DASH row inside 5.0 FEATURES (header has it)
    if batch is not None:
        for b in _buttons(batch):
            if b.text().strip().upper() == "QUIT DASH":
                b.hide()
                par = b.parentWidget()
        for lb in batch.findChildren(QLabel):
            if lb.text().strip().startswith("Stops the whole Dash"):
                lb.hide()
    # one SYNC SC CONTROLS: the big one in ADVANCED > KEYBINDS goes (SETUP has it)
    sb = getattr(cfg, "syncBtn", None)
    if sb is not None:
        sb.hide()

    # fix overlapping automation buttons: give them room for their text
    if pair is not None:
        for b in _buttons(pair):
            b.setMinimumWidth(max(b.minimumWidth(), b.fontMetrics().horizontalAdvance(b.text()) + 48, 420))
            b.setMaximumWidth(16777215)
            b.setSizePolicy(QSizePolicy.Minimum, QSizePolicy.Fixed)

    # remove leftover headings / hints of moved pairing QR
    if pair is not None:
        for lb in pair.findChildren(QLabel):
            if lb.text().strip().upper() in ("PAIRING & OVERLAY", "SCAN WITH A TABLET OR PHONE TO OPEN DASH"):
                lb.hide()

    _move_drawer_settings(cfg, vtabs)
    cfg._show_new = lambda key: show(cfg, key)
    cfg._current_new = "setup"
    cfg._user_picked = False
    show(cfg, "setup")
    refresh_status(cfg)
    fit_config(cfg)


def _near_folder(cfg, b):
    """SAVE appears elsewhere too (QRF); only take the SAVE that sits in the folder row."""
    if b.text().strip().upper() != "SAVE":
        return True
    fld = getattr(cfg, "scFolder", None)
    if fld is None:
        return False
    return b.parentWidget() is fld.parentWidget() and abs(b.y() - fld.y()) < 30


def _check_update(cfg):
    def work():
        try:
            import updater
            cur, latest, avail = updater.check_for_update()
            lv = latest.get("version") if isinstance(latest, dict) else latest
            txt = f"Update available: v{str(lv).lstrip('v')}" if avail and lv else ""
        except Exception:
            txt = ""
        if txt:
            try:
                QTimer.singleShot(0, cfg, lambda: cfg.hdrVersion.setText(cfg.hdrVersion.text() + "  ·  " + txt))
            except Exception:
                pass
    import threading
    threading.Thread(target=work, daemon=True).start()


def _text_need(b):
    """Width and height a button needs so its label is not clipped (bold text, letter spacing, chamfer padding)."""
    from PySide6.QtGui import QFont, QFontMetrics
    f = QFont(b.font())
    f.setBold(True)
    fm = QFontMetrics(f)
    lines = (b.text() or "").split("\n")
    spacing = 1.0 * max((len(ln) for ln in lines), default=0)   # stylesheet letter-spacing: 1px
    tw = max((fm.horizontalAdvance(ln) for ln in lines), default=0) + spacing
    th = fm.height() * max(1, len(lines))
    return int(tw + 28), int(th + 14)


def fm_height(b):
    from PySide6.QtGui import QFont, QFontMetrics
    f = QFont(b.font())
    f.setBold(True)
    lines = max(1, len((b.text() or "").split("\n")))
    return QFontMetrics(f).height() * lines


def fit_buttons(root):
    """Make every button under root at least as big as its label. Safe to call again after text changes."""
    from PySide6.QtWidgets import QPushButton
    if root is None:
        return
    for b in root.findChildren(QPushButton):
        if not (b.text() or "").strip():
            continue
        need_w, need_h = _text_need(b)
        if b.minimumWidth() < need_w:
            b.setMinimumWidth(need_w)
        if b.maximumWidth() < need_w:
            b.setMaximumWidth(max(need_w, b.maximumWidth()))
        pol = b.sizePolicy()
        if pol.horizontalPolicy() == QSizePolicy.Ignored:
            b.setSizePolicy(QSizePolicy.Minimum, pol.verticalPolicy())
        # Only grow a button that is actually shorter than its label; extra height pushes
        # later rows (ADD-ONS) below the 720 px panel.
        if b.height() < fm_height(b) and b.minimumHeight() < need_h and b.maximumHeight() >= need_h:
            b.setMinimumHeight(need_h)


def fit_nav(cfg):
    """Size the left section buttons from the widest label, using the stylesheet font.

    They start at a fixed floor (px(24), 173 px at 720p). On Windows the bold label of
    ADVANCED is wider than that, so the column grows to fit the widest label.
    """
    nav = getattr(cfg, "newNav", None) or {}
    if not nav:
        return
    widest = 0
    for b in nav.values():
        b.ensurePolished()
        need_w, _need_h = _text_need(b)
        widest = max(widest, need_w)
    floor = 173
    try:
        floor = max(floor, int(cfg.d.px(24)))
    except Exception:
        pass
    width = max(floor, widest)
    for b in nav.values():
        if b.minimumWidth() != width:
            b.setMinimumWidth(width)
        if b.maximumWidth() < width:
            b.setMaximumWidth(width)


def fit_config(cfg):
    fit_buttons(cfg)
    fit_nav(cfg)
    fit_buttons(getattr(cfg.d, "configDrawer", None))
    # The stylesheet font can be applied after the first layout pass; size the nav again then.
    QTimer.singleShot(0, lambda: fit_nav(cfg))


def show(cfg, key, tab=None):
    if key in OLD_TO_NEW:
        key, tab = OLD_TO_NEW[key][0], tab or OLD_TO_NEW[key][1]
    if key not in cfg.newNav:
        key = "setup"
    for k, b in cfg.newNav.items():
        b.set_base("on" if k == key else "")
    cfg.stack.setCurrentWidget(cfg.newPages[key])
    cfg._current_new = key
    if tab and key in cfg.tabs and tab in getattr(cfg, "_tabOf", {}):
        tabs, i = cfg._tabOf[tab]
        tabs.setCurrentIndex(i)
    if key == "setup":
        refresh_status(cfg)
    fit_config(cfg)


def refresh_status(cfg):
    if not getattr(cfg, "_regrouped", False):
        return

    def done(res):
        if not isinstance(res, dict) or not res.get("steps"):
            return
        apply_status(cfg, res)
    cfg.d.extras_call("/api/setup-status", done=done, method="GET")


def apply_status(cfg, res):
    from nativedash import L
    steps = res.get("steps") or {}
    cfg.setupSummary.setText(L("SETUP") + "  ·  " + str(res.get("summary") or ""))
    for k, chip in cfg.setupChips.items():
        s = steps.get(k)
        if not s:
            continue
        kind = "ok" if s.get("ok") else ("warn" if s.get("optional") else "bad")
        _set_chip(chip, kind, L(s.get("chip") or ""))
        det = cfg.setupDetails.get(k)
        # phone / tablet keeps its plain help line; the address is shown next to the QR code
        if det is not None and s.get("detail") and k not in ("folder", "pairing"):
            det.setText(str(s.get("detail")))
    st = getattr(cfg, "syncStatus", None)
    synced = bool(st is not None and "not synced" not in st.text().lower() and st.text().strip())
    _set_chip(cfg.setupChips["keybinds"], "ok" if synced else "warn", L("Synced ✓") if synced else L("Not synced yet"))
    if getattr(cfg, "setupDiscordBtn", None) is not None:
        cfg.setupDiscordBtn.setVisible(not (steps.get("discord") or {}).get("ok"))
    cfg._last_status = res
    # opened on SETUP while something required is red; once the check says all good, go to the last section used
    if not cfg._user_picked and not res.get("any_red") and cfg._current_new == "setup":
        last = getattr(cfg, "_last_section", "setup")
        if last != "setup":
            show(cfg, last)


def pick(cfg, key):
    """User chose a section in the left nav."""
    cfg._user_picked = True
    show(cfg, key)
    cfg._last_section = cfg._current_new


def open_default(cfg):
    """Called when CONFIG opens: SETUP while a required step is red, else the last section used."""
    cfg._user_picked = False
    res = getattr(cfg, "_last_status", None)
    last = getattr(cfg, "_last_section", "setup")
    if res is not None and not res.get("any_red") and last != "setup":
        show(cfg, last)
    else:
        show(cfg, "setup")
    refresh_status(cfg)


def _add_display_theme(cfg, dv):
    """DISPLAY > THEME: same themes as the drawer quick toggle, same saved key."""
    d = cfg.d
    try:
        import dash_theme as THM
        from nativedash import Btn
    except Exception:
        return
    from nativedash import L
    row = QHBoxLayout()
    row.setSpacing(8)
    row.addWidget(_lab(cfg, L("THEME"), "h3f"))
    cfg.dispThemeBtns = {}
    for tid in THM.choice_ids():
        label = THM.AUTO_LABEL if tid == THM.AUTO else THM.theme_label(tid)
        b = Btn(label)
        b.setObjectName("cfgpreset")
        b.setMinimumHeight(44)
        b.setMinimumWidth(b.fontMetrics().horizontalAdvance(label) + 36)
        b.clicked.connect(lambda _=False, t=tid: (d.set_edge_theme(t), refresh_display_theme(cfg)))
        row.addWidget(b)
        cfg.dispThemeBtns[tid] = b
    row.addStretch(1)
    dv.addLayout(row)
    refresh_display_theme(cfg)


def refresh_display_theme(cfg):
    choice = getattr(cfg.d, "_theme_choice", None)
    for tid, b in (getattr(cfg, "dispThemeBtns", None) or {}).items():
        b.set_base("cyan" if tid == choice else "")


def _hide_layout(lay):
    for i in range(lay.count()):
        it = lay.itemAt(i)
        if it.widget() is not None:
            it.widget().hide()
        elif it.layout() is not None:
            _hide_layout(it.layout())


def _move_drawer_settings(cfg, vtabs):
    """Speed wall, countermeasures and alarms leave the side drawer and become ADVANCED > ALARMS & SPEED.
    The drawer keeps the theme as a quick toggle; the duplicate overlay opacity in the drawer is hidden."""
    from nativedash import L
    box = getattr(cfg.d, "cfgDrawerSettings", None)
    if box is None:
        return
    lay = box.layout()
    section = None
    for i in range(lay.count()):
        it = lay.itemAt(i)
        w = it.widget()
        if w is not None and isinstance(w, QLabel) and w.objectName() == "h3":
            section = w.text().strip().upper()
            if section in ("EDGE THEME", "OVERLAY OPACITY"):
                w.hide()
            continue
        if section == "EDGE THEME":
            if w is not None:
                w.hide()
            elif it.layout() is not None:
                _hide_layout(it.layout())
        if section == "OVERLAY OPACITY" and it.layout() is not None:
            _hide_layout(it.layout())
    page = QWidget()
    v = QVBoxLayout(page)
    v.setContentsMargins(0, 0, 8, 0)
    box.setParent(None)
    box.setMaximumWidth(900)
    box.show()
    v.addWidget(box)
    v.addStretch(1)
    vtabs.addTab(_scroll(page), L("ALARMS & SPEED"))
    cfg._tabOf = getattr(cfg, "_tabOf", {})
    cfg._tabOf["alarms"] = (vtabs, vtabs.count() - 1)
