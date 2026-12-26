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
            "relay_url": "", "relay_token": "", "discord_user": ""}
LOGIN_TTL_S = 600.0
COOLDOWN_S = 5.0
TIMEOUT_S = 8.0
COLOR_ALERT = 0xE53935
COLOR_TEST = 0x2E7D32

_WEBHOOK_RE = re.compile(
    r"^https://(?:discord\.com|discordapp\.com|ptb\.discord\.com|canary\.discord\.com|"
    r"ptb\.discordapp\.com|canary\.discordapp\.com)/api/(?:v\d+/)?webhooks/(\d{5,25})/([A-Za-z0-9_-]{20,})/?$")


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
            if res != self.cfg.get("relay_url", ""):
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
        self.last_error = ""
        self.save()
        return {"ok": True, "qrf": self.public_status()}

    @property
    def mode(self) -> str:
        if self.cfg.get("relay_url") and self.cfg.get("relay_token"):
            return "relay"
        return "webhook" if self.cfg.get("webhook_url") else "none"

    @property
    def configured(self) -> bool:
        return self.mode != "none"

    # -- Discord OAuth via the org relay -------------------------------------
    def start_login(self, port=8765) -> dict:
        if not self.cfg.get("relay_url"):
            return {"ok": False, "error": "Save your Org Relay URL first."}
        try:
            port = int(port)
        except Exception:
            port = 0
        if not 1024 <= port <= 65535:
            return {"ok": False, "error": "Bad local port for the Discord login."}
        state = secrets.token_hex(16)
        self._login = {"state": state, "exp": time.time() + LOGIN_TTL_S}
        return {"ok": True, "url": f"{self.cfg['relay_url']}/login?port={port}&state={state}", "state": state}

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
        ru, tok = self.cfg.get("relay_url", ""), self.cfg.get("relay_token", "")
        return {"configured": self.configured, "enabled": bool(self.cfg.get("enabled", True)),
                "mode": self.mode, "relay_url": ru, "discord_user": self.cfg.get("discord_user", ""),
                "relay_connected": bool(ru and tok), "token_masked": mask_token(tok),
                "role_id": self.cfg.get("role_id", ""), "callsign": self.cfg.get("callsign", ""),
                "webhook_masked": mask_webhook(self.cfg.get("webhook_url", "")),
                "last_sent": self.last_sent, "last_error": self.last_error}

    def compact(self) -> dict:
        return {"configured": self.configured, "enabled": bool(self.cfg.get("enabled", True)),
                "mode": self.mode, "relay_connected": self.mode == "relay",
                "discord_user": self.cfg.get("discord_user", ""), "last_sent": self.last_sent}

    # -- payload -------------------------------------------------------------
    def build_embed(self, model_snapshot, vg_snapshot=None, *, test: bool = False, note: str = "",
                    combat=None) -> dict:
        return build_embed(model_snapshot, vg_snapshot, test=test, note=note,
                           role_id=self.cfg.get("role_id", ""), callsign=self.cfg.get("callsign", ""),
                           combat=combat)

    # -- send ----------------------------------------------------------------
    async def send_alert(self, model_snapshot, vg_snapshot=None, *, test: bool = False, note: str = "",
                         combat=None) -> dict:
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
        payload = self.build_embed(model_snapshot, vg_snapshot, test=test, note=note, combat=combat)
        relay = self.mode == "relay"
        try:
            if relay:
                fn = self.relay_poster or _post_relay
                body = {"test": bool(test), "embed": payload["embeds"][0]}
                status, text = await asyncio.to_thread(fn, self.cfg["relay_url"] + "/alert",
                                                       body, self.cfg["relay_token"])
            else:
                status, text = await asyncio.to_thread(self.poster, self.cfg["webhook_url"], payload)
        except Exception as e:          # never include the URL or token in errors
            status, text = 0, type(e).__name__
        status = int(status or 0)
        if 200 <= status < 300:
            self.last_sent = datetime.now(timezone.utc).isoformat(timespec="seconds")
            self.last_error = ""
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
            return r.status, ""
    except urllib.error.HTTPError as e:
        return e.code, ""
    except Exception as e:
        return 0, type(e).__name__


def _post_json(url: str, payload: dict) -> tuple[int, str]:
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url + ("&" if "?" in url else "?") + "wait=true", data=data, method="POST",
                                 headers={"Content-Type": "application/json", "User-Agent": "ApexDash-QRF/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_S) as r:
            return r.status, ""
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
                role_id: str = "", callsign: str = "", combat=None) -> dict:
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

    fields = [{"name": "Pilot", "value": pilot[:200], "inline": True},
              {"name": "Status", "value": status[:1000], "inline": True},
              {"name": "Location", "value": location[:1000], "inline": False}]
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
             "footer": {"text": "Apex Dynamics Flight Dash"}}
    rid = _clean_role(role_id)
    header = "✅ **APEX DASH QRF TEST**" if test else "🚨 **QRF / MAYDAY ALERT**"
    content = (f"<@&{rid}> " if rid and not test else "") + header
    payload = {"content": content, "embeds": [embed],
               "allowed_mentions": {"parse": [], "roles": [rid] if rid and not test else []}}
    return payload
