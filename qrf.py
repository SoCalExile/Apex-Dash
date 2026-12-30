"""Discord QRF / MAYDAY panic alert for Apex Dash.

Sends one Discord webhook message (rich embed with pilot, ship/on-foot status, hull/shields or health,
location, SCAR grid, lat/lon and nearest POI) to the org's #qrf channel.

Config: qrf.json next to this file (personal; holds the private webhook URL, never shipped or logged).
Only status with a masked webhook ("...last4") is ever exposed. Stdlib only.
"""
from __future__ import annotations

import asyncio
import json
import secrets
import logging
import os
import re
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

log = logging.getLogger("sc-dash.qrf")
HERE = Path(__file__).resolve().parent
CONFIG_FILE = HERE / "qrf.json"

DEFAULTS = {"webhook_url": "", "role_id": "", "callsign": "", "enabled": True,
            "relay_url": "", "relay_token": "", "discord_user": "",
            "mayday_autoping": True}   # auto /showlocation after a MAYDAY (AUTO-PING LOCATION ON MAYDAY)
LOGIN_TTL_S = 600.0
COOLDOWN_S = 5.0
TIMEOUT_S = 8.0
COLOR_ALERT = 0xE53935
COLOR_TEST = 0x2E7D32

_WEBHOOK_RE = re.compile(
    r"^https://(?:discord\.com|discordapp\.com|ptb\.discord\.com|canary\.discord\.com|"
    r"ptb\.discordapp\.com|canary\.discordapp\.com)/api/(?:v\d+/)?webhooks/(\d{5,25})/([A-Za-z0-9_-]{20,})/?$")


def _as_bool(v, default: bool = True) -> bool:
    """Tolerant bool for config values (true/false, 1/0, "on"/"off")."""
    if v is None:
        return default
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return bool(v)
    t = str(v).strip().lower()
    if t in ("1", "true", "yes", "on"):
        return True
    if t in ("0", "false", "no", "off", ""):
        return False
    return default


def validate_webhook(url) -> tuple[bool, str]:
    """(ok, cleaned_url_or_error). "" is valid and clears/disables the webhook."""
    if url is None:
        return True, ""
    u = str(url).strip()
    if not u:
        return True, ""
    if not _WEBHOOK_RE.match(u):
        return False, ("That doesn't look like a Discord webhook URL. In Discord open the #qrf channel > "
                       "Edit Channel > Integrations > Webhooks, then Copy Webhook URL.")
    return True, u.rstrip("/")


# Built-in Apex org relay (a public address, not a secret). Used when no Org Relay URL is saved,
# so a fresh install only needs CONNECT DISCORD.
DEFAULT_RELAY_URL = "https://apex-qrf-relay.apex-dynamics.workers.dev"

_RELAY_RE = re.compile(r"^(https://[A-Za-z0-9.-]+(?::\d{1,5})?(?:/[^\s?#]*)?"
                      r"|http://(?:127\.0\.0\.1|localhost)(?::\d{1,5})?(?:/[^\s?#]*)?)$")


def validate_relay_url(url) -> tuple[bool, str]:
    """(ok, cleaned_url_or_error). https:// anywhere; http:// only for localhost (dev/tests). "" clears it."""
    if url is None:
        return True, ""
    u = str(url).strip()
    if not u:
        return True, ""
    if not _RELAY_RE.match(u):
        return False, "That doesn't look like an Org Relay URL. It should start with https:// (for example https://apex-qrf-relay.yourname.workers.dev)."
    return True, u.rstrip("/")


def mask_token(tok: str) -> str:
    return ("..." + tok[-4:]) if tok else ""


def mask_webhook(url: str) -> str:
    if not url:
        return ""
    return "..." + url.rstrip("/")[-4:]


def _clean_role(v) -> str:
    s = str(v or "").strip()
    m = re.fullmatch(r"<@&(\d{5,25})>", s)
    if m:
        return m.group(1)
    return s if re.fullmatch(r"\d{5,25}", s) else ""


class QrfManager:
    def __init__(self, path: Path | None = None, clock=time.monotonic, poster=None):
        self.path = Path(path) if path else CONFIG_FILE
        self.clock = clock
        self.poster = poster or _post_json       # (url, payload) -> (status, text)
        self.cfg = dict(DEFAULTS)
        self.last_sent = ""
        self.last_error = ""
        self._last_real = None
        self._login = None            # pending Connect Discord nonce: {"state", "exp"}
        self.relay_poster = None      # tests may inject; None -> _post_relay
        self.sender = None            # tests may inject; None -> _send_json (edits, relay all clear)
        self.open_alert = None        # NB-76: last real MAYDAY still waiting for ALL CLEAR
        self.port = 8765              # NB-77: local bridge port for the 127.0.0.1 pin link
        self.local_pins = []          # NB-77: pins dropped from links on this Dash
        self._pin_hits = []           # NB-77: /pin request times (rate limit)
        self.edit_lock = None         # serializes edits of the open MAYDAY (threat chips vs position update)
        self.load()

    # -- config ------------------------------------------------------------
    def load(self):
        try:
            d = json.loads(self.path.read_text(encoding="utf-8-sig"))
        except Exception:
            d = {}
        if isinstance(d, dict):
            ok, u = validate_webhook(d.get("webhook_url"))
            self.cfg = {"webhook_url": u if ok else "",
                        "role_id": _clean_role(d.get("role_id")),
                        "callsign": str(d.get("callsign") or "").strip()[:40],
                        "enabled": bool(d.get("enabled", True))}
            ok, ru = validate_relay_url(d.get("relay_url"))
            self.cfg["relay_url"] = ru if ok else ""
            self.cfg["relay_token"] = str(d.get("relay_token") or "").strip()[:2048]
            self.cfg["discord_user"] = str(d.get("discord_user") or "").strip()[:64]
            self.cfg["mayday_autoping"] = _as_bool(d.get("mayday_autoping"), True)
        return self.cfg

    def save(self) -> bool:
        try:
            tmp = self.path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(self.cfg, indent=2), encoding="utf-8")
            os.replace(tmp, self.path)
            try:
                os.chmod(self.path, 0o600)
            except Exception:
                pass
            return True
        except Exception as e:
            log.warning("qrf config not saved (%s)", type(e).__name__)
            return False

    def update_config(self, body: dict) -> dict:
        body = body or {}
        if "webhook_url" in body:
            raw = str(body.get("webhook_url") or "").strip()
            # the UI may echo back the masked value; that means "unchanged"
            if raw and raw.startswith("...") and raw == mask_webhook(self.cfg["webhook_url"]):
                pass
            else:
                ok, res = validate_webhook(raw)
                if not ok:
                    self.last_error = res
                    return {"ok": False, "error": res, "qrf": self.public_status()}
                self.cfg["webhook_url"] = res
        if "relay_url" in body:
            ok, res = validate_relay_url(body.get("relay_url"))
            if not ok:
                self.last_error = res
                return {"ok": False, "error": res, "qrf": self.public_status()}
            before = self.relay_url
            if (res or DEFAULT_RELAY_URL) != before:
                self.cfg["relay_token"] = ""      # a new relay means signing in again
                self.cfg["discord_user"] = ""
                self._login = None
            self.cfg["relay_url"] = res
        if body.get("disconnect_relay"):
            self.disconnect_relay(save=False)
        if "role_id" in body:
            raw = str(body.get("role_id") or "").strip()
            rid = _clean_role(raw)
            if raw and not rid:
                err = "The @QRF Role ID should be numbers only (right-click the role > Copy Role ID)."
                self.last_error = err
                return {"ok": False, "error": err, "qrf": self.public_status()}
            self.cfg["role_id"] = rid
        if "callsign" in body:
            self.cfg["callsign"] = str(body.get("callsign") or "").strip()[:40]
        if "enabled" in body:
            self.cfg["enabled"] = bool(body.get("enabled"))
        if "mayday_autoping" in body:
            self.cfg["mayday_autoping"] = _as_bool(body.get("mayday_autoping"), True)
        self.last_error = ""
        self.save()
        return {"ok": True, "qrf": self.public_status()}

    @property
    def relay_url(self) -> str:
        """Saved Org Relay URL, or the built-in Apex relay when none is saved."""
        return (self.cfg.get("relay_url") or "").rstrip("/") or DEFAULT_RELAY_URL

    @property
    def mode(self) -> str:
        if self.relay_url and self.cfg.get("relay_token"):
            return "relay"
        return "webhook" if self.cfg.get("webhook_url") else "none"

    @property
    def configured(self) -> bool:
        return self.mode != "none"

    # -- Discord OAuth via the org relay -------------------------------------
    def start_login(self, port=8765) -> dict:
        if not self.relay_url:
            return {"ok": False, "error": "Save your Org Relay URL first."}
        try:
            port = int(port)
        except Exception:
            port = 0
        if not 1024 <= port <= 65535:
            return {"ok": False, "error": "Bad local port for the Discord login."}
        state = secrets.token_hex(16)
        self._login = {"state": state, "exp": time.time() + LOGIN_TTL_S}
        return {"ok": True, "url": f"{self.relay_url}/login?port={port}&state={state}", "state": state}

    def complete_login(self, token, user, state) -> dict:
        pend, self._login = self._login, None
        bad = {"ok": False, "error": "Discord login expired or did not match. Tap CONNECT DISCORD again."}
        if not pend or time.time() > pend["exp"]:
            return bad
        if not state:
            self._login = pend
            return bad
        if not secrets.compare_digest(str(pend["state"]), str(state)):
            self._login = pend            # a stray callback must not cancel the real login
            return bad
        token = str(token or "").strip()
        if not token or "." not in token or len(token) > 2048:
            return {"ok": False, "error": "Discord login did not return a valid token. Tap CONNECT DISCORD again."}
        self.cfg["relay_token"] = token
        self.cfg["discord_user"] = str(user or "").strip()[:64]
        self.save()
        return {"ok": True, "discord_user": self.cfg["discord_user"], "qrf": self.public_status()}

    def disconnect_relay(self, save: bool = True) -> dict:
        self.cfg["relay_token"] = ""
        self.cfg["discord_user"] = ""
        self._login = None
        if save:
            self.save()
        return {"ok": True, "qrf": self.public_status()}

    def public_status(self) -> dict:
        ru, tok = self.relay_url, self.cfg.get("relay_token", "")
        return {"alert": self.alert_state(), "configured": self.configured, "enabled": bool(self.cfg.get("enabled", True)),
                "mode": self.mode, "relay_url": ru, "relay_is_default": not self.cfg.get("relay_url"),
                "relay_default_url": DEFAULT_RELAY_URL, "discord_user": self.cfg.get("discord_user", ""),
                "relay_connected": bool(ru and tok), "token_masked": mask_token(tok),
                "role_id": self.cfg.get("role_id", ""), "callsign": self.cfg.get("callsign", ""),
                "webhook_masked": mask_webhook(self.cfg.get("webhook_url", "")),
                "mayday_autoping": bool(self.cfg.get("mayday_autoping", True)),
                "last_sent": self.last_sent, "last_error": self.last_error}

    # -- NB-76: open alert (ALL CLEAR + threat chips) -------------------------
    # -- NB-77: pins dropped from links ---------------------------------------
    def pin_rate_ok(self, now: float | None = None) -> bool:
        now = time.monotonic() if now is None else now
        self._pin_hits = [t for t in self._pin_hits if now - t < PIN_RATE_WINDOW_S]
        if len(self._pin_hits) >= PIN_RATE_MAX:
            return False
        self._pin_hits.append(now)
        return True

    def add_local_pin(self, pin: dict, source: str = "link", pid: str = "") -> dict:
        """Store a QRF pin dropped from a link (or received from the relay queue). Same shape as org QRF pins."""
        now = time.time()
        cs = str(pin.get("cs") or "Pilot")[:40]
        pid = pid or ("link:%d:%s" % (int(now * 1000), secrets.token_hex(3)))
        self.local_pins = [q for q in self.local_pins if q.get("id") != pid]
        q = {"id": pid, "callsign": cs, "label": f"QRF: {cs}", "lat": float(pin["lat"]), "lon": float(pin["lon"]),
             "body": str(pin.get("body") or "")[:60], "ship": str(pin.get("ship") or "")[:40],
             "poi": str(pin.get("poi") or "")[:60], "created": now, "expires": now + LINK_PIN_TTL_S,
             "age_s": 0.0, "pos_source": source}
        self.local_pins.append(q)
        self.local_pins = self.local_pins[-20:]
        return q

    def active_local_pins(self, now: float | None = None) -> list:
        now = time.time() if now is None else now
        self.local_pins = [q for q in self.local_pins if now < float(q.get("expires") or 0)]
        return [dict(q, age_s=round(max(0.0, now - float(q["created"])), 1)) for q in self.local_pins]

    def fetch_relay_pins(self) -> list:
        """Poll the relay for pins queued for this member (GET /org/pin-inbox). Never raises."""
        ru, tok = self.relay_url, self.cfg.get("relay_token", "")
        if not ru or not tok:
            return []
        req = urllib.request.Request(ru.rstrip("/") + "/org/pin-inbox", method="GET",
                                     headers={"Authorization": "Bearer " + tok, "User-Agent": "ApexDash-QRF/1.0"})
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT_S) as r:
                d = json.loads(r.read(262144).decode("utf-8", "replace") or "{}")
        except Exception:
            return []
        pins = d.get("pins") if isinstance(d, dict) else None
        return [p for p in (pins or []) if isinstance(p, dict)]

    def alert_state(self) -> dict:
        a = self.open_alert
        if a and self.clock() - a["at"] > ALERT_OPEN_S:
            self.open_alert = a = None
        return {"open": bool(a), "minimized": bool(a and a.get("minimized")),
                "can_edit": bool(a and a.get("message_id")),
                "threat": (a or {}).get("override", ""), "chips": list(THREAT_CHIPS)}

    def set_minimized(self, on) -> dict:
        """NB-76c: collapse / reopen the post-MAYDAY strip (shared by Edge + Kindle through the bridge status)."""
        a = self.open_alert
        if a and self.clock() - a["at"] > ALERT_OPEN_S:
            self.open_alert = a = None
        if not a:
            return {"ok": False, "error": "No open MAYDAY.", "qrf": self.public_status()}
        a["minimized"] = bool(on)
        return {"ok": True, "qrf": self.public_status()}

    async def _deliver(self, payload: dict, kind: str) -> tuple[int, str]:
        """Send a follow-up (all clear) on whichever path MAYDAY used."""
        if self.mode == "relay":
            fn = self.sender or _send_json
            body = {"kind": kind, "content": payload["content"], "embed": (payload.get("embeds") or [None])[0]}
            if kind == "threat_update":
                body["message_id"] = (self.open_alert or {}).get("message_id", "")
            return await asyncio.to_thread(fn, self.relay_url + "/alert", body, "POST",
                                           self.cfg["relay_token"])
        return await asyncio.to_thread(self.poster, self.cfg["webhook_url"], payload)

    async def send_all_clear(self) -> dict:
        a = self.open_alert
        if not a or self.clock() - a["at"] > ALERT_OPEN_S:
            self.open_alert = None
            return {"ok": False, "error": "No open MAYDAY to clear.", "qrf": self.public_status()}
        if not self.configured:
            return {"ok": False, "error": "QRF is not set up.", "qrf": self.public_status()}
        payload = build_all_clear(a.get("callsign", ""), a.get("location", ""))
        try:
            status, _ = await self._deliver(payload, "all_clear")
        except Exception as e:
            status = 0
        status = int(status or 0)
        if 200 <= status < 300:
            self.open_alert = None
            self.last_error = ""
            return {"ok": True, "message": "All clear posted to Discord", "qrf": self.public_status()}
        err = "Could not post All clear - try again" if status == 0 else f"All clear failed (HTTP {status})"
        self.last_error = err
        return {"ok": False, "error": err, "qrf": self.public_status()}

    def _edit_lock(self) -> asyncio.Lock:
        if self.edit_lock is None:
            self.edit_lock = asyncio.Lock()
        return self.edit_lock

    async def _edit_open_alert(self, a: dict) -> int:
        """Re-send the open MAYDAY embed (rebuilt from the stored alert) as an edit. Never pings.
        Webhook mode: PATCH the webhook message with allowed_mentions cleared.
        Relay mode: kind threat_update (the relay edits the message and never adds the role ping).
        Returns the HTTP status (0 on failure / setup changed)."""
        mid = a.get("message_id")
        payload = self.build_embed(a["model"], a["vg"], note=a.get("note", ""), combat=a["combat"],
                                   shard=a.get("shard"), threat_override=a.get("override", ""),
                                   alert_id=a.get("alert_id", ""),
                                   status_hint=a.get("status_hint", ""))
        pin = payload.pop("pin", None)
        proto = payload.pop("_protocol", {}) or {}
        try:
            if a.get("mode") == "relay" and self.mode == "relay":
                fn = self.sender or _send_json
                status, _ = await asyncio.to_thread(fn, self.relay_url + "/alert",
                                                    {"kind": "threat_update", "message_id": mid,
                                                     "content": proto.get("sentence", ""),
                                                     "embed": payload["embeds"][0],
                                                     "alert_id": a.get("alert_id", ""), "pin": pin},
                                                    "POST", self.cfg["relay_token"])
            elif a.get("mode") == "webhook" and self.mode == "webhook":
                # keep the mention text but never ping again on an edit
                payload["allowed_mentions"] = {"parse": [], "roles": [], "users": []}
                fn = self.sender or _send_json
                status, _ = await asyncio.to_thread(fn, _webhook_msg_url(self.cfg["webhook_url"], mid),
                                                    payload, "PATCH", "")
            else:
                return -1
        except Exception:
            status = 0
        return int(status or 0)

    async def update_threat(self, chip: str) -> dict:
        """Edit the open MAYDAY so THREAT shows the tapped chip."""
        chip = str(chip or "").strip().lower()
        a = self.open_alert
        if not a or self.clock() - a["at"] > ALERT_OPEN_S:
            return {"ok": False, "error": "No open MAYDAY to update.", "qrf": self.public_status()}
        if chip == "auto":
            chip = ""
        elif chip not in THREAT_CHIPS:
            return {"ok": False, "error": "Unknown threat option.", "qrf": self.public_status()}
        mid = a.get("message_id")
        if not mid:
            return {"ok": False, "error": "This alert can't be edited.", "qrf": self.public_status()}
        async with self._edit_lock():
            if self.open_alert is not a:
                return {"ok": False, "error": "No open MAYDAY to update.", "qrf": self.public_status()}
            status = await self._edit_open_alert({**a, "override": chip})
        if status == -1:
            return {"ok": False, "error": "QRF setup changed since the MAYDAY.", "qrf": self.public_status()}
        if 200 <= status < 300:
            a["override"] = chip
            return {"ok": True, "message": "Threat updated: " + THREAT_CHIPS.get(chip, "AUTO"), "qrf": self.public_status()}
        return {"ok": False, "error": "Could not update the alert.", "qrf": self.public_status()}

    def autoping_target(self) -> dict | None:
        """The open MAYDAY an auto-ping position may be added to (None when it can't be edited)."""
        a = self.open_alert
        if not a or self.clock() - a["at"] > ALERT_OPEN_S or not a.get("message_id"):
            return None
        return a

    async def update_position(self, target: dict, model_snapshot, vg_snapshot) -> dict:
        """Auto-ping on MAYDAY: edit the SAME MAYDAY so it carries the new Position + PIN ON MY DASH link.
        Uses the threat-chip edit path (never pings). Only edits if `target` is still the open MAYDAY
        (not cleared by ALL CLEAR, not replaced by a newer MAYDAY). Keeps the tapped threat chip."""
        a = self.open_alert
        if not a or a is not target or self.clock() - a["at"] > ALERT_OPEN_S:
            return {"ok": False, "error": "No open MAYDAY to update.", "qrf": self.public_status()}
        if not a.get("message_id"):
            return {"ok": False, "error": "This alert can't be edited.", "qrf": self.public_status()}
        async with self._edit_lock():
            if self.open_alert is not a:
                return {"ok": False, "error": "No open MAYDAY to update.", "qrf": self.public_status()}
            status = await self._edit_open_alert({**a, "model": model_snapshot, "vg": vg_snapshot})
        if status == -1:
            return {"ok": False, "error": "QRF setup changed since the MAYDAY.", "qrf": self.public_status()}
        if 200 <= status < 300:
            a["model"], a["vg"] = model_snapshot, vg_snapshot
            a["position_updated"] = True
            try:
                proto = build_protocol(model_snapshot, vg_snapshot, a.get("combat"), callsign=self.cfg.get("callsign", ""),
                                       shard=a.get("shard"), override=a.get("override", ""),
                                       status_hint=a.get("status_hint", ""))
                a["location"] = proto.get("location", a.get("location", UNKNOWN_LOCATION))
            except Exception:
                pass
            return {"ok": True, "message": "Position added to the MAYDAY", "qrf": self.public_status()}
        return {"ok": False, "error": "Could not update the alert.", "qrf": self.public_status()}

    def compact(self) -> dict:
        return {"alert": self.alert_state(), "configured": self.configured, "enabled": bool(self.cfg.get("enabled", True)),
                "mode": self.mode, "relay_connected": self.mode == "relay",
                "discord_user": self.cfg.get("discord_user", ""), "last_sent": self.last_sent,
                "mayday_autoping": bool(self.cfg.get("mayday_autoping", True))}

    # -- payload -------------------------------------------------------------
    def pin_link_for(self, pin, alert_id: str = "") -> str:
        # relay pin pages only exist for alerts posted through the relay (Discord connected)
        ru = self.relay_url if self.mode == "relay" else ""
        return pin_link(pin, relay_url=ru, alert_id=alert_id, port=self.port)

    def build_embed(self, model_snapshot, vg_snapshot=None, *, test: bool = False, note: str = "",
                    combat=None, shard=None, threat_override: str = "", alert_id: str = "",
                    status_hint: str = "") -> dict:
        pin = pin_info(model_snapshot, vg_snapshot, self.cfg.get("callsign", ""))
        return build_embed(model_snapshot, vg_snapshot, test=test, note=note,
                           role_id=self.cfg.get("role_id", ""), callsign=self.cfg.get("callsign", ""),
                           combat=combat, shard=shard, threat_override=threat_override,
                           pin=pin, pin_link_url=self.pin_link_for(pin, alert_id), status_hint=status_hint)

    # -- send ----------------------------------------------------------------
    async def send_alert(self, model_snapshot, vg_snapshot=None, *, test: bool = False, note: str = "",
                         combat=None, shard=None, status_hint: str = "") -> dict:
        if not self.configured:
            return {"ok": False, "error": "QRF is not set up yet. Connect Discord (Org Relay) or paste a webhook URL in CONFIG > ADD-ONS.",
                    "qrf": self.public_status()}
        if not self.cfg.get("enabled", True) and not test:
            return {"ok": False, "error": "QRF is turned off in CONFIG > ADD-ONS.", "qrf": self.public_status()}
        now = self.clock()
        if not test and self._last_real is not None and now - self._last_real < COOLDOWN_S:
            wait = COOLDOWN_S - (now - self._last_real)
            return {"ok": False, "cooldown": True, "error": f"QRF alert already sent - wait {wait:.0f} s before sending again.",
                    "qrf": self.public_status()}
        if not test:
            self._last_real = now
        alert_id = secrets.token_urlsafe(9) if self.mode == "relay" else ""
        status_hint = "foot" if str(status_hint or "").lower() in ("foot", "on_foot", "on foot") else ""
        payload = self.build_embed(model_snapshot, vg_snapshot, test=test, note=note, combat=combat, shard=shard,
                                   alert_id=alert_id, status_hint=status_hint)
        proto = payload.pop("_protocol", {}) or {}
        pin = payload.pop("pin", None)
        relay = self.mode == "relay"
        text = ""
        try:
            if relay:
                fn = self.relay_poster or _post_relay
                body = {"test": bool(test), "embed": payload["embeds"][0], "kind": "mayday",
                        "content": proto.get("sentence", ""), "alert_id": alert_id, "pin": pin}
                status, text = await asyncio.to_thread(fn, self.relay_url + "/alert",
                                                       body, self.cfg["relay_token"])
            else:
                status, text = await asyncio.to_thread(self.poster, self.cfg["webhook_url"], payload)
        except Exception as e:          # never include the URL or token in errors
            status, text = 0, type(e).__name__
        status = int(status or 0)
        if 200 <= status < 300:
            self.last_sent = datetime.now(timezone.utc).isoformat(timespec="seconds")
            self.last_error = ""
            if not test:
                self.open_alert = {"at": now, "mode": self.mode, "message_id": _msg_id(text),
                                   "model": model_snapshot, "vg": vg_snapshot, "combat": combat, "shard": shard,
                                   "note": note, "callsign": proto.get("pilot", ""), "status_hint": status_hint,
                                   "location": proto.get("location", UNKNOWN_LOCATION), "override": "",
                                   "alert_id": alert_id}
            return {"ok": True, "test": bool(test), "message": "Test alert sent to Discord" if test else "QRF alert sent",
                    "qrf": self.public_status()}
        if relay:
            err = {0: "Could not reach the org QRF relay (no internet?)",
                   401: "Discord sign-in is no longer valid - tap CONNECT DISCORD again in CONFIG > ADD-ONS",
                   403: "Access revoked — not an active org member",
                   429: "Discord is rate-limiting - try again in a moment"
                   }.get(status, f"The org QRF relay returned an error (HTTP {status})")
        else:
            err = {0: "Could not reach Discord (no internet?)", 401: "Discord rejected the webhook",
               404: "Discord webhook not found - it may have been deleted", 429: "Discord is rate-limiting - try again in a moment"
               }.get(status, f"Discord returned an error (HTTP {status})")
        self.last_error = err
        if not test:
            self._last_real = None if status == 0 else self._last_real
        return {"ok": False, "error": err, "qrf": self.public_status()}


def _post_relay(url: str, payload: dict, token: str) -> tuple[int, str]:
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST",
                                 headers={"Content-Type": "application/json", "User-Agent": "ApexDash-QRF/1.0",
                                          "Authorization": "Bearer " + token})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_S) as r:
            return r.status, _read_body(r)
    except urllib.error.HTTPError as e:
        return e.code, ""
    except Exception as e:
        return 0, type(e).__name__


def _read_body(r) -> str:
    try:
        return r.read(65536).decode("utf-8", "replace")
    except Exception:
        return ""


def _post_json(url: str, payload: dict) -> tuple[int, str]:
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url + ("&" if "?" in url else "?") + "wait=true", data=data, method="POST",
                                 headers={"Content-Type": "application/json", "User-Agent": "ApexDash-QRF/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_S) as r:
            return r.status, _read_body(r)
    except urllib.error.HTTPError as e:
        return e.code, ""
    except Exception as e:
        return 0, type(e).__name__


# ---------------------------------------------------------------- embed builder
def _g(s: dict, *paths):
    for p in paths:
        if p in s and s[p] not in (None, ""):
            return s[p]
        q = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", p).lower()
        if q in s and s[q] not in (None, ""):
            return s[q]
    return None


def _num(v):
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _pct(s: dict, p: str):
    c, m = _num(_g(s, p + ".current")), _num(_g(s, p + ".max"))
    if c is not None and m:
        return max(0.0, min(100.0, c / m * 100.0))
    v = _num(_g(s, p))
    if v is None:
        return None
    return max(0.0, min(100.0, v if v > 1.5 else v * 100.0))


def _enum(v) -> str:
    if v is None:
        return ""
    if isinstance(v, (int, float)):
        return {1: "ON_FOOT", 2: "EVA", 3: "SEATED"}.get(int(v), "")
    return re.sub(r"^.*_STATE_", "", str(v)).replace("UNSPECIFIED", "")


def _clean_ship(name: str) -> str:
    name = re.sub(r"_\d{6,}$", "", str(name or ""))
    return name.replace("_", " ").strip()


def _snapshot_dict(model_snapshot) -> dict:
    if isinstance(model_snapshot, dict):
        st = model_snapshot.get("state") if isinstance(model_snapshot.get("state"), dict) else model_snapshot
        return st or {}
    s = getattr(model_snapshot, "S", None)
    return s if isinstance(s, dict) else {}


def _location_text(s: dict) -> str:
    parts = []
    for i in range(8):
        n = _g(s, f"actor.state.location.hierarchy.{i}.displayName", f"actor.state.location.hierarchy.{i}.id")
        if not n:
            break
        parts.append(str(n))
    return " › ".join(parts)


COMBAT_WINDOW_S = 600.0
RECENT_COMBAT_MAX = 10
RECENT_COMBAT_CHARS = 1000


def _ago(sec: float) -> str:
    sec = max(0, int(sec))
    if sec < 60:
        return f"{sec}s ago"
    if sec < 3600:
        return f"{sec // 60}m ago"
    return f"{sec // 3600}h ago"


def _who(name, is_npc) -> str:
    n = str(name or "").strip() or "unknown"
    if is_npc:
        try:
            import gamelog
            n = gamelog.display_name(n) or n
        except Exception:
            pass
    return f"**{n}** ({'NPC' if is_npc else 'PvP'})"


INTERDICT_WINDOW_S = 300.0   # show the interdiction flag for 5 minutes


def combat_line(e: dict, now: float) -> str:
    """One concise Discord line for a combat event."""
    kind = e.get("kind")
    npc = bool(e.get("is_npc"))
    wpn = str(e.get("weapon") or "").strip()
    tail = (f" · {wpn}" if wpn else "") + f" ({_ago(now - float(e.get('ts_unix') or now))})"
    if kind == "kill":
        txt = f"🎯 Killed {_who(e.get('other') or e.get('victim'), npc)}"
    elif kind == "death":
        killer = str(e.get("killer") or "").strip()
        if e.get("suicide"):
            txt = "💀 Died (self / accident)"
        elif not killer or killer.lower() in ("unknown", "none", "null"):
            txt = f"💀 {e.get('summary') or 'Incapacitated / Down'}"
        else:
            txt = f"💀 Killed by {_who(killer, e.get('killer_is_npc'))}"
    elif kind == "ship_kill":
        ship = e.get("vehicle") or "ship"
        drv = e.get("victim")
        txt = f"🚀 Destroyed {ship}" + (f" ({drv}{', NPC' if npc else ''})" if drv else "")
    elif kind == "ship_loss":
        killer = str(e.get("killer") or "").strip()
        if not killer or killer.lower() in ("unknown", "none", "null"):
            txt = f"💥 {e.get('summary') or 'Ship lost / soft-death'}"
        else:
            what = "Ship soft-deathed by" if e.get("level") == 1 else "Ship destroyed by"
            txt = f"💥 {what} {_who(killer, e.get('killer_is_npc'))}"
        if not wpn and e.get("vehicle"):
            tail = f" · {e['vehicle']}" + f" ({_ago(now - float(e.get('ts_unix') or now))})"
    elif kind == "breach":
        txt = f"🚨 {e.get('summary') or 'SHIP BREACH / BOARDING'}"
        tail = f" ({_ago(now - float(e.get('ts_unix') or now))})"
    elif kind == "interdicted":
        return f"⚡ {e.get('summary') or 'QUANTUM INTERDICTED'} ({_ago(now - float(e.get('ts_unix') or now))})"
    elif e.get("type") == "telemetry" or kind in ("missile_lock", "shield_hit", "hull_hit", "injury"):
        icon = "🎯" if kind == "missile_lock" else "🟠"
        txt = f"{icon} {e.get('summary') or str(kind or '').replace('_', ' ').upper()}"
        tail = f" ({_ago(now - float(e.get('ts_unix') or now))})"
    else:
        if e.get("type") == "vehicle":
            txt = f"👁 Nearby: {e.get('vehicle') or 'ship'} destroyed" + (
                f" by {_who(e.get('killer'), e.get('killer_is_npc'))}" if e.get("killer") else "")
        else:
            txt = f"👁 Nearby: {e.get('victim') or '?'} killed by {_who(e.get('killer'), e.get('killer_is_npc'))}"
    return txt + tail


def death_location_field(combat, now: float | None = None) -> dict | None:
    """'Death Location' embed field when the local player died / lost the ship within the last 10 minutes."""
    if not isinstance(combat, dict):
        return None
    dl = combat.get("death_location")
    if not isinstance(dl, dict) or not dl.get("ts_unix"):
        return None
    now = time.time() if now is None else now
    age = now - float(dl["ts_unix"])
    if age > COMBAT_WINDOW_S or age < -60:
        return None
    lines = []
    head = "Ship lost" if dl.get("kind") == "ship_loss" else "Died"
    where = dl.get("location") or dl.get("body") or ""
    lines.append(f"**{head}**" + (f" at {where}" if where else "") + (f" · zone {dl['zone']}" if dl.get("zone") else ""))
    if dl.get("scar"):
        lines.append(f"SCAR grid: **{dl['scar']}**")
    if dl.get("lat") is not None and dl.get("lon") is not None:
        lines.append(f"Lat / Lon: {float(dl['lat']):.4f}, {float(dl['lon']):.4f}")
    if dl.get("nearest_poi"):
        lines.append(f"Nearest POI: {dl['nearest_poi']}")
    lines.append(f"({_ago(max(0.0, age))})")
    return {"name": "Death Location", "value": "\n".join(lines)[:1000], "inline": False}


def interdiction_field(combat, now: float | None = None) -> dict | None:
    """'⚠️ Interdiction Status' field when a quantum interdiction / dampening notice is < 5 minutes old."""
    if not isinstance(combat, dict):
        return None
    it = combat.get("interdicted")
    if not isinstance(it, dict) or not it.get("ts_unix"):
        return None
    now = time.time() if now is None else now
    try:
        age = now - float(it["ts_unix"])
    except (TypeError, ValueError):
        return None
    if age > INTERDICT_WINDOW_S or age < -60:
        return None
    text = str(it.get("text") or "").strip()
    val = "**QUANTUM INTERDICTED / DAMPENED**" + (f" · {text}" if text else "") + f" ({_ago(max(0.0, age))})"
    return {"name": "⚠️ Interdiction Status", "value": val[:1000], "inline": False}


def combat_fields(combat, now: float | None = None) -> list[dict]:
    """Discord embed fields from a gamelog snapshot: Last Attacker + Recent Combat (last 10 min)."""
    if not isinstance(combat, dict):
        return []
    now = time.time() if now is None else now
    out = []
    la = combat.get("last_attacker")
    if isinstance(la, dict) and la.get("ts_unix") and str(la.get("killer") or "").strip().lower() not in ("", "unknown", "none", "null") and now - float(la["ts_unix"]) <= COMBAT_WINDOW_S:
        bits = [_who(la.get("killer"), la.get("is_npc"))]
        if la.get("weapon"):
            bits.append(str(la["weapon"]))
        if la.get("damage_type"):
            bits.append(str(la["damage_type"]))
        val = " · ".join(bits) + f" ({_ago(now - float(la['ts_unix']))})"
        if la.get("kind") == "ship_loss":
            val = ("Ship soft-death · " if la.get("level") == 1 else "Ship destroyed · ") + val
        out.append({"name": "Last Attacker", "value": val[:1000], "inline": False})
    recent = []
    for e in combat.get("events") or []:
        if not isinstance(e, dict) or not e.get("ts_unix"):
            continue
        age = now - float(e["ts_unix"])
        if -60 <= age <= COMBAT_WINDOW_S:
            recent.append(e)
    recent.sort(key=lambda e: float(e["ts_unix"]), reverse=True)
    recent = recent[:RECENT_COMBAT_MAX]
    if recent:
        lines, used = [], 0
        for i, e in enumerate(recent):
            ln = combat_line(e, now)[:300]
            more = len(recent) - i - 1
            reserve = (len("+%d more" % more) + 1) if more else 0
            if used + len(ln) + 1 + reserve > RECENT_COMBAT_CHARS:
                lines.append(f"+{len(recent) - i} more")
                break
            lines.append(ln)
            used += len(ln) + 1
        out.append({"name": "Recent Combat", "value": "\n".join(lines)[:1024], "inline": False})
    return out


def build_embed(model_snapshot, vg_snapshot=None, *, test: bool = False, note: str = "",
                role_id: str = "", callsign: str = "", combat=None, shard=None, threat_override: str = "",
                now: float | None = None, pin_link_url: str = "", pin: dict | None = None,
                status_hint: str = "") -> dict:
    s = _snapshot_dict(model_snapshot)
    vg = vg_snapshot if isinstance(vg_snapshot, dict) else {}

    pilot = (callsign or "").strip() or str(_g(s, "actor.state.player_name") or "").strip() or "Unknown Pilot"

    loco = _enum(_g(s, "actor.state.locomotion"))
    ship = _clean_ship(_g(s, "vehicle.state.name") or _g(s, "vehicle.state.class_name") or "")
    vtype = str(_g(s, "vehicle.state.type") or "").replace("VEHICLE_TYPE_", "").replace("_", " ").title()
    in_vehicle = bool(ship) and loco not in ("ON_FOOT", "EVA")
    lines = []
    if in_vehicle:
        mode = str(_g(s, "vehicle.state.master_mode.mode", "vehicle.state.masterMode.mode") or "")
        mode = re.sub(r"^.*MODE_", "", mode).replace("UNSPECIFIED", "").title()
        lines.append(f"In ship: **{ship}**" + (f" ({vtype})" if vtype and vtype != "Spaceship" else "")
                     + (f" · {mode} mode" if mode else ""))
        hull, sh = _pct(s, "vehicle.state.health"), _pct(s, "vehicle.state.shields.level")
        bits = []
        if hull is not None:
            bits.append(f"Hull {round(hull)}%")
        if sh is not None:
            bits.append(f"Shields {round(sh)}%")
        if bits:
            lines.append(" · ".join(bits))
    else:
        lines.append("**On foot (EVA)**" if loco == "EVA" else "**On foot**")
        hp, hr = _pct(s, "actor.vitals.health"), _num(_g(s, "actor.vitals.heart_rate"))
        bits = []
        if hp is not None:
            bits.append(f"Health {round(hp)}%")
        if hr is not None:
            bits.append(f"Heart rate {round(hr)} bpm")
        if bits:
            lines.append(" · ".join(bits))
    arm = _g(s, "actor.state.location.armistice_zone", "actor.state.location.armisticeZone")
    if arm is True:
        lines.append("Armistice zone: yes")
    status = "\n".join(lines)

    loc = []
    lt = _location_text(s)
    spot = vg.get("spot") or {}
    body = spot.get("body_name") or vg.get("body")
    if lt:
        loc.append(lt)
    elif body:
        loc.append(str(body))
    if spot.get("lat_deg") is not None and spot.get("lon_deg") is not None:
        if spot.get("scar"):
            loc.append(f"SCAR grid: **{spot['scar']}**")
        est = " (estimated)" if spot.get("source") == "estimate" else ""
        loc.append(f"Lat / Lon: {float(spot['lat_deg']):.4f}, {float(spot['lon_deg']):.4f}{est}")
    else:
        loc.append("Position: no recent /showlocation fix")
    near = [q for q in (vg.get("nearby") or []) if isinstance(q, dict) and q.get("name")]
    if near:
        q = near[0]
        d = q.get("distance_text")
        loc.append(f"Nearest POI: {q['name']}" + (f" · {d}" if d else ""))
    location = "\n".join(loc)

    # NB-76: org QRF protocol - LOCATION / THREAT / STATUS first, then callsign + shard
    proto = build_protocol(model_snapshot, vg_snapshot, combat, callsign=callsign, shard=shard,
                           override=threat_override, now=now, status_hint=status_hint)
    fields = [{"name": "📍 LOCATION", "value": proto["location"][:1000], "inline": True},
              {"name": "⚔️ THREAT", "value": proto["threat"][:1000], "inline": True},
              {"name": "🧍 STATUS", "value": proto["status"]["field"][:1000], "inline": True},
              {"name": "Callsign", "value": proto["pilot"][:200], "inline": True}]
    if proto["shard"]:
        fields.append({"name": "Shard", "value": proto["shard"][:200], "inline": True})
    fields += [{"name": "Details", "value": status[:1000], "inline": True},
               {"name": "Position", "value": location[:1000], "inline": False}]
    _pf = pin_field(pin, pin_link_url)
    if _pf:
        fields.append(_pf)
    it_field = interdiction_field(combat)
    if it_field:
        fields.append(it_field)
    fields.extend(combat_fields(combat))
    dl_field = death_location_field(combat)
    if dl_field:
        fields.append(dl_field)
    if note:
        fields.append({"name": "Note", "value": str(note)[:500], "inline": False})
    now = datetime.now(timezone.utc)
    embed = {"title": "APEX DASH QRF TEST" if test else "🚨 QRF / MAYDAY - PILOT UNDER ATTACK",
             "description": ("This is a test of the Apex Dash QRF button. No help is needed." if test
                             else "An org member needs QRF support at the location below."),
             "color": COLOR_TEST if test else COLOR_ALERT,
             "fields": fields,
             "timestamp": now.isoformat(timespec="seconds"),
             "footer": {"text": "Apex Dynamics Flight Dash" if test
                        else FOOTER_RESPOND + " · Apex Dynamics Flight Dash"}}
    rid = _clean_role(role_id)
    if test:
        content = "✅ **APEX DASH QRF TEST** · " + proto["sentence"]
    else:
        content = (f"<@&{rid}> — " if rid else "") + proto["sentence"]
    payload = {"content": content[:2000], "embeds": [embed], "pin": pin,
               "allowed_mentions": {"parse": [], "roles": [rid] if rid and not test else []},
               "_protocol": proto}
    return payload


# ---------------------------------------------------------------- NB-76: org QRF protocol
# "@QRF — Under fire at Shubin SM0-22. 1 Cutlass Black. I'm in a Prospector, shields at 50%!"
THREAT_WINDOW_S = 180.0        # combat events from the last 3 minutes count toward THREAT
DOWNED_WINDOW_S = 300.0        # a death / incapacitation this recent still reads as "downed"
NEAR_POI_M = 25000.0           # nearest POI counts as "where you are" within 25 km
ALERT_OPEN_S = 3600.0         # ALL CLEAR stays available for 1 hour after a MAYDAY
COLOR_CLEAR = 0x2E7D32
FOOTER_RESPOND = "Responders: join Scramble/QRF voice"
UNKNOWN_LOCATION = "Unknown location"
UNKNOWN_THREAT = "Unknown hostiles"

THREAT_CHIPS = {
    "ships": "Hostile ships",
    "mantis": "Mantis snare",
    "bunker": "Red bunker",
    "foot": "On-foot hostiles",
    "recovery": "Recovery needed",
}
_MANUFACTURERS = ("Aegis", "Anvil", "Argo", "Banu", "CNOU", "Consolidated Outland", "Crusader", "Drake", "Esperia",
                  "Gatac", "Greycat", "Kruger", "MISC", "Mirai", "Origin", "RSI", "Tumbril", "Vanduul", "Aopoa", "Xian")
_BAD = ("", "none", "null", "unknown", "unknown pilot", "?")


def _txt(v) -> str:
    s = str(v).strip() if v is not None else ""
    return "" if s.lower() in _BAD else s


def _article(word: str) -> str:
    return "an" if word[:1].lower() in "aeiou" else "a"


def short_ship_name(name) -> str:
    """'Drake_Cutlass_Black_4471203985' -> 'Cutlass Black' (manufacturer prefix dropped)."""
    n = _clean_ship(name)
    n = re.sub(r"(\s+\d+)+$", "", n).strip() or n      # variant numbers, e.g. "Arrow 1"
    for m in _MANUFACTURERS:
        if n.lower().startswith(m.lower() + " ") and len(n) > len(m) + 1:
            return n[len(m) + 1:].strip()
    return n


def _plural(name: str, n: int) -> str:
    if n == 1 or name.endswith("s"):
        return name
    return name + "es" if name.endswith(("x", "ch", "sh")) else name + "s"


def _recent(e, now, window) -> bool:
    try:
        age = now - float(e.get("ts_unix"))
    except (TypeError, ValueError):
        return False
    return -60 <= age <= window


def protocol_location(s: dict, vg: dict) -> str:
    """Short 'where are you': nearest POI (<= 25 km), else body / telemetry location, else Unknown location."""
    near = [q for q in (vg.get("nearby") or []) if isinstance(q, dict) and _txt(q.get("name"))]
    if near:
        q = near[0]
        d = _num(q.get("dist_m"))
        if d is None or d <= NEAR_POI_M:
            return _txt(q.get("name"))
    spot = vg.get("spot") or {}
    body = _txt(spot.get("body_name")) or _txt(vg.get("body"))
    if body:
        return body
    lt = _location_text(s)
    if lt:
        return lt.split(" › ")[-1].strip() or UNKNOWN_LOCATION
    return UNKNOWN_LOCATION


def protocol_downed(s: dict, combat, now: float) -> bool:
    if not isinstance(combat, dict):
        return False
    hp = _pct(s, "actor.vitals.health")
    for e in combat.get("events") or []:
        if isinstance(e, dict) and e.get("kind") == "death" and _recent(e, now, DOWNED_WINDOW_S):
            # respawned / revived: health is back up and the death is not brand new
            if hp is not None and hp > 5 and now - float(e["ts_unix"]) > 60:
                return False
            return True
    dl = combat.get("death_location")
    if isinstance(dl, dict) and dl.get("kind") == "death" and _recent(dl, now, DOWNED_WINDOW_S):
        return not (hp is not None and hp > 5 and now - float(dl["ts_unix"]) > 60)
    return False


def protocol_status(s: dict, combat, now: float) -> dict:
    """{'downed', 'in_vehicle', 'ship', 'shields', 'eva', 'clause', 'field'}"""
    loco = _enum(_g(s, "actor.state.locomotion"))
    ship = short_ship_name(_g(s, "vehicle.state.name") or _g(s, "vehicle.state.class_name") or "")
    in_vehicle = bool(ship) and loco not in ("ON_FOOT", "EVA")
    sh = _pct(s, "vehicle.state.shields.level") if in_vehicle else None
    downed = protocol_downed(s, combat, now)
    if downed:
        clause, field = "downed", "Downed"
        if in_vehicle:
            field += f" (in {ship})"
    elif in_vehicle:
        clause = f"in {_article(ship)} {ship}" + (f", shields at {round(sh)}%" if sh is not None else "")
        hull = _pct(s, "vehicle.state.health")
        field = f"In ship: {ship}" + (f" · Shields {round(sh)}%" if sh is not None else "") \
            + (f" · Hull {round(hull)}%" if hull is not None else "")
    else:
        eva = loco == "EVA"
        clause = "on EVA" if eva else "on foot"
        hp = _pct(s, "actor.vitals.health")
        field = ("On EVA" if eva else "On foot") + (f" · Health {round(hp)}%" if hp is not None else "")
    return {"downed": downed, "in_vehicle": in_vehicle, "ship": ship, "shields": sh,
            "clause": clause, "field": field}


def summarize_threat(combat, now: float | None = None, override: str = "") -> str:
    """THREAT text from recent combat events, e.g. '2 Arrows, 1 Cutlass Black'. Never blank."""
    if override in THREAT_CHIPS:
        return THREAT_CHIPS[override]
    now = time.time() if now is None else now
    if not isinstance(combat, dict):
        return UNKNOWN_THREAT
    parts = []
    it = combat.get("interdicted")
    if isinstance(it, dict) and it.get("ts_unix") and _recent(it, now, INTERDICT_WINDOW_S):
        parts.append("Mantis snare (quantum interdiction)")
    counts: dict[str, int] = {}
    hit = False
    attackers = []
    for e in combat.get("events") or []:
        if not isinstance(e, dict) or not _recent(e, now, THREAT_WINDOW_S):
            continue
        k = e.get("kind")
        if k == "ship_kill":
            nm = short_ship_name(e.get("vehicle") or "")
            if nm:
                counts[nm] = counts.get(nm, 0) + 1
        elif k in ("missile_lock", "shield_hit", "hull_hit", "injury", "breach"):
            hit = True
        elif k in ("death", "ship_loss"):
            who = _txt(e.get("killer"))
            if who and not e.get("suicide"):
                attackers.append(who)
    if counts:
        ships = ", ".join(f"{n} {_plural(nm, n)}" for nm, n in counts.items())
        parts.append(ships)
    if not parts:
        la = combat.get("last_attacker")
        if isinstance(la, dict) and _recent(la, now, THREAT_WINDOW_S) and _txt(la.get("killer")):
            attackers.append(_txt(la.get("killer")))
        if attackers:
            parts.append("Attacked by " + attackers[0])
        elif hit:
            parts.append("Under fire from unknown hostiles")
    return "; ".join(parts) if parts else UNKNOWN_THREAT


def protocol_lead(status: dict, combat, now: float, override: str = "") -> str:
    if status.get("downed"):
        return "Downed"
    if override == "recovery":
        return "Need recovery"
    if isinstance(combat, dict):
        for e in combat.get("events") or []:
            if isinstance(e, dict) and e.get("kind") == "ship_loss" and _recent(e, now, DOWNED_WINDOW_S) \
                    and not status.get("in_vehicle"):
                return "Need recovery"
    return "Under fire"


def protocol_sentence(lead: str, location: str, threat: str, clause: str) -> str:
    t = threat.rstrip(".!")
    return f"{lead} at {location}. {t}. I'm {clause}!"


def _shard_text(shard) -> str:
    if isinstance(shard, dict):
        shard = shard.get("current") if isinstance(shard.get("current"), dict) else shard
        if isinstance(shard, dict):
            fn = _txt(shard.get("friendly_name"))
            sid = _txt(shard.get("shard_id")) or _txt(shard.get("short"))
            return f"{fn} ({sid})" if fn and sid and fn != sid else (fn or sid)
    return _txt(shard)


def build_protocol(model_snapshot, vg_snapshot=None, combat=None, *, callsign: str = "", shard=None,
                   override: str = "", now: float | None = None, status_hint: str = "") -> dict:
    s = _snapshot_dict(model_snapshot)
    vg = vg_snapshot if isinstance(vg_snapshot, dict) else {}
    now = time.time() if now is None else now
    override = override if override in THREAT_CHIPS else ""
    pilot = _txt(callsign) or _txt(_g(s, "actor.state.player_name")) or "Unknown Pilot"
    loc = protocol_location(s, vg)
    st = protocol_status(s, combat, now)
    if status_hint == "foot" and not st.get("downed"):
        # FPS screen MAYDAY: the caller is on foot, so STATUS reads ON FOOT even if telemetry still
        # names the ship they just left. A recent death still reads as downed.
        hp = _pct(s, "actor.vitals.health")
        eva = st.get("clause") == "on EVA"
        st = dict(st, in_vehicle=False, clause="on EVA" if eva else "on foot",
                  field=("On EVA" if eva else "On foot") + (f" · Health {round(hp)}%" if hp is not None else ""))
    threat = summarize_threat(combat, now, override)
    lead = protocol_lead(st, combat, now, override)
    return {"pilot": pilot, "location": loc, "threat": threat, "status": st, "lead": lead,
            "sentence": protocol_sentence(lead, loc, threat, st["clause"]),
            "shard": _shard_text(shard), "override": override}


def all_clear_text(callsign: str, location: str) -> str:
    return f"✅ All clear — {callsign or 'Unknown Pilot'} at {location or UNKNOWN_LOCATION}. Stand down."


def _send_json(url: str, payload: dict, method: str = "POST", token: str = "") -> tuple[int, str]:
    """POST / PATCH JSON; returns (status, response text). Never raises."""
    data = json.dumps(payload).encode("utf-8")
    headers = {"Content-Type": "application/json", "User-Agent": "ApexDash-QRF/1.0"}
    if token:
        headers["Authorization"] = "Bearer " + token
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_S) as r:
            return r.status, _read_body(r)
    except urllib.error.HTTPError as e:
        return e.code, ""
    except Exception as e:
        return 0, type(e).__name__


def _msg_id(text) -> str:
    try:
        d = json.loads(text or "{}")
    except Exception:
        return ""
    mid = str((d or {}).get("id") or (d or {}).get("message_id") or "") if isinstance(d, dict) else ""
    return mid if re.fullmatch(r"\d{5,25}", mid) else ""


def _webhook_msg_url(webhook: str, mid: str) -> str:
    base, _, q = webhook.partition("?")
    return base.rstrip("/") + "/messages/" + mid + (("?" + q) if q else "")


def build_all_clear(callsign: str, location: str) -> dict:
    """ALL CLEAR follow-up: no role mention anywhere, and allowed_mentions blocks every ping."""
    text = all_clear_text(callsign, location)
    return {"content": text, "allowed_mentions": {"parse": [], "roles": [], "users": []}}


# ---------------------------------------------------------------- NB-77: clickable pin link in the MAYDAY embed
LINK_PIN_TTL_S = 30 * 60.0       # pins dropped from a link last 30 min
PIN_LINK_LABEL = "\U0001F4CC PIN ON MY DASH"


def _md_safe(v, n=60) -> str:
    s = re.sub(r"[\[\]\(\)<>\x60*_~|\\]", "", str(v or "")).strip()
    return s[:n]


def pin_info(model_snapshot, vg_snapshot=None, callsign: str = "", now: float | None = None) -> dict | None:
    """Position a responder can pin: lat/lon + body (+ xyz in deep space). None when there is no fix."""
    s = _snapshot_dict(model_snapshot)
    vg = vg_snapshot if isinstance(vg_snapshot, dict) else {}
    spot = vg.get("spot") if isinstance(vg.get("spot"), dict) else {}
    lat, lon = _num(spot.get("lat_deg")), _num(spot.get("lon_deg"))
    if lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None
    body = _txt(spot.get("body_name")) or _txt(vg.get("body"))
    near = [q for q in (vg.get("nearby") or []) if isinstance(q, dict) and _txt(q.get("name"))]
    poi = _txt(near[0].get("name")) if near else ""
    ship = short_ship_name(_g(s, "vehicle.state.name") or _g(s, "vehicle.state.class_name") or "")
    loco = _enum(_g(s, "actor.state.locomotion"))
    if loco in ("ON_FOOT", "EVA"):
        ship = ""
    pilot = _txt(callsign) or _txt(_g(s, "actor.state.player_name")) or "Unknown Pilot"
    out = {"body": body[:60], "lat": round(lat, 6), "lon": round(lon, 6), "poi": poi[:60],
           "cs": pilot[:40], "ship": ship[:40], "ts": int(time.time() if now is None else now)}
    xyz = spot.get("xyz")
    if spot.get("deep_space") and isinstance(xyz, (list, tuple)) and len(xyz) == 3:
        try:
            out["x"], out["y"], out["z"] = (round(float(q), 2) for q in xyz)
        except (TypeError, ValueError):
            pass
    return out


def pin_query(pin: dict) -> str:
    from urllib.parse import urlencode
    keys = ("body", "lat", "lon", "poi", "cs", "ship", "ts", "x", "y", "z")
    return urlencode([(k, pin[k]) for k in keys if pin.get(k) not in (None, "")])


def pin_link(pin: dict | None, *, relay_url: str = "", alert_id: str = "", port: int = 8765) -> str:
    """Relay link when an Org Relay URL is configured, else the local Dash link. '' when no position."""
    if not isinstance(pin, dict):
        return ""
    if relay_url and alert_id:
        return relay_url.rstrip("/") + "/pin/" + alert_id
    try:
        port = int(port)
    except (TypeError, ValueError):
        port = 8765
    return f"http://127.0.0.1:{port}/pin?" + pin_query(pin)


def _pin_tr(key: str, default: str) -> str:
    """NB-77: translate a pin-link string with the Dash language (English if i18n is unavailable)."""
    try:
        import i18n
        return str(i18n.tr(key, default) or default)
    except Exception:
        return default


def pin_field(pin: dict | None, link: str) -> dict | None:
    if not pin or not link:
        return None
    where = pin.get("poi") or pin.get("body") or ""
    coords = f"{pin['lat']:.4f}, {pin['lon']:.4f}"
    txt = (f"{where} · " if where else "") + coords
    local = not ("/pin/" in link and not link.startswith("http://127."))
    note = "\n" + _pin_tr("qrf.pin_local_note", "Opens on the PC running Dash.") if local else ""
    return {"name": _pin_tr("qrf.pin_label", PIN_LINK_LABEL), "value": (f"[{_md_safe(txt, 120) or 'Drop pin'}]({link})" + note)[:1000],
            "inline": False}


PIN_RATE_MAX = 10          # /pin requests per minute
PIN_RATE_WINDOW_S = 60.0
_PIN_TEXT_RE = re.compile(r"[^\w \-'.,:/()#+&]", re.UNICODE)


def clean_pin_params(q) -> tuple[dict | None, str]:
    """Validate /pin query params. Returns (pin, error). Unknown params are ignored."""
    def txt(k, n):
        v = q.get(k)
        if v is None:
            return ""
        v = str(v)[:200]
        return _PIN_TEXT_RE.sub("", v).strip()[:n]

    def num(k, lo, hi):
        v = q.get(k)
        if v is None or str(v).strip() == "":
            return None, True
        try:
            f = float(str(v).strip())
        except ValueError:
            return None, False
        if f != f or f in (float("inf"), float("-inf")) or not (lo <= f <= hi):
            return None, False
        return f, True

    lat, ok1 = num("lat", -90.0, 90.0)
    lon, ok2 = num("lon", -180.0, 180.0)
    if not ok1 or not ok2:
        return None, "Bad coordinates."
    if lat is None or lon is None:
        return None, "This link has no position."
    pin = {"lat": round(lat, 6), "lon": round(lon, 6), "body": txt("body", 60), "poi": txt("poi", 60),
           "cs": txt("cs", 40) or "Pilot", "ship": txt("ship", 40)}
    ts, ok = num("ts", 0, 4_102_444_800)
    pin["ts"] = int(ts) if ok and ts is not None else int(time.time())
    for k in ("x", "y", "z"):
        v, ok = num(k, -1e12, 1e12)
        if ok and v is not None:
            pin[k] = v
    return pin, ""
