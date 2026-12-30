"""Apex Dash - Wave 2 org relay client, data models and local store (stdlib only, no Qt).

Shared / org features that ride on the EXISTING org relay (the Discord QRF Cloudflare Worker in
qrf-worker/): same Org Relay URL and the same personal token Dash already gets from
CONFIG > ADD-ONS > DISCORD QRF > CONNECT DISCORD (saved in qrf.json). No second login.

  * Custom player beacons   MEDICAL / REINFORCEMENTS / MINING / FUEL, visibility ORG / FRIENDS / SERVER
  * Crowdsourced interdiction alerts between two QT points
  * Live party fleet health (short room codes like APEX-42) and org op rosters

Transports:
  HttpTransport    talks to the deployed relay with "Authorization: Bearer <token>"
  MemoryTransport  in-process relay (OrgStore) used by DEMO mode and the unit tests

Local settings live in org_relay.json next to this file (personal, git-ignored). It never holds the
relay token: the token is only read from qrf.json at request time and is never logged or returned.
"""
from __future__ import annotations

import json
import math
import os
import random
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
STATE_FILE = HERE / "org_relay.json"
QRF_FILE = HERE / "qrf.json"

BEACON_TYPES = ("MEDICAL", "REINFORCEMENTS", "MINING", "FUEL")
VISIBILITIES = ("ORG", "FRIENDS", "SERVER")
THREATS = ("LOW", "MEDIUM", "HIGH")
OP_ROLES = ("PILOT", "GUNNER", "MEDIC", "ESCORT", "LOGISTICS", "MINING", "QRF")
RATE_TAGS = ("GREAT HELP", "FAST", "FRIENDLY", "LATE", "NO SHOW")

BEACON_TTL_S = 3600.0            # open beacons
SESSION_TTL_S = 4 * 3600.0       # accepted sessions (until CLOSE & RATE)
INTERDICT_TTL_MIN_DEFAULT = 30
INTERDICT_TTL_MIN_RANGE = (5, 240)
PARTY_STALE_S = 30.0             # wingman not heard from -> pruned
PARTY_IDLE_S = 3600.0            # empty / abandoned party rooms
OP_TTL_S = 48 * 3600.0
TIMEOUT_S = 8.0
SHARD_PRESENCE_TTL_S = 300.0
BFS_TTL_S = 30.0                 # Blue-Force Squadron heartbeat expiry     # active org shard heartbeat expiry (~5 min)
OFFLINE_TEXT = "Connect Relay in CONFIG"

STATE_DEFAULTS = {"callsign": "", "friends": [], "demo": False, "party_code": "", "share_fleet": False,
                  "interdict_ttl_min": INTERDICT_TTL_MIN_DEFAULT, "beacon_visibility": "ORG"}
_SECRET_KEYS = {"relay_token", "token", "webhook_url", "secret", "passphrase", "relay_secret"}


# --------------------------------------------------------------------------- small helpers
def _s(v, n=64) -> str:
    return re.sub(r"\s+", " ", str(v if v is not None else "")).strip()[:n]


def _f(v):
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def _pct(v):
    x = _f(v)
    if x is None:
        return None
    if 0.0 <= x <= 1.0:
        x *= 100.0
    return int(round(max(0.0, min(100.0, x))))


def _choice(v, allowed, default):
    s = _s(v, 32).upper()
    return s if s in allowed else default


def clean_friends(v) -> list:
    if isinstance(v, str):
        v = re.split(r"[,;\n]", v)
    out = []
    for x in v if isinstance(v, (list, tuple)) else []:
        s = _s(x, 40)
        if s and s.lower() not in {o.lower() for o in out}:
            out.append(s)
    return out[:50]


def clean_ttl_min(v) -> int:
    try:
        n = int(round(float(v)))
    except (TypeError, ValueError):
        return INTERDICT_TTL_MIN_DEFAULT
    lo, hi = INTERDICT_TTL_MIN_RANGE
    return max(lo, min(hi, n))


def clean_party_code(v) -> str:
    s = re.sub(r"[^A-Z0-9-]", "", _s(v, 16).upper())
    return s[:12]


def new_party_code(rng=random) -> str:
    return "APEX-%02d" % rng.randint(10, 99)


def clean_location(loc) -> dict:
    """Compact location: {text, body, lat, lon}. Accepts a string or a dict."""
    if isinstance(loc, str):
        return {"text": _s(loc, 120)}
    if not isinstance(loc, dict):
        return {}
    out = {}
    if loc.get("text"):
        out["text"] = _s(loc.get("text"), 120)
    if loc.get("body"):
        out["body"] = _s(loc.get("body"), 60)
    lat, lon = _f(loc.get("lat")), _f(loc.get("lon"))
    if lat is not None and lon is not None and -90 <= lat <= 90 and -180 <= lon <= 180:
        out["lat"], out["lon"] = round(lat, 6), round(lon, 6)
    return out


def location_text(loc) -> str:
    loc = loc if isinstance(loc, dict) else clean_location(loc)
    if not loc:
        return ""
    if loc.get("text"):
        return loc["text"]
    bits = []
    if loc.get("body"):
        bits.append(loc["body"])
    if "lat" in loc:
        bits.append("%.3f, %.3f" % (loc["lat"], loc["lon"]))
    return " ".join(bits)


_BODY_RADIUS_M = {"stanton": 1_000_000.0}   # rough; planet radius only matters for surface distances


def distance_km(a, b):
    """Great-circle distance in km between two locations on the same body, else None."""
    a, b = clean_location(a), clean_location(b)
    if "lat" not in a or "lat" not in b:
        return None
    ba, bb = (a.get("body") or "").lower(), (b.get("body") or "").lower()
    if ba and bb and ba != bb:
        return None
    r = 1_000_000.0
    for k, v in _BODY_RADIUS_M.items():
        if k in ba or k in bb:
            r = v
    p1, p2 = math.radians(a["lat"]), math.radians(b["lat"])
    dl = math.radians(b["lon"] - a["lon"])
    h = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(min(1.0, math.sqrt(h))) / 1000.0


def fmt_distance(km) -> str:
    if km is None:
        return "—"
    if km < 1:
        return "%d m" % int(round(km * 1000))
    if km < 100:
        return "%.1f km" % km
    return "%d km" % int(round(km))


def fmt_age(seconds) -> str:
    s = max(0, int(seconds or 0))
    if s < 60:
        return "%ds" % s
    if s < 3600:
        return "%dm" % (s // 60)
    return "%dh%02dm" % (s // 3600, (s % 3600) // 60)


def corridor_key(a, b) -> str:
    """Direction-independent corridor id: 'Levski' <-> 'Nyx I' == 'Nyx I' <-> 'Levski'."""
    x, y = sorted([_s(a, 60).lower(), _s(b, 60).lower()])
    return x + "|" + y


def interdiction_banner_text(alert: dict, now: float) -> str:
    """NAV heads-up line, e.g. 'INTERDICTION  Levski ↔ Nyx I · 4m ago · HIGH · dogleg advised'."""
    if not isinstance(alert, dict):
        return ""
    age = fmt_age(now - float(alert.get("created") or now))
    bits = ["⚠ INTERDICTION", "%s ↔ %s" % (alert.get("from") or "?", alert.get("to") or "?"), age + " ago"]
    if alert.get("threat"):
        bits.append(str(alert["threat"]))
    n = int(alert.get("reports") or 1)
    if n > 1:
        bits.append("%d reports" % n)
    bits.append("dogleg advised")
    return " · ".join(bits)


def telemetry_snapshot(M=None, vg=None, combat=None, ship_name: str = "") -> dict:
    """Compact live snapshot from Dash telemetry + NAV: {ship, location, shields, hull, mode}."""
    out = {"ship": _s(ship_name, 40), "location": {}, "shields": None, "hull": None, "mode": ""}
    body = ""
    try:
        spot = (vg or {}).get("spot") if isinstance(vg, dict) else None
        if isinstance(spot, dict):
            body = _s(spot.get("body_name"), 60)
            out["location"] = clean_location({"body": body, "lat": spot.get("lat_deg"), "lon": spot.get("lon_deg"),
                                              "text": (body + " " + spot["scar"]) if spot.get("scar") else body})
    except Exception:
        pass
    if M is not None:
        try:
            if not out["ship"]:
                out["ship"] = _s(M.g("vehicle.name") if hasattr(M, "g") else "", 40)
        except Exception:
            pass
        try:
            if not out["location"]:
                loc = M.location() or {}
                txt = loc.get("breadcrumb") or loc.get("jurisdiction") or ""
                if txt:
                    out["location"] = {"text": _s(txt, 120)}
        except Exception:
            pass
        try:
            import dashmodel as dm
            V = dm.V
            out["shields"] = _pct(M.frac(V + "shields.level"))
            out["hull"] = _pct(M.frac(V + "health"))
            mm = M.master_mode() or ""
            qt = (M.quantum() or {}).get("summary") or ""
            mode = mm
            if "TRAVEL" in str(qt).upper() or str(qt).upper().startswith("QT"):
                mode = "QUANTUM"
            if isinstance(combat, dict) and combat.get("in_combat"):
                mode = "COMBAT"
            out["mode"] = _s(mode, 16).upper()
        except Exception:
            pass
    return out


# --------------------------------------------------------------------------- local settings
class OrgState:
    """Personal Wave 2 settings (org_relay.json). Secrets are stripped on load and never written."""

    def __init__(self, path: Path | None = None):
        self.path = Path(path) if path else STATE_FILE
        self.data = dict(STATE_DEFAULTS)
        self.load()

    def load(self):
        try:
            d = json.loads(self.path.read_text(encoding="utf-8-sig"))
        except Exception:
            d = {}
        d = d if isinstance(d, dict) else {}
        self.data = {
            "callsign": _s(d.get("callsign"), 40),
            "friends": clean_friends(d.get("friends")),
            "demo": bool(d.get("demo", False)),
            "party_code": clean_party_code(d.get("party_code")),
            "share_fleet": bool(d.get("share_fleet", False)),
            "interdict_ttl_min": clean_ttl_min(d.get("interdict_ttl_min", INTERDICT_TTL_MIN_DEFAULT)),
            "beacon_visibility": _choice(d.get("beacon_visibility"), VISIBILITIES, "ORG"),
        }
        return self.data

    def update(self, patch: dict):
        d = dict(self.data)
        patch = patch if isinstance(patch, dict) else {}
        if "callsign" in patch:
            d["callsign"] = _s(patch["callsign"], 40)
        if "friends" in patch:
            d["friends"] = clean_friends(patch["friends"])
        for k in ("demo", "share_fleet"):
            if k in patch:
                d[k] = bool(patch[k])
        if "party_code" in patch:
            d["party_code"] = clean_party_code(patch["party_code"])
        if "interdict_ttl_min" in patch:
            d["interdict_ttl_min"] = clean_ttl_min(patch["interdict_ttl_min"])
        if "beacon_visibility" in patch:
            d["beacon_visibility"] = _choice(patch["beacon_visibility"], VISIBILITIES, "ORG")
        self.data = d
        self.save()
        return d

    def save(self) -> bool:
        clean = {k: v for k, v in self.data.items() if k not in _SECRET_KEYS}
        try:
            tmp = self.path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(clean, indent=2), encoding="utf-8")
            os.replace(tmp, self.path)
            return True
        except Exception:
            return False


def read_qrf_relay(path: Path | None = None) -> dict:
    """{relay_url, token, user, callsign} from the existing QRF config (token kept private to the client)."""
    p = Path(path) if path else QRF_FILE
    try:
        d = json.loads(p.read_text(encoding="utf-8-sig"))
    except Exception:
        d = {}
    d = d if isinstance(d, dict) else {}
    url = _s(d.get("relay_url"), 300).rstrip("/")
    if not url:
        try:
            import qrf as _qrfm
            url = _qrfm.DEFAULT_RELAY_URL
        except Exception:
            url = "https://apex-qrf-relay.apex-dynamics.workers.dev"
    if url and not re.match(r"^(https://|http://(127\.0\.0\.1|localhost)(:\d+)?(/|$))", url):
        url = ""
    return {"relay_url": url, "token": _s(d.get("relay_token"), 2048),
            "user": _s(d.get("discord_user"), 64), "callsign": _s(d.get("callsign"), 40)}


def current_shard_id() -> str:
    """Live PU shard id published by the bridge's shard tracker ('' when in menu / unknown)."""
    try:
        import shard_tracker as _stm
        return str(getattr(_stm, "CURRENT_SHARD_ID", "") or "")
    except Exception:
        return ""


# --------------------------------------------------------------------------- in-memory relay store
class OrgStore:
    """Reference implementation of the relay's shared state (mirrors qrf-worker/worker.js)."""

    def __init__(self, clock=time.time):
        self.clock = clock
        self.lock = threading.RLock()
        self.beacons: dict = {}
        self.interdictions: dict = {}
        self.parties: dict = {}
        self.ops: dict = {}
        self.ratings: dict = {}      # uid -> {"sum", "count", "tags": {}}
        self._hits: dict = {}        # uid -> [write timestamps] (rate limit)
        self.shard_presence: dict = {}   # uid -> {shard_id, short, region, ship, location, callsign, updated}
        self.bfs: dict = {}              # uid -> Blue-Force Squadron heartbeat (TTL 30 s)

    # -- helpers
    def _id(self) -> str:
        return uuid.uuid4().hex[:10]

    def rating_of(self, uid) -> dict:
        r = self.ratings.get(uid) or {}
        n = int(r.get("count") or 0)
        return {"rating_avg": round(r["sum"] / n, 1) if n else None, "rating_count": n}

    def _rate_ok(self, uid) -> bool:
        now = self.clock()
        hits = [t for t in self._hits.get(uid, []) if now - t < 60.0]
        if len(hits) >= 120:
            self._hits[uid] = hits
            return False
        hits.append(now)
        self._hits[uid] = hits
        return True

    def prune(self):
        now = self.clock()
        for bid, b in list(self.beacons.items()):
            if now >= float(b.get("expires") or 0):
                del self.beacons[bid]
        for k, a in list(self.interdictions.items()):
            if now >= float(a.get("expires") or 0):
                del self.interdictions[k]
        for code, p in list(self.parties.items()):
            for uid, m in list(p["members"].items()):
                if now - float(m.get("updated") or 0) > PARTY_STALE_S:
                    del p["members"][uid]
            if now - float(p.get("touched") or 0) > PARTY_IDLE_S:
                del self.parties[code]
        for oid, o in list(self.ops.items()):
            if now >= float(o.get("expires") or 0):
                del self.ops[oid]
        for uid, m in list(self.shard_presence.items()):
            if now - float(m.get("updated") or 0) > SHARD_PRESENCE_TTL_S:
                del self.shard_presence[uid]
        for uid, m in list(self.bfs.items()):
            if now - float(m.get("updated") or 0) > BFS_TTL_S:
                del self.bfs[uid]

    # -- beacons
    def _visible(self, b, actor) -> bool:
        uid, cs = actor["uid"], actor["callsign"].lower()
        if b["owner_uid"] == uid:
            return True
        sess = b.get("session") or {}
        if sess.get("responder_uid") == uid:
            return True
        if b["visibility"] in ("ORG", "SERVER"):
            return True
        aud = {x.lower() for x in b.get("audience") or []}
        friends_of_owner = {x.lower() for x in b.get("owner_friends") or []}
        return cs in aud or cs in friends_of_owner or any(a["uid"] == uid for a in b.get("applicants") or [])

    def _beacon_view(self, b, actor) -> dict:
        now = self.clock()
        owner = b["owner_uid"] == actor["uid"]
        sess = b.get("session")
        out = {k: b.get(k) for k in ("id", "type", "visibility", "owner_callsign", "ship", "note", "location",
                                     "status", "created", "expires")}
        if b.get("shard_id"):
            out["shard_id"] = b["shard_id"]
        out["mine"] = owner
        out["age_s"] = max(0, now - b["created"])
        out["owner_rating"] = self.rating_of(b["owner_uid"])
        apps = b.get("applicants") or []
        out["applied"] = any(a["uid"] == actor["uid"] for a in apps)
        if owner:
            out["applicants"] = [dict(a, **self.rating_of(a["uid"])) for a in apps]
        else:
            out["applicants_count"] = len(apps)
        if sess and (owner or sess.get("responder_uid") == actor["uid"]):
            pos = sess.get("positions") or {}
            other = sess["responder_uid"] if owner else b["owner_uid"]
            me = actor["uid"]
            out["session"] = {"responder_callsign": sess.get("responder_callsign"),
                              "partner_callsign": sess.get("responder_callsign") if owner else b["owner_callsign"],
                              "partner_ship": (pos.get(other) or {}).get("ship") or "",
                              "partner_location": (pos.get(other) or {}).get("location") or {},
                              "distance_km": distance_km((pos.get(me) or {}).get("location"),
                                                         (pos.get(other) or {}).get("location")),
                              "role": "requester" if owner else "responder"}
        return out

    def beacon_create(self, actor, body):
        t = _choice(body.get("type"), BEACON_TYPES, "")
        if not t:
            return 400, {"ok": False, "error": "Pick a beacon type"}
        now = self.clock()
        ttl = _f(body.get("ttl_s")) or BEACON_TTL_S
        ttl = max(60.0, min(6 * 3600.0, ttl))
        b = {"id": self._id(), "type": t, "visibility": _choice(body.get("visibility"), VISIBILITIES, "ORG"),
             "owner_uid": actor["uid"], "owner_callsign": _s(body.get("callsign"), 40) or actor["callsign"],
             "owner_friends": clean_friends(body.get("friends")), "audience": clean_friends(body.get("audience")),
             "ship": _s(body.get("ship"), 40), "note": _s(body.get("note"), 140),
             "location": clean_location(body.get("location")), "status": "open", "created": now,
             "shard_id": _s(body.get("shard_id"), 80) if _choice(body.get("visibility"), VISIBILITIES, "ORG") == "SERVER" else "",
             "expires": now + ttl, "applicants": [], "session": None}
        self.beacons[b["id"]] = b
        return 200, {"ok": True, "beacon": self._beacon_view(b, actor)}

    def beacon_list(self, actor):
        rows = [self._beacon_view(b, actor) for b in self.beacons.values()
                if b["status"] != "closed" and self._visible(b, actor)]
        rows.sort(key=lambda r: -float(r["created"]))
        return 200, {"ok": True, "beacons": rows}

    def _beacon(self, bid):
        return self.beacons.get(_s(bid, 20))

    def beacon_apply(self, actor, bid, body):
        b = self._beacon(bid)
        if not b or b["status"] == "closed":
            return 404, {"ok": False, "error": "Beacon not found or expired"}
        if not self._visible(b, actor):
            return 403, {"ok": False, "error": "Beacon not visible"}
        if b["owner_uid"] == actor["uid"]:
            return 400, {"ok": False, "error": "That is your own beacon"}
        if b["status"] != "open":
            return 409, {"ok": False, "error": "Beacon already has a responder"}
        a = next((x for x in b["applicants"] if x["uid"] == actor["uid"]), None)
        rec = {"uid": actor["uid"], "callsign": _s(body.get("callsign"), 40) or actor["callsign"],
               "ship": _s(body.get("ship"), 40), "location": clean_location(body.get("location")),
               "ts": self.clock()}
        if a:
            a.update(rec)
        else:
            b["applicants"].append(rec)
        return 200, {"ok": True, "beacon": self._beacon_view(b, actor)}

    def beacon_accept(self, actor, bid, body):
        b = self._beacon(bid)
        if not b:
            return 404, {"ok": False, "error": "Beacon not found or expired"}
        if b["owner_uid"] != actor["uid"]:
            return 403, {"ok": False, "error": "Only the pilot who sent the beacon can accept"}
        if b["status"] != "open":
            return 409, {"ok": False, "error": "Beacon already has a responder"}
        want = _s(body.get("applicant_uid") or body.get("applicant"), 64)
        a = next((x for x in b["applicants"] if x["uid"] == want or x["callsign"].lower() == want.lower()), None)
        if not a:
            return 404, {"ok": False, "error": "Applicant not found"}
        now = self.clock()
        b["status"] = "active"
        b["expires"] = now + SESSION_TTL_S
        b["session"] = {"responder_uid": a["uid"], "responder_callsign": a["callsign"], "started": now,
                        "positions": {b["owner_uid"]: {"location": b["location"], "ship": b["ship"], "ts": now},
                                      a["uid"]: {"location": a.get("location") or {}, "ship": a.get("ship") or "",
                                                 "ts": now}}}
        return 200, {"ok": True, "beacon": self._beacon_view(b, actor)}

    def beacon_telemetry(self, actor, bid, body):
        b = self._beacon(bid)
        if not b or not b.get("session"):
            return 404, {"ok": False, "error": "No active session"}
        sess = b["session"]
        if actor["uid"] not in (b["owner_uid"], sess["responder_uid"]):
            return 403, {"ok": False, "error": "Not part of this session"}
        pos = sess["positions"].setdefault(actor["uid"], {})
        loc = clean_location(body.get("location"))
        if loc:
            pos["location"] = loc
        if body.get("ship"):
            pos["ship"] = _s(body.get("ship"), 40)
        pos["ts"] = self.clock()
        return 200, {"ok": True, "beacon": self._beacon_view(b, actor)}

    def beacon_close(self, actor, bid, body):
        b = self._beacon(bid)
        if not b:
            return 404, {"ok": False, "error": "Beacon not found or expired"}
        sess = b.get("session")
        allowed = {b["owner_uid"]} | ({sess["responder_uid"]} if sess else set())
        if actor["uid"] not in allowed:
            return 403, {"ok": False, "error": "Not part of this beacon"}
        rated = None
        stars = _f(body.get("stars"))
        if sess and stars is not None:
            stars = int(max(1, min(5, round(stars))))
            other = sess["responder_uid"] if actor["uid"] == b["owner_uid"] else b["owner_uid"]
            r = self.ratings.setdefault(other, {"sum": 0, "count": 0, "tags": {}})
            r["sum"] += stars
            r["count"] += 1
            tag = _choice(body.get("tag"), RATE_TAGS, "")
            if tag:
                r["tags"][tag] = r["tags"].get(tag, 0) + 1
            rated = {"stars": stars, "tag": tag}
        del self.beacons[b["id"]]
        return 200, {"ok": True, "closed": b["id"], "rated": rated}

    # -- interdictions
    def interdiction_flag(self, actor, body):
        a, z = _s(body.get("from"), 60), _s(body.get("to"), 60)
        if not a or not z:
            return 400, {"ok": False, "error": "Enter both QT points (FROM and TO)"}
        if a.lower() == z.lower():
            return 400, {"ok": False, "error": "FROM and TO must be different"}
        now = self.clock()
        ttl = clean_ttl_min(body.get("ttl_min", INTERDICT_TTL_MIN_DEFAULT)) * 60.0
        key = corridor_key(a, z)
        threat = _choice(body.get("threat"), THREATS, "MEDIUM")
        cur = self.interdictions.get(key)
        if cur:
            cur["reports"] = int(cur.get("reports") or 1) + 1
            cur["created"] = now
            cur["expires"] = now + ttl
            if THREATS.index(threat) > THREATS.index(cur.get("threat") or "LOW"):
                cur["threat"] = threat
            if body.get("note"):
                cur["note"] = _s(body.get("note"), 140)
            cur.setdefault("reporters", [])
            if actor["uid"] not in cur["reporters"]:
                cur["reporters"].append(actor["uid"])
            return 200, {"ok": True, "alert": self._alert_view(cur), "deduplicated": True}
        al = {"id": self._id(), "key": key, "from": a, "to": z, "threat": threat, "note": _s(body.get("note"), 140),
              "created": now, "expires": now + ttl, "reports": 1, "by": _s(body.get("callsign"), 40) or actor["callsign"],
              "reporters": [actor["uid"]], "live": bool(body.get("live")),
              "shard_id": _s(body.get("shard_id"), 80)}
        self.interdictions[key] = al
        return 200, {"ok": True, "alert": self._alert_view(al), "deduplicated": False}

    def _alert_view(self, a):
        now = self.clock()
        return {k: a.get(k) for k in ("id", "from", "to", "threat", "note", "created", "expires", "reports", "by", "live")} | ({"shard_id": a["shard_id"]} if a.get("shard_id") else {}) | {
            "age_s": max(0, now - a["created"]), "expires_in_s": max(0, a["expires"] - now)}

    def interdiction_list(self, actor):
        rows = sorted((self._alert_view(a) for a in self.interdictions.values()), key=lambda r: -r["created"])
        return 200, {"ok": True, "alerts": rows}

    def interdiction_clear(self, actor, aid):
        for k, a in list(self.interdictions.items()):
            if a["id"] == _s(aid, 20):
                if actor["uid"] not in a.get("reporters", []):
                    return 403, {"ok": False, "error": "Only a pilot who flagged it can clear it"}
                del self.interdictions[k]
                return 200, {"ok": True}
        return 404, {"ok": False, "error": "Alert not found"}

    # -- party fleet health
    def _party_view(self, p, actor):
        now = self.clock()
        ms = []
        for uid, m in p["members"].items():
            ms.append({k: m.get(k) for k in ("callsign", "ship", "shields", "hull", "mode", "location")} | {
                "me": uid == actor["uid"], "age_s": max(0, now - float(m.get("updated") or now))})
        ms.sort(key=lambda m: (not m["me"], str(m.get("callsign") or "").lower()))
        return {"code": p["code"], "members": ms}

    def party_create(self, actor, body):
        code = clean_party_code(body.get("code")) or ""
        for _ in range(50):
            if code and code not in self.parties:
                break
            if code and code in self.parties and body.get("code"):
                return self.party_join(actor, {"code": code})
            code = new_party_code()
        self.parties[code] = {"code": code, "members": {}, "touched": self.clock(), "owner": actor["uid"]}
        return self.party_join(actor, {"code": code})

    def party_join(self, actor, body):
        code = clean_party_code(body.get("code"))
        if not code:
            return 400, {"ok": False, "error": "Enter a party code"}
        p = self.parties.get(code)
        if not p:
            # joining a code nobody created yet opens the room (simple for org mates)
            p = self.parties[code] = {"code": code, "members": {}, "touched": self.clock(), "owner": actor["uid"]}
        p["touched"] = self.clock()
        p["members"].setdefault(actor["uid"], {"callsign": actor["callsign"], "updated": self.clock()})
        return 200, {"ok": True, "party": self._party_view(p, actor)}

    def party_push(self, actor, body):
        code = clean_party_code(body.get("code"))
        p = self.parties.get(code)
        if not p:
            return 404, {"ok": False, "error": "Party not found"}
        now = self.clock()
        m = p["members"].setdefault(actor["uid"], {})
        m.update({"callsign": _s(body.get("callsign"), 40) or actor["callsign"], "ship": _s(body.get("ship"), 40),
                  "shields": _pct(body.get("shields")), "hull": _pct(body.get("hull")),
                  "mode": _s(body.get("mode"), 16).upper(), "location": clean_location(body.get("location")),
                  "updated": now})
        p["touched"] = now
        self.prune()
        return 200, {"ok": True, "party": self._party_view(p, actor)}

    def party_get(self, actor, code):
        p = self.parties.get(clean_party_code(code))
        if not p:
            return 404, {"ok": False, "error": "Party not found"}
        return 200, {"ok": True, "party": self._party_view(p, actor)}

    def party_leave(self, actor, body):
        p = self.parties.get(clean_party_code(body.get("code")))
        if p:
            p["members"].pop(actor["uid"], None)
            if not p["members"]:
                self.parties.pop(p["code"], None)
        return 200, {"ok": True}

    # -- ops
    def _op_view(self, o, actor):
        ms = [dict(m, me=m["uid"] == actor["uid"]) for m in o["members"]]
        for m in ms:
            m.pop("uid", None)
        return {k: o.get(k) for k in ("id", "title", "time", "rally", "leader", "created")} | {
            "members": ms, "mine": o["leader_uid"] == actor["uid"]}

    def op_create(self, actor, body):
        title = _s(body.get("title"), 60)
        if not title:
            return 400, {"ok": False, "error": "Give the op a title"}
        now = self.clock()
        o = {"id": self._id(), "title": title, "time": _s(body.get("time"), 40), "rally": _s(body.get("rally"), 60),
             "leader": _s(body.get("leader"), 40) or actor["callsign"], "leader_uid": actor["uid"],
             "created": now, "expires": now + OP_TTL_S, "members": []}
        self.ops[o["id"]] = o
        role = _choice(body.get("role"), OP_ROLES, "")
        if role:
            self.op_join(actor, o["id"], {"role": role, "ship": body.get("ship")})
        return 200, {"ok": True, "op": self._op_view(o, actor)}

    def op_list(self, actor):
        rows = sorted((self._op_view(o, actor) for o in self.ops.values()), key=lambda r: -r["created"])
        return 200, {"ok": True, "ops": rows}

    def op_join(self, actor, oid, body):
        o = self.ops.get(_s(oid, 20))
        if not o:
            return 404, {"ok": False, "error": "Op not found"}
        role = _choice(body.get("role"), OP_ROLES, "PILOT")
        m = next((x for x in o["members"] if x["uid"] == actor["uid"]), None)
        if m is None:
            m = {"uid": actor["uid"], "ready": False}
            o["members"].append(m)
        m["callsign"] = _s(body.get("callsign"), 40) or actor["callsign"]
        m["role"] = role
        if "ship" in body:
            m["ship"] = _s(body.get("ship"), 40)
        m.setdefault("ship", "")
        if "ready" in body:
            m["ready"] = bool(body.get("ready"))
        return 200, {"ok": True, "op": self._op_view(o, actor)}

    def op_ready(self, actor, oid, body):
        o = self.ops.get(_s(oid, 20))
        if not o:
            return 404, {"ok": False, "error": "Op not found"}
        m = next((x for x in o["members"] if x["uid"] == actor["uid"]), None)
        if m is None:
            return 400, {"ok": False, "error": "Join the op first"}
        m["ready"] = bool(body.get("ready")) if "ready" in body else not m.get("ready")
        return 200, {"ok": True, "op": self._op_view(o, actor)}

    def op_leave(self, actor, oid):
        o = self.ops.get(_s(oid, 20))
        if not o:
            return 404, {"ok": False, "error": "Op not found"}
        o["members"] = [x for x in o["members"] if x["uid"] != actor["uid"]]
        return 200, {"ok": True, "op": self._op_view(o, actor)}

    def op_delete(self, actor, oid):
        o = self.ops.get(_s(oid, 20))
        if not o:
            return 404, {"ok": False, "error": "Op not found"}
        if o["leader_uid"] != actor["uid"]:
            return 403, {"ok": False, "error": "Only the op leader can remove it"}
        del self.ops[o["id"]]
        return 200, {"ok": True}

    # -- router (same paths as the Worker)
    # -- active org shards (presence heartbeat, TTL ~5 min)
    def shard_heartbeat(self, actor, body):
        sid = _s(body.get("shard_id"), 80)
        if not sid or sid.lower().startswith("local"):
            self.shard_presence.pop(actor["uid"], None)
            return 200, {"ok": True, "left": True}
        try:
            import shard_tracker as _stm
            info = _stm.parse_shard_id(sid)
        except Exception:
            info = {"short": sid, "region": ""}
        self.shard_presence[actor["uid"]] = {
            "shard_id": sid, "short": _s(body.get("short"), 24) or info.get("short") or sid,
            "region": _s(body.get("region"), 12) or info.get("region") or "",
            "ship": _s(body.get("ship"), 40), "location": clean_location(body.get("location")),
            "callsign": _s(body.get("callsign"), 40) or actor["callsign"], "updated": self.clock()}
        return 200, {"ok": True, "ttl_s": SHARD_PRESENCE_TTL_S}

    def shard_list(self, actor):
        now = self.clock()
        groups: dict = {}
        for uid, m in self.shard_presence.items():
            g = groups.setdefault(m["shard_id"], {"shard_id": m["shard_id"], "short": m["short"],
                                                 "region": m["region"], "members": []})
            g["members"].append({"callsign": m["callsign"], "ship": m["ship"], "location": m["location"],
                                 "age_s": max(0, now - m["updated"]), "mine": uid == actor["uid"]})
        out = sorted(groups.values(), key=lambda g: (-len(g["members"]), g["short"]))
        for g in out:
            g["members"].sort(key=lambda x: x["callsign"].lower())
            g["count"] = len(g["members"])
        return 200, {"ok": True, "shards": out, "ttl_s": SHARD_PRESENCE_TTL_S}

    # -- Blue-Force Squadron (wingman telemetry heartbeat, TTL 30 s)
    def bfs_heartbeat(self, actor, body):
        import bfs as _bfs
        if body.get("leave"):
            self.bfs.pop(actor["uid"], None)
            return 200, {"ok": True, "left": True}
        m = _bfs.clean_member(body, actor.get("callsign") or "", actor["uid"])
        m["callsign"] = _s(body.get("callsign"), 40) or actor["callsign"]
        m["updated"] = self.clock()
        self.bfs[actor["uid"]] = m
        return 200, {"ok": True, "ttl_s": BFS_TTL_S}

    def bfs_list(self, actor):
        now = self.clock()
        out, own = [], None
        for uid, m in self.bfs.items():
            v = {k: m.get(k) for k in ("callsign", "ship", "pos", "lat", "lon", "alt_m", "body", "hdg",
                                       "shields_pct", "hull_pct", "mode", "locked", "downed")}
            v["age_s"] = round(max(0.0, now - float(m.get("updated") or 0)), 1)
            v["mine"] = uid == actor["uid"]
            if v["mine"]:
                own = v
            else:
                out.append(v)
        out.sort(key=lambda x: x["callsign"].lower())
        return 200, {"ok": True, "members": out, "own": own, "ttl_s": BFS_TTL_S}

    def handle(self, actor: dict, method: str, path: str, body: dict | None = None, query: dict | None = None):
        actor = {"uid": _s(actor.get("uid"), 64) or "anon",
                 "callsign": _s(actor.get("callsign") or actor.get("user"), 40) or "Pilot"}
        body = body if isinstance(body, dict) else {}
        query = query or {}
        with self.lock:
            self.prune()
            if method != "GET" and not self._rate_ok(actor["uid"]):
                return 429, {"ok": False, "error": "Too many requests - slow down"}
            parts = [p for p in path.split("?")[0].strip("/").split("/") if p]
            if parts[:1] != ["org"]:
                return 404, {"ok": False, "error": "Not found"}
            p = parts[1:]
            M = method.upper()
            try:
                if p == ["health"] and M == "GET":
                    return 200, {"ok": True, "org_relay": 1}
                if p == ["shards", "heartbeat"] and M == "POST":
                    return self.shard_heartbeat(actor, body)
                if p == ["shards"] and M == "GET":
                    return self.shard_list(actor)
                if p == ["bfs", "heartbeat"] and M == "POST":
                    return self.bfs_heartbeat(actor, body)
                if p == ["bfs"] and M == "GET":
                    return self.bfs_list(actor)
                if p == ["beacons"]:
                    if M == "GET":
                        return self.beacon_list(actor)
                    if M == "POST":
                        return self.beacon_create(actor, body)
                if len(p) == 3 and p[0] == "beacons" and M == "POST":
                    fn = {"apply": self.beacon_apply, "accept": self.beacon_accept,
                          "telemetry": self.beacon_telemetry, "close": self.beacon_close}.get(p[2])
                    if fn:
                        return fn(actor, p[1], body)
                if p == ["interdictions"]:
                    if M == "GET":
                        return self.interdiction_list(actor)
                    if M == "POST":
                        return self.interdiction_flag(actor, body)
                if len(p) == 3 and p[0] == "interdictions" and p[2] == "clear" and M == "POST":
                    return self.interdiction_clear(actor, p[1])
                if len(p) == 2 and p[0] == "party" and M == "POST":
                    fn = {"create": self.party_create, "join": self.party_join, "push": self.party_push,
                          "leave": self.party_leave}.get(p[1])
                    if fn:
                        return fn(actor, body)
                if p == ["party"] and M == "GET":
                    return self.party_get(actor, query.get("code"))
                if p == ["ops"]:
                    if M == "GET":
                        return self.op_list(actor)
                    if M == "POST":
                        return self.op_create(actor, body)
                if len(p) == 3 and p[0] == "ops" and M == "POST":
                    if p[2] == "join":
                        return self.op_join(actor, p[1], body)
                    if p[2] == "ready":
                        return self.op_ready(actor, p[1], body)
                    if p[2] == "leave":
                        return self.op_leave(actor, p[1])
                    if p[2] == "delete":
                        return self.op_delete(actor, p[1])
            except Exception:
                return 500, {"ok": False, "error": "Relay error"}
            return 404, {"ok": False, "error": "Not found"}


# --------------------------------------------------------------------------- transports
class MemoryTransport:
    """Local relay for DEMO mode and tests. actor = {"uid", "callsign"} of the local pilot."""

    def __init__(self, store: OrgStore | None = None, actor: dict | None = None):
        self.store = store or OrgStore()
        self.actor = actor or {"uid": "local", "callsign": "You"}

    def request(self, method, path, body=None, query=None):
        return self.store.handle(self.actor, method, path, body, query)


class HttpTransport:
    def __init__(self, base_url: str, token: str, timeout: float = TIMEOUT_S):
        self.base = str(base_url or "").rstrip("/")
        self._token = str(token or "")
        self.timeout = timeout

    def request(self, method, path, body=None, query=None):
        url = self.base + path
        if query:
            url += "?" + urllib.parse.urlencode({k: v for k, v in query.items() if v is not None})
        data = json.dumps(body or {}).encode("utf-8") if method != "GET" else None
        req = urllib.request.Request(url, data=data, method=method, headers={
            "Content-Type": "application/json", "User-Agent": "ApexDash-OrgRelay/1.0",
            "Authorization": "Bearer " + self._token})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                txt = r.read().decode("utf-8", "replace")
                status = r.status
        except urllib.error.HTTPError as e:
            status = e.code
            try:
                txt = e.read().decode("utf-8", "replace")
            except Exception:
                txt = ""
        except Exception:
            return 0, {"ok": False, "error": "Could not reach the org relay (no internet?)"}
        try:
            js = json.loads(txt) if txt else {}
        except Exception:
            js = {}
        if not isinstance(js, dict):
            js = {}
        if status == 404 and not js.get("error"):
            js = {"ok": False, "error": "Org relay needs the Wave 2 update (redeploy the relay)"}
        elif status in (401, 403) and not js.get("error"):
            js = {"ok": False, "error": "Relay sign-in expired - CONNECT DISCORD again in CONFIG"}
        return status, js


# --------------------------------------------------------------------------- client
_DEMO_STORE: OrgStore | None = None


def demo_store() -> OrgStore:
    global _DEMO_STORE
    if _DEMO_STORE is None:
        _DEMO_STORE = OrgStore()
    return _DEMO_STORE


class OrgClient:
    """High-level Wave 2 API used by the UI. Picks relay / demo / offline automatically."""

    def __init__(self, state_path=None, qrf_path=None, transport=None, store: OrgStore | None = None):
        self.state = OrgState(state_path)
        self.qrf_path = Path(qrf_path) if qrf_path else QRF_FILE
        self._forced = transport
        self.demo_store = store
        self.last_error = ""

    # -- identity / mode
    def relay(self) -> dict:
        return read_qrf_relay(self.qrf_path)

    def callsign(self) -> str:
        r = self.relay()
        return self.state.data.get("callsign") or r.get("callsign") or r.get("user") or ""

    def mode(self) -> str:
        if self._forced is not None:
            return "test"
        if self.state.data.get("demo"):
            return "demo"
        r = self.relay()
        if r["relay_url"] and r["token"]:
            return "relay"
        return "offline"

    def status(self) -> dict:
        m = self.mode()
        r = self.relay()
        text = {"relay": "ORG RELAY CONNECTED", "demo": "DEMO MODE (local only)", "test": "TEST",
                "offline": OFFLINE_TEXT + " · DEMO MODE (local only)"}[m]
        return {"mode": m, "text": text, "relay_url": r["relay_url"], "relay_configured": bool(r["relay_url"]),
                "signed_in": bool(r["token"]), "callsign": self.callsign(), "last_error": self.last_error}

    def transport(self):
        if self._forced is not None:
            return self._forced
        m = self.mode()
        if m == "relay":
            r = self.relay()
            return HttpTransport(r["relay_url"], r["token"])
        st = self.demo_store or demo_store()
        return MemoryTransport(st, {"uid": "local", "callsign": self.callsign()})

    def call(self, method, path, body=None, query=None) -> dict:
        try:
            status, js = self.transport().request(method, path, body, query)
        except Exception:
            status, js = 0, {"ok": False, "error": "Relay error"}
        js = dict(js) if isinstance(js, dict) else {}
        js.setdefault("ok", 200 <= status < 300)
        js["status"] = status
        self.last_error = "" if js.get("ok") else str(js.get("error") or "Relay error")
        return js

    def _me(self, body=None) -> dict:
        b = dict(body or {})
        cs = self.callsign()
        if cs:
            b.setdefault("callsign", cs)     # otherwise the relay uses the signed-in Discord name
        return b

    # -- beacons
    def beacon_broadcast(self, btype, visibility="ORG", location=None, ship="", note="", friends=None, ttl_s=None):
        return self.call("POST", "/org/beacons", self._me({
            "type": btype, "visibility": visibility, "location": location or {}, "ship": ship, "note": note,
            **({"ttl_s": float(ttl_s)} if ttl_s else {}),
            "friends": friends if friends is not None else self.state.data.get("friends"),
            **({"shard_id": current_shard_id()} if visibility == "SERVER" and current_shard_id() else {})}))

    def beacons(self):
        return self.call("GET", "/org/beacons")

    def beacon_apply(self, bid, ship="", location=None):
        return self.call("POST", "/org/beacons/%s/apply" % bid, self._me({"ship": ship, "location": location or {}}))

    def beacon_accept(self, bid, applicant):
        return self.call("POST", "/org/beacons/%s/accept" % bid, {"applicant_uid": applicant})

    def beacon_telemetry(self, bid, location=None, ship=""):
        return self.call("POST", "/org/beacons/%s/telemetry" % bid, {"location": location or {}, "ship": ship})

    def beacon_close(self, bid, stars=None, tag=""):
        body = {}
        if stars is not None:
            body["stars"] = stars
        if tag:
            body["tag"] = tag
        return self.call("POST", "/org/beacons/%s/close" % bid, body)

    # -- interdictions
    def interdiction_flag(self, frm, to, threat="MEDIUM", note="", live=False):
        return self.call("POST", "/org/interdictions", self._me({
            "from": frm, "to": to, "threat": threat, "note": note, "live": live,
            "ttl_min": self.state.data.get("interdict_ttl_min", INTERDICT_TTL_MIN_DEFAULT),
            **({"shard_id": current_shard_id()} if current_shard_id() else {})}))

    def interdictions(self):
        return self.call("GET", "/org/interdictions")

    def interdiction_clear(self, aid):
        return self.call("POST", "/org/interdictions/%s/clear" % aid, {})

    # -- party
    def party_create(self, code=""):
        res = self.call("POST", "/org/party/create", self._me({"code": code}))
        if res.get("ok"):
            self.state.update({"party_code": (res.get("party") or {}).get("code", "")})
        return res

    def party_join(self, code):
        res = self.call("POST", "/org/party/join", self._me({"code": code}))
        if res.get("ok"):
            self.state.update({"party_code": (res.get("party") or {}).get("code", "")})
        return res

    def party_push(self, snap: dict):
        code = self.state.data.get("party_code")
        if not code:
            return {"ok": False, "error": "Not in a party"}
        return self.call("POST", "/org/party/push", self._me(dict(snap or {}, code=code)))

    def party_get(self):
        code = self.state.data.get("party_code")
        if not code:
            return {"ok": True, "party": None}
        return self.call("GET", "/org/party", query={"code": code})

    def party_leave(self):
        code = self.state.data.get("party_code")
        res = self.call("POST", "/org/party/leave", {"code": code}) if code else {"ok": True}
        self.state.update({"party_code": "", "share_fleet": False})
        return res

    # -- ops
    def op_create(self, title, when="", rally="", leader="", role="", ship=""):
        return self.call("POST", "/org/ops", self._me({"title": title, "time": when, "rally": rally,
                                                        "leader": leader, "role": role, "ship": ship}))

    def ops(self):
        return self.call("GET", "/org/ops")

    def op_join(self, oid, role="PILOT", ship=""):
        return self.call("POST", "/org/ops/%s/join" % oid, self._me({"role": role, "ship": ship}))

    def op_ready(self, oid, ready=None):
        return self.call("POST", "/org/ops/%s/ready" % oid, {} if ready is None else {"ready": bool(ready)})

    def op_leave(self, oid):
        return self.call("POST", "/org/ops/%s/leave" % oid, {})

    def op_delete(self, oid):
        return self.call("POST", "/org/ops/%s/delete" % oid, {})

    def shards_heartbeat(self, shard_id, short="", region="", ship="", location=None):
        return self.call("POST", "/org/shards/heartbeat", self._me({
            "shard_id": shard_id or "", "short": short, "region": region, "ship": ship, "location": location or {}}))

    def shards(self):
        return self.call("GET", "/org/shards")

    def bfs_heartbeat(self, payload: dict):
        return self.call("POST", "/org/bfs/heartbeat", self._me(dict(payload or {})))

    def bfs(self):
        return self.call("GET", "/org/bfs")

    def snapshot_all(self) -> dict:
        """One poll: beacons + interdictions + party + ops (used by the UI refresh timer)."""
        out = {"status": self.status()}
        b = self.beacons()
        out["beacons"] = b.get("beacons") or []
        i = self.interdictions()
        out["alerts"] = i.get("alerts") or []
        p = self.party_get()
        out["party"] = p.get("party")
        o = self.ops()
        out["ops"] = o.get("ops") or []
        out["ok"] = bool(b.get("ok"))
        out["error"] = "" if out["ok"] else (b.get("error") or "Relay error")
        return out


def seed_demo(store: OrgStore, clock=None):
    """Fill a demo store with a few sample entries from other pilots so the UI is previewable."""
    if store.beacons or store.interdictions or store.ops:
        return
    maya = {"uid": "demo-maya", "callsign": "Maya"}
    rex = {"uid": "demo-rex", "callsign": "Rex"}
    store.handle(maya, "POST", "/org/beacons", {"type": "MEDICAL", "visibility": "ORG", "ship": "Cutlass Red",
                                                "note": "Downed near outpost", "callsign": "Maya",
                                                "location": {"body": "Daymar", "lat": 12.4, "lon": -30.1,
                                                             "text": "Daymar · Shubin SCD-1"}})
    store.handle(rex, "POST", "/org/beacons", {"type": "FUEL", "visibility": "SERVER", "ship": "Starfarer",
                                               "note": "Out of quantum fuel", "callsign": "Rex",
                                               "location": {"text": "Crusader orbit"}})
    store.handle(rex, "POST", "/org/interdictions", {"from": "Levski", "to": "Nyx I", "threat": "HIGH",
                                                     "note": "Mantis + 2 fighters", "callsign": "Rex"})
    st, res = store.handle(maya, "POST", "/org/ops", {"title": "Nyx salvage run", "time": "Sat 20:00",
                                                      "rally": "Levski", "callsign": "Maya", "role": "PILOT",
                                                      "ship": "Vulture"})
    if st == 200:
        store.handle(rex, "POST", "/org/ops/%s/join" % res["op"]["id"], {"role": "ESCORT", "ship": "Gladius",
                                                                        "callsign": "Rex", "ready": True})


# --------------------------------------------------------------------------- QRF / MAYDAY NAV pins
# The panic button posts the Discord alert; it ALSO drops an ORG "REINFORCEMENTS" beacon tagged
# "QRF MAYDAY" on the same Org Relay (existing beacon API, so the deployed worker needs no change).
# Every orgmate's Dash polls the beacon list and turns those into flashing red "QRF: <Callsign>" pins
# on the full NAV map and the main-screen mini radar for QRF_PIN_TTL_S (15 min).
QRF_PIN_TTL_S = 15 * 60.0
QRF_PIN_NOTE = "QRF MAYDAY"
QRF_PIN_TYPE = "REINFORCEMENTS"


def is_qrf_beacon(b) -> bool:
    return (isinstance(b, dict) and str(b.get("type") or "").upper() == QRF_PIN_TYPE
            and str(b.get("note") or "").upper().startswith(QRF_PIN_NOTE))


def publish_qrf_pin(client, location=None, ship="", callsign="") -> dict:
    """Sender side: publish the QRF pin beacon (15 min TTL). Never raises."""
    try:
        body_note = QRF_PIN_NOTE + (f" - {callsign}" if callsign else "")
        res = client.beacon_broadcast(QRF_PIN_TYPE, "ORG", location=location or {}, ship=ship or "",
                                      note=body_note[:140], ttl_s=QRF_PIN_TTL_S)
        return {"ok": bool(res.get("ok")), "error": "" if res.get("ok") else str(res.get("error") or "Relay error")}
    except Exception as e:
        return {"ok": False, "error": type(e).__name__}


def qrf_pins_from_beacons(beacons, now=None, bfs_members=None, include_mine=False) -> list:
    """Receiver side: org beacon list -> active QRF pins (younger than 15 min, with a position)."""
    now = time.time() if now is None else float(now)
    mates = {}
    for m in bfs_members or []:
        if isinstance(m, dict) and m.get("callsign"):
            mates[str(m["callsign"]).lower()] = m
    out = []
    for b in beacons or []:
        if not is_qrf_beacon(b) or str(b.get("status") or "open") == "closed":
            continue
        if b.get("mine") and not include_mine:
            continue
        created = _f(b.get("created"))
        if created is None:
            age = _f(b.get("age_s")) or 0.0
            created = now - age
        expires = min(created + QRF_PIN_TTL_S, _f(b.get("expires")) or (created + QRF_PIN_TTL_S))
        if now >= expires:
            continue
        loc = b.get("location") if isinstance(b.get("location"), dict) else {}
        lat, lon = _f(loc.get("lat")), _f(loc.get("lon"))
        body = _s(loc.get("body"), 60)
        cs = _s(b.get("owner_callsign"), 40) or "Pilot"
        src = "beacon"
        if lat is None or lon is None:
            m = mates.get(cs.lower())
            if m and _f(m.get("lat")) is not None and _f(m.get("lon")) is not None:
                lat, lon, src = _f(m.get("lat")), _f(m.get("lon")), "bfs"
                body = body or _s(m.get("body"), 60)
        if lat is None or lon is None:
            continue
        out.append({"id": "qrf:" + str(b.get("id") or cs), "callsign": cs, "label": f"QRF: {cs}",
                    "lat": lat, "lon": lon, "body": body, "ship": _s(b.get("ship"), 40),
                    "created": created, "expires": expires, "age_s": round(max(0.0, now - created), 1),
                    "pos_source": src})
    out.sort(key=lambda q: -q["created"])
    return out


def demo_qrf_pins(now=None) -> list:
    """Probe / demo pin so the QRF marker can be previewed without a relay."""
    now = time.time() if now is None else float(now)
    return [{"id": "qrf:demo", "callsign": "Wraith", "label": "QRF: Wraith", "lat": 12.47, "lon": -33.21,
             "body": "Monox", "ship": "Aegis Gladius", "created": now - 60.0, "expires": now + QRF_PIN_TTL_S - 60.0,
             "age_s": 60.0, "pos_source": "demo", "demo": True}]
