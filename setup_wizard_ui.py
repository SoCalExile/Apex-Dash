"""First-run setup wizard for the native Edge dash (2560x720). One screen at a time."""
from __future__ import annotations

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (QFrame, QVBoxLayout, QHBoxLayout, QLabel, QWidget, QScrollArea,
                               QSizePolicy)

STEPS = ("welcome", "folder", "telemetry", "phone", "discord", "testers", "betty", "done")


def _L(text):
    try:
        from nativedash import L
        return L(text)
    except Exception:
        return text


class SetupWizard(QFrame):
    def __init__(self, dash):
        super().__init__(dash)
        from nativedash import Btn, QrWidget
        self.d = dash
        self.setObjectName("cfg")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setAutoFillBackground(True)
        self.index = 0
        self.skipped = set()
        self.status = {}
        self.complete = {}
        self.lan_client = False
        self.betty = {}
        self._voices = {}
        self.steps = [s for s in STEPS if s != "testers"]
        self.tester_invite = ""
        self.joined_testers = False
        self.old_folder = ""
        self.import_note = ""

        root = QVBoxLayout(self)
        root.setContentsMargins(28, 16, 28, 16)
        root.setSpacing(10)

        head = QHBoxLayout()
        self.brand = QLabel("APEX DYNAMICS")
        self.brand.setStyleSheet("color:#28e0ff;font-size:22px;font-weight:900;letter-spacing:3px;")
        head.addWidget(self.brand)
        head.addStretch(1)
        self.progress = QLabel("")
        self.progress.setStyleSheet("color:#9fc6e6;font-size:18px;font-weight:800;")
        head.addWidget(self.progress)
        root.addLayout(head)

        self.title = QLabel("")
        self.title.setWordWrap(True)
        self.title.setStyleSheet("color:#e8fbff;font-size:34px;font-weight:900;")
        root.addWidget(self.title)

        self.body = QLabel("")
        self.body.setWordWrap(True)
        self.body.setStyleSheet("color:#c6e8ff;font-size:22px;")
        root.addWidget(self.body)

        self.live = QLabel("")
        self.live.setWordWrap(True)
        self.live.setStyleSheet("color:#9fc6e6;font-size:22px;font-weight:800;")
        root.addWidget(self.live)

        self.actions = QHBoxLayout()
        self.actions.setSpacing(12)
        root.addLayout(self.actions)

        self.qr = QrWidget(280)
        self.qr.hide()
        root.addWidget(self.qr, 0, Qt.AlignLeft)

        self.voiceBox = QWidget()
        self.voiceLay = QHBoxLayout(self.voiceBox)
        self.voiceLay.setContentsMargins(0, 0, 0, 0)
        self.voiceLay.setSpacing(8)
        self.voiceBox.hide()
        root.addWidget(self.voiceBox)

        root.addStretch(1)

        nav = QHBoxLayout()
        nav.setSpacing(14)
        self.backBtn = Btn(_L("BACK"))
        self.skipBtn = Btn(_L("SKIP"))
        self.nextBtn = Btn(_L("NEXT"), "cyan")
        for b in (self.backBtn, self.skipBtn, self.nextBtn):
            b.setMinimumHeight(56)
            b.setMinimumWidth(180)
        self.backBtn.clicked.connect(self.back)
        self.skipBtn.clicked.connect(self.skip)
        self.nextBtn.clicked.connect(self.next)
        nav.addWidget(self.backBtn)
        nav.addStretch(1)
        nav.addWidget(self.skipBtn)
        nav.addWidget(self.nextBtn)
        root.addLayout(nav)

        self.timer = QTimer(self)
        self.timer.setInterval(2000)
        self.timer.timeout.connect(self.poll)
        self.hide()

    def open_wizard(self):
        p = self.d
        self.setGeometry(0, 0, p.width(), p.height())
        self.index = 0
        self.skipped = set()
        self.raise_()
        self.show()
        self.render()
        self.poll()
        self.timer.start()

    def close_wizard(self, mark=True):
        self.timer.stop()
        self.hide()
        if mark:
            self.d.extras_call("/api/setup-wizard", {"done": True}, method="POST")

    def current(self):
        if self.index < 0:
            self.index = 0
        if self.index >= len(self.steps):
            self.index = len(self.steps) - 1
        return self.steps[self.index]

    def poll(self):
        self.d.extras_call("/api/setup-wizard", done=self._got, method="GET")
        if self.current() == "phone":
            self.d.extras_call("/api/lan-info", done=self._lan, method="GET")

    def _got(self, res):
        if not isinstance(res, dict):
            return
        self.status = res.get("status") or {}
        self.complete = res.get("complete") or {}
        self.lan_client = bool(res.get("lan_client"))
        self.betty = res.get("betty") or {}
        incoming = res.get("steps")
        if isinstance(incoming, list) and incoming:
            here = self.current()
            self.steps = [str(s) for s in incoming]
            if here in self.steps:
                self.index = self.steps.index(here)
            else:
                self.index = min(self.index, len(self.steps) - 1)
        self.tester_invite = str(res.get("tester_invite") or "")
        if "old_folder" in res and not self.import_note:
            self.old_folder = str(res.get("old_folder") or "")
        self.render()

    def _lan(self, res):
        if isinstance(res, dict) and res.get("matrix"):
            self.qr.set_matrix(res.get("matrix"))
            if res.get("url"):
                self._lan_url = res.get("url")
                if self.current() == "phone":
                    self.render()

    def back(self):
        if self.index > 0:
            self.index -= 1
            self.render()

    def skip(self):
        key = self.current()
        if key == "welcome":
            self.close_wizard(True)
            return
        if key != "done":
            self.skipped.add(key)
        self.next(skipped=True)

    def next(self, skipped=False):
        if self.current() == "done":
            self.close_wizard(True)
            return
        if self.index < len(self.steps) - 1:
            self.index += 1
        self.render()
        if self.current() == "done":
            self.d.extras_call("/api/setup-wizard", {"done": True}, method="POST")

    def _clear_actions(self):
        while self.actions.count():
            it = self.actions.takeAt(0)
            w = it.widget()
            if w is not None:
                w.hide()
                w.deleteLater()
        self.actions.addStretch(1)
        self.qr.hide()
        self.voiceBox.hide()

    def _btn(self, text, fn, st="cyan"):
        from nativedash import Btn
        b = Btn(_L(text), st)
        b.setMinimumHeight(64)
        b.setMinimumWidth(max(280, b.fontMetrics().horizontalAdvance(b.text()) + 64))
        b.setMaximumWidth(520)
        b.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        b.clicked.connect(fn)
        self.actions.insertWidget(max(0, self.actions.count() - 1), b)
        return b

    def _step_ok(self, key):
        return bool(self.complete.get(key))

    def render(self):
        key = self.current()
        self._clear_actions()
        self.progress.setText(_L("STEP") + f" {self.index + 1} / {len(self.steps)}")
        self.backBtn.setVisible(True)
        self.backBtn.setEnabled(self.index > 0)
        self.skipBtn.setVisible(key != "done")
        self.nextBtn.setText(_L("DONE") if key == "done" else _L("NEXT"))
        steps = (self.status.get("steps") or {})

        if key == "welcome":
            self.title.setText(_L("Let's get you set up — about 2 minutes"))
            self.body.setText(_L("We will check your game folder, Game Telemetry, phone or tablet, Discord and Betty. You can skip anything and change it later."))
            self.live.setText(self.import_note)
            if self.import_note:
                self.live.setStyleSheet("color:#7ff0a8;font-size:22px;font-weight:800;")
            if self.old_folder and not self.import_note:
                self.body.setText(_L("Used the Dash before from a zip folder? Bring your settings over, or just start fresh.")
                                  + "\n" + self.old_folder)
                self._btn("IMPORT MY OLD SETTINGS", self._import_old)
        elif key == "folder":
            self.title.setText(_L("Star Citizen folder"))
            self.body.setText(_L("The Dash looks for Star Citizen by itself."))
            f = steps.get("folder") or {}
            if f.get("ok"):
                self.live.setText(_L("Found your game ✓") + "  " + str(f.get("detail") or ""))
                self.live.setStyleSheet("color:#7ff0a8;font-size:22px;font-weight:800;")
            else:
                self.live.setText(_L("Game not found. Tap BROWSE and pick the Star Citizen folder."))
                self.live.setStyleSheet("color:#ffd97a;font-size:22px;font-weight:800;")
                self._btn("BROWSE", self._browse)
        elif key == "telemetry":
            self.title.setText(_L("Game Telemetry"))
            self.body.setText(_L("Game Telemetry lets the Dash read your ship.") + " " + _L("Restart Star Citizen after turning it on."))
            t = steps.get("telemetry") or {}
            if t.get("ok"):
                self.live.setText("✓  " + str(t.get("chip") or _L("Turned on")) + "  " + str(t.get("detail") or ""))
                self.live.setStyleSheet("color:#7ff0a8;font-size:22px;font-weight:800;")
            else:
                self.live.setText(_L("Telemetry is off. Tap TURN ON TELEMETRY, then restart Star Citizen."))
                self.live.setStyleSheet("color:#ffd97a;font-size:22px;font-weight:800;")
                self._btn("TURN ON TELEMETRY", self._tele_on)
                self._btn("I'll do this later", lambda: self.skip(), "")
        elif key == "phone":
            self.title.setText(_L("Phone or tablet (optional)"))
            self.body.setText(_L("Connect the phone or tablet to the same Wi-Fi, then scan this code."))
            self.qr.show()
            url = getattr(self, "_lan_url", "") or str((steps.get("pairing") or {}).get("detail") or "")
            if self.lan_client:
                self.live.setText(_L("A phone or tablet connected ✓") + "  " + url)
                self.live.setStyleSheet("color:#7ff0a8;font-size:22px;font-weight:800;")
            else:
                self.live.setText(url or _L("The address appears here when this PC is on the network."))
                self.live.setStyleSheet("color:#c6e8ff;font-size:22px;font-weight:800;")
        elif key == "discord":
            self.title.setText(_L("Discord QRF (optional)"))
            self.body.setText(_L("Connect Discord once so the QRF button can call your org."))
            d = steps.get("discord") or {}
            if d.get("ok"):
                detail = str(d.get("detail") or "")
                name = detail.replace("Signed in as ", "").strip()
                self.live.setText(_L("CONNECTED AS") + (" " + name if name else "") + " ✓")
                self.live.setStyleSheet("color:#7ff0a8;font-size:22px;font-weight:800;")
            else:
                self.live.setText(_L("Not connected yet. You can skip this."))
                self.live.setStyleSheet("color:#ffd97a;font-size:22px;font-weight:800;")
                self._btn("CONNECT DISCORD", self._discord)
        elif key == "testers":
            self.title.setText(_L("Join the Apex Dash testers Discord"))
            self.body.setText(_L("This is where to report bugs (the #dash-bugs forum) and get help."))
            if self.joined_testers:
                self.live.setText(_L("Invite opened in your browser ✓"))
                self.live.setStyleSheet("color:#7ff0a8;font-size:22px;font-weight:800;")
            else:
                self.live.setText(_L("Optional. Tap JOIN DISCORD, or skip."))
                self.live.setStyleSheet("color:#c6e8ff;font-size:22px;font-weight:800;")
            self._btn("JOIN DISCORD", self._join_testers)
        elif key == "betty":
            self.title.setText(_L("Betty voice"))
            self.body.setText(_L("Pick the voice Betty uses, then tap PREVIEW to hear it."))
            self._fill_voices()
            self.voiceBox.show()
            muted = bool(self.betty.get("muted"))
            self.live.setText(_L("Betty is off") if muted else _L("Betty is on"))
            self.live.setStyleSheet("color:#c6e8ff;font-size:22px;font-weight:800;")
            self._btn("PREVIEW", self._preview)
            self._btn("BETTY OFF" if not muted else "BETTY ON", self._toggle_betty, "")
        elif key == "done":
            self.title.setText(_L("You're set"))
            lines = []
            labels = [("folder", "Star Citizen folder"), ("telemetry", "Game Telemetry"), ("phone", "Phone or tablet"),
                      ("discord", "Discord QRF")]
            if "testers" in self.steps:
                labels.append(("testers", "Testers Discord"))
            labels.append(("betty", "Betty voice"))
            for k, lab in labels:
                if k in self.skipped:
                    lines.append(_L(lab) + ": " + _L("skipped"))
                elif k == "testers":
                    lines.append(_L(lab) + ": " + (_L("invite opened") if self.joined_testers else _L("not joined")))
                elif self._step_ok(k) or k == "betty":
                    lines.append(_L(lab) + ": " + _L("set"))
                else:
                    lines.append(_L(lab) + ": " + _L("not set yet"))
            self.body.setText("\n".join(lines))
            extra = ""
            if self.tester_invite:
                extra = ""
                self._btn("JOIN TESTERS DISCORD", self._join_testers)
            self.live.setText(_L("You can rerun this anytime from CONFIG > SETUP > RUN SETUP AGAIN") + extra)
            self.live.setStyleSheet("color:#9fc6e6;font-size:20px;font-weight:800;")

    def _fill_voices(self):
        from nativedash import Btn
        import dashmodel as dm
        if self._voices:
            current = str(self.betty.get("voice") or "aegis")
            for name, b in self._voices.items():
                b.set_base("cyan" if name == current else "")
            self._fit_voices()
            return
        for name, text in dm.BETTY_VOICES:
            b = Btn(text)
            b.setMinimumHeight(56)
            b.setSizePolicy(QSizePolicy.Minimum, QSizePolicy.Fixed)
            b.ensurePolished()
            try:
                import config_layout
                need_w, _need_h = config_layout._text_need(b)
            except Exception:
                need_w = b.fontMetrics().horizontalAdvance(b.text()) + 48
            b.setMinimumWidth(max(150, need_w))
            b.clicked.connect(lambda _=False, n=name: self._pick_voice(n))
            self.voiceLay.addWidget(b)
            self._voices[name] = b
        self.voiceLay.addStretch(1)
        current = str(self.betty.get("voice") or "aegis")
        for name, b in self._voices.items():
            b.set_base("cyan" if name == current else "")
        self._fit_voices()

    def _fit_voices(self):
        """Keep each voice button at least as wide as its bold label, after the stylesheet font is applied."""
        try:
            import config_layout
        except Exception:
            config_layout = None
        for b in self._voices.values():
            b.ensurePolished()
            if config_layout is not None:
                need_w, _need_h = config_layout._text_need(b)
            else:
                need_w = b.fontMetrics().horizontalAdvance(b.text()) + 48
            need_w = max(150, int(need_w))
            if b.minimumWidth() < need_w:
                b.setMinimumWidth(need_w)

    def _pick_voice(self, name):
        self.d.send({"type": "apex", "cmd": "betty_voice", "name": name})
        self.betty["voice"] = name
        self._fill_voices()

    def _preview(self):
        self.d.send({"type": "apex", "cmd": "test_voice", "id": "calibrated"})

    def _toggle_betty(self):
        muted = bool(self.betty.get("muted"))
        self.d.send({"type": "apex", "cmd": "mute", "on": not muted})
        self.betty["muted"] = not muted
        self.render()

    def _import_old(self):
        src = self.old_folder
        if not src:
            return

        def done(res):
            if isinstance(res, dict) and res.get("ok"):
                self.import_note = _L("Your old settings were imported.") + " " + str(res.get("message") or "")
                self.old_folder = ""
            else:
                self.import_note = str((res or {}).get("message") or _L("Could not import the old settings."))
            self.render()
        self.d.extras_call("/api/setup-wizard", {"import_settings": src}, done=done, method="POST")

    def _browse(self):
        cfg = getattr(self.d, "config", None)
        if cfg is not None and hasattr(cfg, "sc_folder_action"):
            cfg.sc_folder_action({"action": "browse"})
        QTimer.singleShot(2000, self.poll)

    def _tele_on(self):
        self.d.extras_call("/api/telemetry_cfg", {"enable": True}, done=lambda _r: self.poll())

    def _discord(self):
        self.d.extras_call("/api/qrf/login", {"open_browser": True}, done=lambda _r: self.poll())

    def _join_testers(self):
        url = self.tester_invite
        if not url:
            return
        from PySide6.QtGui import QDesktopServices
        from PySide6.QtCore import QUrl
        QDesktopServices.openUrl(QUrl(url))
        self.joined_testers = True
        self.render()


def maybe_show(dash, force=False):
    wiz = getattr(dash, "setupWizard", None)
    if wiz is None:
        wiz = SetupWizard(dash)
        dash.setupWizard = wiz
    if force:
        wiz.open_wizard()
        return

    def got(res):
        if isinstance(res, dict) and res.get("show"):
            wiz.open_wizard()
    dash.extras_call("/api/setup-wizard", done=got, method="GET")


def rerun(dash):
    maybe_show(dash, force=True)
