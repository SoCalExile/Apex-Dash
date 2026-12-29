"""Apex Dash - Shard Tracker + Shard-Hop Checklist (personal, local).

Reads Star Citizen 5.0 Game.log shard lines (fed by gamelog.GameLogWatcher):

  <Join PU> address[..] port[..] shard[pub_use1b_13459838_120] locationId[..] ...
  <Update Shard Id> New Shard Id: pub_use1b_13459838_120. Old Shard Id ...
  <ActorAction_ResetActionState> ... Reason: Lost authority          (server hiccup)
  SeedShard ... local_shard                                          (frontend / menu)

Keeps a personal checklist of visited PU shards in shard_history.json next to this file
(per-user local state, never shipped) and flags when you land on a shard you already visited.
No network access, no secrets.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
HISTORY_FILE = HERE / "shard_history.json"
STATUSES = ("visited", "good", "avoid")
NOTE_MAX = 80
MAX_ENTRIES = 500
MAX_KEYS = 4000
LOCAL_SHARD = "local_shard"
CURRENT_SHARD_ID = ""   # live PU shard published for org relay SERVER beacons / interdictions


def publish_current(tracker) -> str:
    """Update CURRENT_SHARD_ID from a tracker (empty when in menu)."""
    global CURRENT_SHARD_ID
    CURRENT_SHARD_ID = tracker.current_id if (tracker is not None and tracker.in_pu) else ""
    return CURRENT_SHARD_ID

_TS_RE = re.compile(r"^<(?P<ts>\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?)Z?>")
_JOIN_RE = re.compile(r"<Join PU>.*?\bshard\[(?P<id>[^\]\s]+)\]", re.I)
_UPDATE_RE = re.compile(r"<Update Shard Id>\s*New Shard Id:\s*(?P<id>[A-Za-z0-9_.\-]+)", re.I)
_SEED_LOCAL_RE = re.compile(r"\bSeedShard\b.*\blocal_shard\b|\bshard\[local_shard\]|New Shard Id:\s*local_shard\b", re.I)
_HICCUP_RE = re.compile(r"Lost authority|Resetting action state", re.I)
_SHARD_ID_RE = re.compile(r"^(?:(?P<env>[a-z]+)_)?(?P<reg>[a-z]{2,4}\d[a-z]?)_(?P<build>\d+)(?:_(?P<num>\d+))?$", re.I)

REGION_RULES = (
    ("use1", "US-E"), ("use2", "US-E"), ("usw1", "US-W"), ("usw2", "US-W"),
    ("euc1", "EU"), ("euw1", "EU"), ("euw2", "EU"), ("euw3", "EU"), ("eun1", "EU"),
    ("apse1", "SEA"), ("apse2", "AUS"), ("apne1", "ASIA"), ("apne2", "ASIA"), ("aps1", "ASIA"),
)


def is_local_shard(shard_id) -> bool:
    s = str(shard_id or "").strip().lower()
    return (not s) or s == LOCAL_SHARD or s.startswith("local")


def region_of(code: str) -> str:
    c = str(code or "").lower()
    for pre, name in REGION_RULES:
        if c.startswith(pre):
            return name
    return c.upper()


def parse_shard_id(shard_id) -> dict:
    """'pub_use1b_13459838_120' -> {shard_id, region, region_code, build, number, short}."""
    sid = str(shard_id or "").strip().rstrip(".")
    out = {"shard_id": sid, "region": "", "region_code": "", "build": "", "number": "", "short": sid}
    m = _SHARD_ID_RE.match(sid)
    if m:
        out["region_code"] = m.group("reg").lower()
        out["region"] = region_of(m.group("reg"))
        out["build"] = m.group("build") or ""
        out["number"] = m.group("num") or ""
    else:
        parts = sid.split("_")
        for p in parts:
            if re.fullmatch(r"[a-z]{2,4}\d[a-z]?", p, re.I) and not out["region_code"]:
                out["region_code"] = p.lower()
                out["region"] = region_of(p)
        nums = [p for p in parts if p.isdigit()]
        if len(nums) >= 2:
            out["build"], out["number"] = nums[-2], nums[-1]
        elif nums:
            out["number"] = nums[-1]
    if out["region"]:
        out["short"] = f"{out['region']} #{out['number']}" if out["number"] else out["region"]
    return out


def line_ts(line: str, fallback: float) -> float:
    m = _TS_RE.match(line or "")
    if not m:
        return fallback
    s = m.group("ts")
    try:
        import calendar
        base = calendar.timegm(time.strptime(s[:19], "%Y-%m-%dT%H:%M:%S"))
        frac = float("0" + s[19:]) if len(s) > 19 else 0.0
        return base + frac
    except Exception:
        return fallback


def parse_shard_line(line: str) -> dict | None:
    """Classify a Game.log line: {'kind': 'join'|'update'|'menu'|'hiccup', 'shard_id': ...} or None."""
    if not line:
        return None
    if "<Join PU>" in line:
        m = _JOIN_RE.search(line)
        if m:
            sid = m.group("id")
            return {"kind": "menu" if is_local_shard(sid) else "join", "shard_id": sid}
    if "<Update Shard Id>" in line:
        m = _UPDATE_RE.search(line)
        if m:
            sid = m.group("id").rstrip(".")
            return {"kind": "menu" if is_local_shard(sid) else "update", "shard_id": sid}
    if "local_shard" in line and _SEED_LOCAL_RE.search(line):
        return {"kind": "menu", "shard_id": LOCAL_SHARD}
    if ("Lost authority" in line or "Resetting action state" in line) and _HICCUP_RE.search(line):
        return {"kind": "hiccup", "shard_id": ""}
    return None


def _clean_status(v) -> str:
    s = str(v or "").strip().lower()
    return s if s in STATUSES else ""


def _clean_note(v) -> str:
    return " ".join(str(v or "").split())[:NOTE_MAX]


# -- friendly shard names (GAME SERVER QUEUE dialog OCR: target_ocr/queue_shard.py) ---------
FRIENDLY_PENDING_TTL_S = 600.0     # a queued name is attached to the next join within ~10 minutes
FRIENDLY_JUST_JOINED_S = 180.0     # a name read shortly after <Join PU> still belongs to that shard
_queue_mod = None


def queue_ocr():
    """Load target_ocr/queue_shard.py by path (target_ocr.py is a module, so the directory next to it
    cannot be imported as a package). Returns the module or None."""
    global _queue_mod
    if _queue_mod is None:
        try:
            import importlib.util
            spec = importlib.util.spec_from_file_location(
                "apex_queue_shard", HERE / "target_ocr" / "queue_shard.py")
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            _queue_mod = mod
        except Exception:
            _queue_mod = False
    return _queue_mod or None


def clean_friendly_name(name) -> str:
    mod = queue_ocr()
    if mod is not None:
        try:
            return mod.normalize_friendly_name(name)
        except Exception:
            pass
    s = "_".join(str(name or "").strip().strip(".,:;\"").lower().replace("-", " ").split())
    if not re.fullmatch(r"[a-z][a-z0-9_]{2,63}", s):
        return ""
    if any(w in ("server", "servers", "the", "game", "queue", "star", "citizen", "services", "service")
           for w in s.split("_")):
        return ""
    return s


def parse_queue_friendly_name(text) -> str:
    """Friendly shard name from GAME SERVER QUEUE OCR text ('' when not present)."""
    mod = queue_ocr()
    if mod is not None:
        try:
            return mod.parse_queue_text(text)
        except Exception:
            pass
    m = re.search(r"Connecting\s+to\s+([^\.\r\n]{1,64})", str(text or ""), re.I)
    return clean_friendly_name(m.group(1)) if m else ""


def extract_queue_friendly_name(image) -> str:
    """Friendly shard name from a screenshot (path or PIL image) of the game monitor."""
    mod = queue_ocr()
    try:
        return mod.extract_friendly_name(image) if mod is not None else ""
    except Exception:
        return ""


class ShardTracker:
    """Personal shard state + checklist. Thread-safe; persists to shard_history.json."""

    def __init__(self, path=None, clock=time.time):
        self.path = Path(path) if path else HISTORY_FILE
        self.clock = clock
        self.lock = threading.RLock()
        self.entries: dict = {}
        self.current_id = ""
        self.in_pu = False
        self.session_started = 0.0
        self.repeat: dict | None = None
        self.ignore_before = 0.0          # checklist reset: older log lines are not re-imported
        self.keys: list = []              # applied log events, so restarts never double count
        self._keyset: set = set()
        self.version = 0
        self.log_found = False
        self._last_hiccup_ts = -1e18
        self.pending_friendly_name = ""
        self.pending_friendly_at = 0.0
        self.friendly_names: dict = {}     # shard_id -> friendly_name (persisted)
        self.load()

    # -- persistence -------------------------------------------------------
    def load(self):
        try:
            d = json.loads(self.path.read_text(encoding="utf-8-sig"))
        except Exception:
            return
        if not isinstance(d, dict):
            return
        for e in d.get("entries") or []:
            if isinstance(e, dict) and e.get("shard_id") and not is_local_shard(e.get("shard_id")):
                sid = str(e["shard_id"])
                info = parse_shard_id(sid)
                try:
                    self.entries[sid] = {
                        "shard_id": sid, "short": info["short"], "region": info["region"],
                        "build": str(e.get("build") or info["build"]),
                        "first_seen": float(e.get("first_seen") or 0), "last_seen": float(e.get("last_seen") or 0),
                        "prev_seen": float(e.get("prev_seen") or 0),
                        "visits": max(1, int(e.get("visits") or 1)), "hiccups": max(0, int(e.get("hiccups") or 0)),
                        "status": _clean_status(e.get("status")) or "visited", "note": _clean_note(e.get("note")),
                        "checked": bool(e.get("checked", True)),
                    }
                    fn = clean_friendly_name(e.get("friendly_name"))
                    if fn:
                        self.entries[sid]["friendly_name"] = fn
                except Exception:
                    continue
        cur = d.get("current") if isinstance(d.get("current"), dict) else {}
        self.current_id = str(cur.get("shard_id") or "")
        self.in_pu = bool(cur.get("in_pu")) and bool(self.current_id)
        try:
            self.session_started = float(cur.get("session_started") or 0)
            self.ignore_before = float(d.get("ignore_before") or 0)
        except Exception:
            pass
        self.repeat = cur.get("repeat") if isinstance(cur.get("repeat"), dict) else None
        self.keys = [str(k) for k in (d.get("keys") or [])][-MAX_KEYS:]
        self._keyset = set(self.keys)
        fns = d.get("friendly_names") if isinstance(d.get("friendly_names"), dict) else {}
        for sid, fn in fns.items():
            fn = clean_friendly_name(fn)
            if fn and not is_local_shard(sid):
                self.friendly_names[str(sid)] = fn
        for sid, e in self.entries.items():
            if e.get("friendly_name"):
                self.friendly_names[sid] = e["friendly_name"]
            elif sid in self.friendly_names:
                e["friendly_name"] = self.friendly_names[sid]

    def save(self) -> bool:
        try:
            data = {"version": 1, "entries": list(self.entries.values()),
                    "current": {"shard_id": self.current_id, "in_pu": self.in_pu,
                                "session_started": self.session_started, "repeat": self.repeat},
                    "ignore_before": self.ignore_before, "keys": self.keys[-MAX_KEYS:],
                    "friendly_names": dict(self.friendly_names)}
            tmp = self.path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
            os.replace(tmp, self.path)
            return True
        except Exception:
            return False

    def _changed(self):
        self.version += 1
        self.save()

    # -- Game.log ----------------------------------------------------------
    def feed_line(self, line: str, now: float | None = None) -> bool:
        """Feed one Game.log line. Returns True when shard state changed."""
        ev = parse_shard_line(line)
        if not ev:
            return False
        ts = line_ts(line, now if now is not None else self.clock())
        with self.lock:
            key = f"{ts:.3f}|{ev['kind']}|{ev['shard_id']}"
            if key in self._keyset:
                return False
            self._remember(key)
            record = not (ts < self.ignore_before)
            changed = self._apply(ev, ts, record=record)
            if not changed:
                self.save()          # remember the key even when nothing visible changed
            return changed

    def _remember(self, key):
        self.keys.append(key)
        self._keyset.add(key)
        if len(self.keys) > MAX_KEYS:
            for k in self.keys[:-MAX_KEYS]:
                self._keyset.discard(k)
            self.keys = self.keys[-MAX_KEYS:]

    def _apply(self, ev, ts, record=True) -> bool:
        kind = ev["kind"]
        if kind == "hiccup":
            # one hiccup can log both "Lost authority" and "Resetting action state": count it once
            if ts - self._last_hiccup_ts < 3.0 and ts >= self._last_hiccup_ts:
                return False
            self._last_hiccup_ts = ts
            if self.in_pu and self.current_id and record:
                e = self.entries.get(self.current_id)
                if e is not None:
                    e["hiccups"] += 1
                    self._changed()
                    return True
            return False
        if kind == "menu":
            if self.in_pu:
                self.in_pu = False
                self.repeat = None
                e = self.entries.get(self.current_id)
                if e is not None:
                    e["last_seen"] = max(e["last_seen"], ts)
                self._changed()
                return True
            return False
        sid = ev["shard_id"]
        if self.in_pu and self.current_id == sid:
            # same continuous session (Join PU + Update Shard Id pair)
            e = self.entries.get(sid)
            if e is not None and ts > e["last_seen"]:
                e["last_seen"] = ts
            if record and self._attach_pending(sid):
                self._changed()
                return True
            return False
        prev = self.entries.get(sid)
        repeat = None
        if record:
            if prev is None:
                info = parse_shard_id(sid)
                prev = {"shard_id": sid, "short": info["short"], "region": info["region"], "build": info["build"],
                        "first_seen": ts, "last_seen": ts, "prev_seen": 0.0, "visits": 1, "hiccups": 0,
                        "status": "visited", "note": "", "checked": True}
                if self.friendly_names.get(sid):
                    prev["friendly_name"] = self.friendly_names[sid]
                self.entries[sid] = prev
            else:
                prev_last = prev["last_seen"]
                prev["prev_seen"] = prev_last
                prev["visits"] += 1
                prev["last_seen"] = max(prev_last, ts)
                prev["checked"] = True
                repeat = {"shard_id": sid, "short": prev["short"], "visits": prev["visits"],
                          "status": prev["status"], "prev_seen": prev_last,
                          "level": "avoid" if prev["status"] == "avoid" else "repeat"}
            if len(self.entries) > MAX_ENTRIES:
                old = sorted(self.entries.items(), key=lambda kv: kv[1]["last_seen"])
                for k, _ in old[:len(self.entries) - MAX_ENTRIES]:
                    if k != sid:
                        self.entries.pop(k, None)
        self.current_id = sid
        self.in_pu = True
        self.session_started = ts
        self.repeat = repeat
        if record:
            self._attach_pending(sid)
        elif sid in self.entries and self.friendly_names.get(sid):
            self.entries[sid]["friendly_name"] = self.friendly_names[sid]
        self._changed()
        return True

    # -- friendly shard names ----------------------------------------------
    def _pending_fresh(self) -> bool:
        return bool(self.pending_friendly_name) and \
            (self.clock() - self.pending_friendly_at) <= FRIENDLY_PENDING_TTL_S

    @staticmethod
    def _friendly_is_upgrade(old, new) -> bool:
        """A stored one-word name ('splendi', 'honorable') is a truncated read; a new read for the same
        shard that has '_' (word_word) or is longer is the fuller name and may replace it."""
        old, new = str(old or ""), str(new or "")
        if not old or not new or old == new or "_" in old:
            return False
        return "_" in new or len(new) > len(old)

    @staticmethod
    def _friendly_is_downgrade(old, new) -> bool:
        """True when `new` is a one-word (truncated) read and `old` is already a full word_word name."""
        old, new = str(old or ""), str(new or "")
        return bool(old) and bool(new) and "_" in old and "_" not in new

    def _set_entry_friendly(self, sid, name) -> bool:
        e = self.entries.get(sid)
        if e is None:
            return False
        if e.get("friendly_name") == name:
            self.friendly_names[sid] = name
            return False
        e["friendly_name"] = name
        self.friendly_names[sid] = name
        return True

    def _attach_pending(self, sid) -> bool:
        """Attach a recent pending friendly name to shard sid (caller holds the lock)."""
        if not self.pending_friendly_name:
            return False
        if not self._pending_fresh():
            self.pending_friendly_name = ""
            return False
        if sid not in self.entries:
            return False
        name = self.pending_friendly_name
        self.pending_friendly_name = ""
        self.pending_friendly_at = 0.0
        old = self.entries[sid].get("friendly_name") or self.friendly_names.get(sid) or ""
        if self._friendly_is_downgrade(old, name):
            return False          # keep the full stored name over a truncated one-word read
        self._set_entry_friendly(sid, name)
        return True

    def set_friendly_name(self, name: str) -> dict:
        """Record a friendly shard name read from the GAME SERVER QUEUE dialog.

        Kept as pending (~10 min) for the next <Join PU> / <Update Shard Id>. If a PU shard is live and
        has no friendly name yet (or was joined in the last few minutes), it is attached right away."""
        fn = clean_friendly_name(name)
        if not fn:
            return {"ok": False, "error": "Invalid friendly shard name"}
        with self.lock:
            now = self.clock()
            if self.in_pu and self.current_id and self.current_id in self.entries:
                e = self.entries[self.current_id]
                old = e.get("friendly_name") or ""
                recent = bool(self.session_started) and 0 <= now - self.session_started <= FRIENDLY_JUST_JOINED_S
                upgrade = self._friendly_is_upgrade(old, fn)
                if not old or upgrade or (recent and not self._friendly_is_downgrade(old, fn)):
                    changed = self._set_entry_friendly(self.current_id, fn)
                    self.pending_friendly_name = ""
                    self.pending_friendly_at = 0.0
                    if changed:
                        self._changed()
                    return {"ok": True, "friendly_name": fn, "attached": self.current_id, "changed": changed}
            if self.pending_friendly_name == fn and self._pending_fresh():
                self.pending_friendly_at = now
                return {"ok": True, "friendly_name": fn, "attached": "", "changed": False}
            self.pending_friendly_name = fn
            self.pending_friendly_at = now
            self.version += 1          # pending name is shown while in the menu (not persisted)
            return {"ok": True, "friendly_name": fn, "attached": "", "changed": True}

    def friendly_name_of(self, shard_id) -> str:
        sid = str(shard_id or "")
        e = self.entries.get(sid) or {}
        return e.get("friendly_name") or self.friendly_names.get(sid) or ""

    def needs_friendly_name(self) -> bool:
        """True when the queue dialog is worth reading: in menu / loading, or live shard unnamed."""
        with self.lock:
            if not self.in_pu:
                return True
            fn = self.friendly_name_of(self.current_id)
            # a one-word stored name is probably truncated: keep reading so a full word_word read can upgrade it
            return not fn or "_" not in fn

    # -- actions -----------------------------------------------------------
    def tag(self, shard_id, status=None, note=None, checked=None) -> dict:
        sid = str(shard_id or "").strip()
        with self.lock:
            e = self.entries.get(sid)
            if e is None:
                return {"ok": False, "error": "Unknown shard"}
            if status is not None:
                st = _clean_status(status)
                if not st:
                    return {"ok": False, "error": "Status must be visited, good or avoid"}
                e["status"] = st
                if self.repeat and self.repeat.get("shard_id") == sid:
                    self.repeat["status"] = st
                    self.repeat["level"] = "avoid" if st == "avoid" else "repeat"
            if note is not None:
                e["note"] = _clean_note(note)
            if checked is not None:
                e["checked"] = bool(checked)
            self._changed()
            return {"ok": True, "entry": dict(e)}

    def clear(self, shard_id=None) -> dict:
        with self.lock:
            if shard_id:
                sid = str(shard_id).strip()
                if self.entries.pop(sid, None) is None:
                    return {"ok": False, "error": "Unknown shard"}
                if self.repeat and self.repeat.get("shard_id") == sid:
                    self.repeat = None
            else:
                self.entries.clear()
                self.repeat = None
                self.ignore_before = max(self.ignore_before, self.clock())
                if self.in_pu and self.current_id:
                    info = parse_shard_id(self.current_id)
                    t = self.session_started or self.clock()
                    self.entries[self.current_id] = {
                        "shard_id": self.current_id, "short": info["short"], "region": info["region"],
                        "build": info["build"], "first_seen": t, "last_seen": self.clock(), "prev_seen": 0.0,
                        "visits": 1, "hiccups": 0, "status": "visited", "note": "", "checked": True}
                    if self.friendly_names.get(self.current_id):
                        self.entries[self.current_id]["friendly_name"] = self.friendly_names[self.current_id]
            self._changed()
            return {"ok": True}

    # -- views -------------------------------------------------------------
    def current(self, now: float | None = None) -> dict | None:
        if not self.current_id:
            return None
        info = parse_shard_id(self.current_id)
        e = self.entries.get(self.current_id) or {}
        return {"shard_id": self.current_id, "short": info["short"], "region": info["region"],
                "build": e.get("build") or info["build"], "number": info["number"],
                "in_pu": self.in_pu, "state": "pu" if self.in_pu else "menu",
                "session_started": self.session_started,
                "visits": int(e.get("visits") or 0), "hiccups": int(e.get("hiccups") or 0),
                "status": e.get("status") or "visited", "note": e.get("note") or "",
                "first_seen": e.get("first_seen"), "last_seen": e.get("last_seen"),
                "in_checklist": bool(e), "friendly_name": self.friendly_name_of(self.current_id)}

    def repeat_warning(self, now: float | None = None) -> dict | None:
        if not (self.in_pu and self.repeat and self.repeat.get("shard_id") == self.current_id):
            return None
        now = now if now is not None else self.clock()
        r = dict(self.repeat)
        e = self.entries.get(self.current_id) or {}
        r["status"] = e.get("status") or r.get("status") or "visited"
        r["level"] = "avoid" if r["status"] == "avoid" else "repeat"
        r["visits"] = int(e.get("visits") or r.get("visits") or 2)
        r["prev_seen_ago_s"] = max(0.0, now - float(r.get("prev_seen") or now))
        r["repeat_warning"] = True
        return r

    def history(self) -> list:
        rows = sorted(self.entries.values(), key=lambda e: e["last_seen"], reverse=True)
        out = []
        for e in rows:
            d = dict(e)
            d["friendly_name"] = e.get("friendly_name") or self.friendly_names.get(e["shard_id"]) or ""
            d["current"] = bool(self.in_pu and e["shard_id"] == self.current_id)
            out.append(d)
        return out

    def snapshot(self, now: float | None = None) -> dict:
        with self.lock:
            now = now if now is not None else self.clock()
            pend = self.pending_friendly_name if self._pending_fresh() else ""
            return {"ok": True, "current": self.current(now), "repeat_warning": self.repeat_warning(now),
                    "history": self.history(), "version": self.version, "log_found": self.log_found,
                    "now": now, "pending_friendly_name": pend}

    get_state = snapshot


def demo_snapshot(now: float | None = None) -> dict:
    """Sample SHARDS view data for previews (never written to disk)."""
    now = now if now is not None else time.time()
    rows = [
        ("pub_use1b_13459838_120", 2, 3, "avoid", "griefers at Seraphim", 0.1),
        ("pub_use1b_13459838_087", 1, 0, "good", "quiet, good mining", 1.2),
        ("pub_usw2_13459838_041", 1, 1, "visited", "", 2.0),
        ("pub_euc1_13459838_203", 3, 0, "visited", "", 3.5),
        ("pub_apse2_13459838_012", 1, 0, "good", "", 20.0),
        ("pub_apne1_13459838_066", 1, 2, "visited", "", 26.0),
    ]
    demo_names = {"pub_use1b_13459838_120": "resourceful_administration", "pub_use1b_13459838_087": "quiet_prospect",
                  "pub_euc1_13459838_203": "stalwart_endeavor"}
    hist = []
    for sid, visits, hic, st, note, hrs in rows:
        info = parse_shard_id(sid)
        last = now - hrs * 3600
        hist.append({"shard_id": sid, "short": info["short"], "region": info["region"], "build": info["build"],
                     "first_seen": last - 1800, "last_seen": last, "prev_seen": last - 7200 if visits > 1 else 0,
                     "visits": visits, "hiccups": hic, "status": st, "note": note, "checked": True,
                     "current": sid.endswith("_120"), "friendly_name": demo_names.get(sid, "")})
    cur_info = parse_shard_id(rows[0][0])
    return {"ok": True, "demo": True, "now": now, "version": 1, "log_found": True,
            "current": {"shard_id": rows[0][0], "short": cur_info["short"], "region": "US-E", "build": "13459838",
                        "number": "120", "in_pu": True, "state": "pu", "session_started": now - 600,
                        "visits": 2, "hiccups": 3, "status": "avoid", "note": "griefers at Seraphim",
                        "in_checklist": True, "friendly_name": "resourceful_administration"},
            "repeat_warning": {"shard_id": rows[0][0], "short": "US-E #120", "visits": 2, "status": "avoid",
                               "level": "avoid", "prev_seen": now - 1500, "prev_seen_ago_s": 1500,
                               "repeat_warning": True},
            "history": hist,
            "org_shards": {"ok": True, "connected": True, "mode": "demo", "shards": [
                {"shard_id": "pub_use1b_13459838_087", "short": "US-E #087", "region": "US-E", "count": 2,
                 "friendly_name": "quiet_prospect",
                 "members": [{"callsign": "Maya", "ship": "Cutlass Red", "location": {"text": "Crusader"}},
                             {"callsign": "Rex", "ship": "Prospector", "location": {"text": "Lyria"}}]},
                {"shard_id": "pub_euc1_13459838_203", "short": "EU #203", "region": "EU", "count": 1,
                 "members": [{"callsign": "Kestrel", "ship": "Corsair", "location": {"text": "Pyro - Ruin"}}]},
                {"shard_id": "pub_usw2_13459838_155", "short": "US-W #155", "region": "US-W", "count": 1,
                 "members": [{"callsign": "Vega", "ship": "C2 Hercules", "location": {"text": "microTech"}}]},
            ]}}
