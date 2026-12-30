"""Read-only Star Citizen Game.log combat / kill-feed watcher for Apex Dash.

Tails <channel>/Game.log (LIVE, PTU, EPTU, ...) strictly read-only - the same file other companion apps read -
and turns <Actor Death> and <Vehicle Destruction> lines into a small combat feed:
who killed the pilot (and with what), who the pilot killed, ship soft-deaths / destructions.

Stdlib only. Never writes to the game folder. Handles a missing file, permission errors and the
truncation / rotation Star Citizen does when it restarts (Game.log is recreated each launch).
"""
from __future__ import annotations

import calendar
import os
import re
import threading
import time
from collections import deque
from pathlib import Path

POLL_S = 0.5
STARTUP_SCAN_BYTES = 128 * 1024
SHARD_SCAN_MAX_BYTES = 64 * 1024 * 1024   # shard backfill reads the whole Game.log (capped)
MAX_EVENTS = 25
RECENT_WINDOW_S = 600.0
CHANNELS = ("LIVE", "PTU", "EPTU", "HOTFIX", "TECH-PREVIEW")

_TS_RE = re.compile(r"^<(?P<ts>\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?)Z?>")
_ID = r"(?:\s*\[\d+\])?"
_ACTOR_RE = re.compile(
    r"<Actor Death>.*?CActor::Kill:\s*'(?P<victim>[^']*)'" + _ID +
    r"(?:\s+in zone\s+'(?P<zone>[^']*)')?" +
    r"\s+killed by\s+'(?P<killer>[^']*)'" + _ID +
    r"(?:\s+using\s+'(?P<weapon>[^']*)')?" +
    r"(?:.*?with damage type\s+'(?P<dtype>[^']*)')?", re.I)
_VEH_RE = re.compile(
    r"<Vehicle Destruction>.*?Vehicle\s+'(?P<veh>[^']*)'" + _ID +
    r"(?:\s+in zone\s+'(?P<zone>[^']*)')?" +
    r"(?P<rest>.*)$", re.I)
_VEH_DRIVER_RE = re.compile(r"(?:driven by|driver|pilot)\s*(?:\[?\d*\]?\s*)?'(?P<drv>[^']*)'", re.I)
_VEH_CAUSE_RE = re.compile(r"(?:caused by|destroyed by|killed by)\s+'(?P<who>[^']*)'" + _ID +
                           r"(?:\s+(?:with|using)\s+'(?P<weapon>[^']*)')?", re.I)
_VEH_LEVEL_RE = re.compile(r"destroy level(?:\s+from)?\s+(?P<a>\d)\s*(?:->|to)\s*(?P<b>\d)", re.I)
_VEH_DMG_RE = re.compile(r"damage type\s+'(?P<dtype>[^']*)'", re.I)
# SC 5.0 LIVE format: <Vehicle Destroyed> Vehicle '...' [id] class 'DRAK_Golem_OX' (owner player [758945162700], driver [0]) destroyed: reason [Combat] level [0] -> [2] ... killer 'LucidvBlue' [204710981037]
_VEH50_RE = re.compile(
    r"<Vehicle Destroyed>.*?Vehicle\s+'(?P<veh>[^']+)'.*?class\s+'(?P<vclass>[^']+)'.*?"
    r"owner\s+player\s+\[(?P<owner>\d+)\].*?driver\s+\[(?P<driver>\d+)\].*?"
    r"reason\s+\[(?P<reason>[^\]]+)\].*?level\s+\[(?P<a>\d)\]\s*->\s*\[(?P<b>\d)\].*?"
    r"killer\s+'(?P<killer>[^']*)'\s*(?:\[(?P<kgeid>\d+)\])?",
    re.I,
)
_GEID_RES = (
    re.compile(r"\bplayerGEID=(?P<g>\d{6,})"),
    re.compile(r"for\s+'(?P<n>[A-Za-z0-9_\-]{2,40})'\s*\[(?P<g>\d{6,})\]"),
    re.compile(r"User\[(?P<n>[A-Za-z0-9_\-]{2,40}),\s*(?P<g>\d{6,})\]"),
)
_LOGIN_RES = (
    re.compile(r"AccountLoginCharacterStatus_Character\b.*?\bname\s+(?P<n>[^\s\]]+)", re.I),
    re.compile(r"\bPlayerName[=: ]+'?(?P<n>[A-Za-z0-9_\-]{2,40})'?", re.I),
    re.compile(r"<Login sacerdos|<Legacy login response>.*?Handle\[(?P<n>[^\]]+)\]", re.I),
)

_INJURY_RE = re.compile(
    r'Added notification "(?P<sev>Minor|Moderate|Major|Severe)\s+Injury Detected\s*-\s*(?P<part>[^-"]+?)'
    r'\s*-\s*Tier\s*(?P<tier>\d+)\s+Treatment Required',
    re.I,
)
_INCAP_RE = re.compile(
    r'Added notification "Standby,\s*Local Emergency Services Are En Route',
    re.I,
)
_TAG_STRIP_RE = re.compile(r"<[^>]+>")
# Quantum interdiction / dampening / interruption HUD banners (SHUDEvent_OnNotification)
_INTERDICT_RE = re.compile(
    r"quantum\s+(?:interdict\w*|dampen\w*|drive\s+jam\w*|travel\s+interrupt\w*|snare)|interdicted|quantum\s+blocked",
    re.I,
)
_NOTIF_TEXT_RE = re.compile(r'Added notification "(?P<t>[^"]*)"', re.I)
INTERDICT_DEBOUNCE_S = 5.0
_CONTRACT_ACC_RE = re.compile(r'Added notification "Contract Accepted:\s*(?P<t>[^"]+)"', re.I)
_CONTRACT_OBJ_RE = re.compile(r'Added notification "New Objective:\s*(?P<o>[^"]+)"', re.I)
_CONTRACT_END_RE = re.compile(r'Added notification "Contract (?:Completed|Failed|Abandoned|Withdrawn|Cancelled)\b', re.I)

# Monitored-space Stanton Press-Charges / Crime HUD notifications
_CRIME_RES = (
    re.compile(r'Added notification "[^"]*?(?P<killer>[A-Za-z0-9_\-]{3,40})\s+has committed (?:a crime|(?P<crime>[^:"\[\]]+))\s+against you(?:\s*[:\-]\s*(?P<crime2>[^"\[\]]+))?', re.I),
    re.compile(r'Added notification "[^"]*?(?:killed|incapacitated|murdered|attacked)\s+by\s+(?P<killer>[A-Za-z0-9_\-]{3,40})', re.I),
    re.compile(r'Added notification "[^"]*?press charges\s+(?:against|on)\s+(?P<killer>[A-Za-z0-9_\-]{3,40})', re.I),
    re.compile(r'Added notification "[^"]*?(?P<crime>Homicide|Murder|Aggravated Assault|Assault|Destruction of Vehicle)[^"]*?\bby\s+(?P<killer>[A-Za-z0-9_\-]{3,40})', re.I),
)

_NPC_PREFIX_RE = re.compile(
    r"^(?:PU_|NPC_|AINPC|AIModule_|AI_|Kopion|Vanduul_|Xenothreat|NineTails_|Ninetails|NPC)", re.I)
_ENTITY_SUFFIX_RE = re.compile(r"_\d{5,}$")
_NON_PLAYER = {"", "unknown", "null", "none", "invalid", "n/a"}


def is_npc_name(name) -> bool:
    """True for Star Citizen NPC / AI / creature entity names; False for clean player handles."""
    n = str(name or "").strip()
    if n.lower() in _NON_PLAYER:
        return True
    if _NPC_PREFIX_RE.search(n):
        return True
    if _ENTITY_SUFFIX_RE.search(n):
        return True
    return False


_SIZE_WORDS = {"s1": "S1", "s2": "S2", "s3": "S3", "s4": "S4", "s5": "S5", "s6": "S6"}


def clean_weapon_name(raw) -> str:
    """'KLWE_LaserRepeater_S3_987654' -> 'KLWE LaserRepeater S3'. Collision / unknown stay readable."""
    w = str(raw or "").strip()
    if not w:
        return ""
    w = re.sub(r"\s*\[Class.*$", "", w).strip()
    w = _ENTITY_SUFFIX_RE.sub("", w)
    if w.lower() in ("unknown", "none", "null"):
        return ""
    parts = [p for p in w.split("_") if p]
    out = []
    for p in parts:
        out.append(_SIZE_WORDS.get(p.lower(), p))
    return " ".join(out).strip()


def display_name(name) -> str:
    """Readable handle: players unchanged; NPC entity names lose PU_/NPC_ prefixes and trailing entity ids."""
    n = str(name or "").strip()
    if not n or not is_npc_name(n):
        return n
    n = _ENTITY_SUFFIX_RE.sub("", n)
    n = re.sub(r"^(?:PU_Human_|PU_|NPC_|AIModule_|AINPC_)", "", n, flags=re.I)
    n = re.sub(r"_(?:Male|Female)_?", "_", n)
    return n.replace("_", " ").strip() or str(name)


def clean_vehicle_name(raw) -> str:
    v = _ENTITY_SUFFIX_RE.sub("", str(raw or "").strip())
    return v.replace("_", " ").strip()


def _ts_unix(line: str, fallback: float) -> float:
    m = _TS_RE.match(line)
    if not m:
        return fallback
    s = m.group("ts")
    try:
        base = calendar.timegm(time.strptime(s[:19], "%Y-%m-%dT%H:%M:%S"))
        frac = float("0" + s[19:]) if len(s) > 19 else 0.0
        return base + frac
    except Exception:
        return fallback


def _same(a, b) -> bool:
    return bool(a) and bool(b) and str(a).strip().lower() == str(b).strip().lower()


class GameLogWatcher:
    """Background read-only tail of Game.log with a combat ring buffer."""

    def __init__(self, ptu_dir=None, player_name: str = "", poll_s: float = POLL_S, on_change=None,
                 clock=time.time):
        self.ptu_dir = ptu_dir
        self.candidates = self._candidate_dirs(ptu_dir)
        self._rediscover_s = 10.0          # while no Game.log is found, look for the game folder again every 10 s
        self._last_discover = time.monotonic()
        self._settings_seen = self._settings_stamp()
        self.player_name = str(player_name or "").strip()
        self._player_from_telemetry = bool(self.player_name)
        self.poll_s = float(poll_s)
        self.on_change = on_change
        self.clock = clock
        self.lock = threading.RLock()
        self.events: deque = deque(maxlen=MAX_EVENTS)       # newest first
        self.stats = {"kills_pvp": 0, "kills_npc": 0, "deaths": 0, "ships_destroyed": 0}
        self.log_found = False
        self.path: Path | None = None
        self._fh = None
        self._ident = None
        self._buf = b""
        self._io = threading.RLock()                             # serializes poll() vs. manual force_refresh()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._seq = 0
        self._cleared_before = 0.0
        self.demo_events: list | None = None                # demo mode override
        self.death_location: dict | None = None
        self.active_contract: dict | None = None
        self.player_geid: str = ""             # where the local player last died / lost the ship
        self.location_fn = None                             # bridge hook: () -> {body, scar, lat, lon, nearest_poi}
        self._tele_prev: dict = {}                          # telemetry combat detector baselines
        self._tele_last: dict = {}                          # debounce timestamps per telemetry kind
        self.interdicted: dict | None = None                # last quantum interdiction / dampening notice
        self._last_interdict_ev = -1e18
        self.mission_marker: dict | None = None              # latest SC 5.0 mission objective marker (ZonePos)
        self._hot: deque = deque(maxlen=200)                 # (ts, killer, ship) PvP combat kills in the grid
        self.session_start = self.clock()
        self.uec_start: float | None = None
        self.uec_now: float | None = None
        self.contracts_done = 0
        self.blueprints: deque = deque(maxlen=SESSION_BP_MAX)
        self.rep_events: deque = deque(maxlen=SESSION_REP_MAX)
        self._sess_seen: dict = {}
        # Shard tracker (shard_tracker.py): every Game.log line is offered to it; startup scans the whole file.
        self.shard_tracker = None
        self._shard_scan_pending = True
        try:
            import shard_tracker as _stm
            self.shard_tracker = _stm.ShardTracker()
        except Exception:
            self.shard_tracker = None

    # -- discovery ---------------------------------------------------------
    @staticmethod
    def _candidate_dirs(ptu_dir) -> list[Path]:
        out: list[Path] = []
        manual = None
        try:
            import scpaths
            manual = scpaths.manual_dir()
        except Exception:
            pass
        if ptu_dir and not manual:
            d = Path(str(ptu_dir))
            if d.name.lower() == "bin64":
                d = d.parent
            out.append(d)
            base = d.parent
            for ch in CHANNELS:
                c = base / ch
                if c not in out:
                    out.append(c)
        try:   # manual folder, running game, saved folder, RSI Launcher libraries, drive scan
            import scpaths
            found = scpaths.discover_channel_dirs(str(ptu_dir) if ptu_dir else scpaths.read_saved_dir())
            if manual:
                out = [d for d, _ in found]      # manual choice overrides everything else
            else:
                for d, _how in found:
                    if d not in out:
                        out.append(d)
        except Exception:
            pass
        return out

    def _settings_stamp(self):
        try:
            import scpaths
            f = scpaths.HERE / "launcher.json"
            return f.stat().st_mtime if f.exists() else 0
        except Exception:
            return 0

    def _manual(self) -> bool:
        try:
            import scpaths
            return bool(scpaths.manual_dir())
        except Exception:
            return False

    def _running_log(self) -> Path | None:
        try:
            import scpaths
            d = scpaths.channel_dir_of_exe(scpaths.running_exe_path())
            if d is not None and (d / "Game.log").is_file():
                return d / "Game.log"
        except Exception:
            pass
        return None

    def find_log(self) -> Path | None:
        best, best_m = None, -1.0
        for d in self.candidates:
            p = d / "Game.log"
            try:
                m = p.stat().st_mtime
            except OSError:
                continue
            if m > best_m:
                best, best_m = p, m
        return best

    # -- lifecycle ---------------------------------------------------------
    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="gamelog-watch", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        self._close()

    def _run(self):
        while not self._stop.is_set():
            try:
                changed = self.poll()
                if changed and self.on_change:
                    try:
                        self.on_change(self.snapshot())
                    except Exception:
                        pass
            except Exception:
                pass
            self._stop.wait(self.poll_s)

    def _close(self):
        try:
            if self._fh:
                self._fh.close()
        except Exception:
            pass
        self._fh = None

    # -- reading -----------------------------------------------------------
    def poll(self) -> bool:
        """Read whatever is new. Returns True if new combat events were added."""
        with self._io:
            return self._poll_locked()

    def _live_size(self, fallback: int) -> int:
        """Real current size of the open Game.log handle (fresh even when NTFS directory metadata lags)."""
        fh = self._fh
        if fh is None:
            return fallback
        try:
            return os.fstat(fh.fileno()).st_size
        except (OSError, ValueError, AttributeError):
            pass
        try:
            pos = fh.tell()
            end = fh.seek(0, os.SEEK_END)
            fh.seek(pos)
            return end
        except (OSError, ValueError):
            return fallback

    def force_refresh(self) -> dict:
        """Manual SYNC: read Game.log right now and return the current combat snapshot."""
        try:
            changed = self.poll()
        except Exception:
            changed = False
        snap = self.snapshot()
        if changed and self.on_change:
            try:
                self.on_change(snap)
            except Exception:
                pass
        return snap

    def _poll_locked(self) -> bool:
        if not (self.path and self.path.exists()) and time.monotonic() - self._last_discover >= self._rediscover_s:
            # the game may have been started after the Dash, or installed somewhere unusual
            self._last_discover = time.monotonic()
            self.candidates = self._candidate_dirs(self.ptu_dir)
        p = self.path if (self.path and self.path.exists()) else self.find_log()
        stamp = self._settings_stamp()
        if stamp != self._settings_seen:
            self._settings_seen = stamp
            self.candidates = self._candidate_dirs(self.ptu_dir)
            if self.path is not None and self.path.parent not in self.candidates:
                self._close()
                self.path = None
                p = self.find_log()
        run = None if self._manual() else self._running_log()
        if run is not None and (p is None or run != p):
            p = run                      # prefer the channel of the game that is running now
            self._close()
        if p is None:
            with self.lock:
                self.log_found = False
            self._close()
            self.path = None
            return False
        try:
            st = p.stat()
        except OSError:
            with self.lock:
                self.log_found = False
            return False
        ident = (str(p), getattr(st, "st_ino", 0), getattr(st, "st_ctime", 0) if os.name == "nt" else 0)
        lines: list[str] = []
        try:
            if self._fh is None or p != self.path or ident != self._ident:
                # first open (startup scan of last ~128 KB) or the file was replaced
                self._close()
                self._fh = open(p, "rb", buffering=0)      # unbuffered: always read straight from the OS handle
                self.path, self._ident = p, ident
                self._shard_scan_pending = True
                start = max(0, self._live_size(st.st_size) - STARTUP_SCAN_BYTES)
                self._fh.seek(start)
                data = self._fh.read()
                if start > 0:
                    nl = data.find(b"\n")
                    data = data[nl + 1:] if nl >= 0 else b""
                self._buf = b""
                lines = self._split(data)
            else:
                pos = self._fh.tell()
                # Windows NTFS: p.stat().st_size can be stale while StarCitizen.exe holds Game.log open,
                # so ask the open handle for the real live size instead.
                if self._live_size(st.st_size) < pos:
                    # truncated / rewritten in place (SC restart)
                    self._shard_scan_pending = True
                    self._fh.seek(0)
                    self._buf = b""
                data = self._fh.read()
                lines = self._split(data)
        except (OSError, PermissionError):
            with self.lock:
                self.log_found = False
            self._close()
            return False
        with self.lock:
            self.log_found = True
        if self._shard_scan_pending and self.shard_tracker is not None:
            # Startup backfill: the tail scan only covers the last ~128 KB, but the shard join can be much
            # earlier in Game.log when Dash starts after Star Citizen is already in the PU.
            self._shard_scan_pending = False
            self._shard_backfill(p)
        added = False
        for ln in lines:
            if self.feed_line(ln):
                added = True
        return added

    def _shard_backfill(self, p) -> None:
        """Scan the whole Game.log (separate read-only handle) for shard lines, oldest first."""
        st = self.shard_tracker
        if st is None:
            return
        try:
            with open(p, "rb") as fh:
                data = fh.read(SHARD_SCAN_MAX_BYTES)
        except (OSError, PermissionError):
            return
        st.log_found = True
        for raw in data.splitlines():
            ln = raw.decode("utf-8", "replace")
            if "shard" in ln or "Shard" in ln or "authority" in ln or "Resetting action state" in ln:
                try:
                    st.feed_line(ln, self.clock())
                except Exception:
                    pass

    def _split(self, data: bytes) -> list[str]:
        buf = self._buf + data
        parts = buf.split(b"\n")
        self._buf = parts.pop() if parts else b""
        return [x.decode("utf-8", "replace").rstrip("\r") for x in parts]

    # -- parsing -----------------------------------------------------------
    def set_player_name(self, name) -> None:
        n = str(name or "").strip()
        if n and n != self.player_name:
            with self.lock:
                self.player_name = n
                self._player_from_telemetry = True
                self._reclassify()

    def feed_line(self, line: str) -> bool:
        st = self.shard_tracker
        if st is not None and ("shard" in line or "Shard" in line or "authority" in line
                               or "Resetting action state" in line):
            try:
                st.feed_line(line, self.clock())
            except Exception:
                pass
        if "AccountLoginCharacterStatus" in line or "PlayerName" in line or "Legacy login response" in line:
            for rx in _LOGIN_RES:
                m = rx.search(line)
                if m and m.groupdict().get("n"):
                    if not self._player_from_telemetry:
                        with self.lock:
                            if m.group("n") != self.player_name:
                                self.player_name = m.group("n")
                                self._reclassify()
                    break
        if not self.player_geid and ("playerGEID=" in line or "User[" in line or "for '" in line):
            for grx in _GEID_RES:
                gm = grx.search(line)
                if gm and gm.groupdict().get("g"):
                    gn = (gm.groupdict().get("n") or "").strip()
                    if not gn or not self.player_name or gn.lower() == self.player_name.lower():
                        self.player_geid = gm.group("g")
                        if gn and not self.player_name and not self._player_from_telemetry:
                            self.player_name = gn
                        break
        if "AddToPlayerDataBank" in line or "CreateMarker" in line:
            mm = parse_mission_marker(line, self.clock())
            if mm:
                with self.lock:
                    self.mission_marker = mm
                return True
            return False
        if "<Actor Death>" in line:
            ev = self.parse_actor_death(line)
        elif "<Vehicle Destroyed>" in line:
            ev = self.parse_vehicle_destroyed_50(line)
        elif "<Vehicle Destruction>" in line:
            ev = self.parse_vehicle_destruction(line)
        elif "<SHUDEvent_OnNotification>" in line:
            self._observe_contract_notification(line)
            self._observe_session_notification(line)
            ev = self.parse_hud_notification(line)
        else:
            return False
        if ev:
            self._note_hot(ev)
        if not ev:
            return False
        with self.lock:
            if ev["ts_unix"] <= self._cleared_before:
                return False
            self._seq += 1
            ev["id"] = self._seq
            self.events.appendleft(ev)
            self._count(ev, +1)
            self._note_death(ev)
        return True

    # -- death location snapshot -----------------------------------------
    def _note_death(self, ev: dict) -> None:
        """Snapshot the local player's location at the instant of a death / ship loss (caller holds lock)."""
        if ev.get("kind") not in ("death", "ship_loss"):
            return
        loc = {}
        if callable(self.location_fn):
            try:
                loc = dict(self.location_fn() or {})
            except Exception:
                loc = {}
        loc["zone"] = ev.get("zone") or ""
        loc["kind"] = ev.get("kind")
        loc["ts_unix"] = float(ev.get("ts_unix") or self.clock())
        self.death_location = loc

    def _observe_contract_notification(self, line: str) -> None:
        """Fallback contract/objective tracker from SC 5.0 SHUDEvent_OnNotification when telemetry omits details."""
        if _CONTRACT_END_RE.search(line):
            with self.lock:
                self.active_contract = None
            return
        m = _CONTRACT_ACC_RE.search(line)
        if m:
            title = _TAG_STRIP_RE.sub("", m.group("t")).strip(" :-	")
            if title:
                with self.lock:
                    self.active_contract = {"title": title, "objective": ""}
            return
        m = _CONTRACT_OBJ_RE.search(line)
        if m:
            obj = _TAG_STRIP_RE.sub("", m.group("o")).strip(" :-	")
            if obj:
                with self.lock:
                    cur = dict(self.active_contract or {"title": "", "objective": ""})
                    cur["objective"] = obj
                    self.active_contract = cur

    def get_active_contract(self) -> dict | None:
        with self.lock:
            return dict(self.active_contract) if self.active_contract else None

    def parse_hud_notification(self, line: str) -> dict | None:
        """Parse Star Citizen 5.0 SHUDEvent_OnNotification injury, incapacitation and interdiction lines."""
        ts = _ts_unix(line, self.clock())
        nm = _NOTIF_TEXT_RE.search(line)
        if nm and _INTERDICT_RE.search(_TAG_STRIP_RE.sub("", nm.group("t"))):
            clean_text = _TAG_STRIP_RE.sub("", nm.group("t")).strip(" :")
            with self.lock:
                prev = self.interdicted
                if not prev or ts >= float(prev.get("ts_unix") or 0):
                    self.interdicted = {"ts_unix": ts, "text": clean_text}
                if abs(ts - self._last_interdict_ev) < INTERDICT_DEBOUNCE_S:
                    return None
                self._last_interdict_ev = ts
            summary = f"INTERDICTED · {clean_text}"
            return {
                "kind": "interdicted", "type": "notification", "ts_unix": ts, "victim": self.player_name or "",
                "killer": "", "weapon": "", "damage_type": "interdiction", "zone": "",
                "is_npc": False, "other": summary, "other_display": summary, "summary": summary,
            }
        m = _INJURY_RE.search(line)
        if m:
            sev = m.group("sev").strip().title()
            part = m.group("part").strip()
            tier = m.group("tier").strip()
            summary = f"{part} · Tier {tier} Injury ({sev})"
            return {
                "kind": "injury", "ts_unix": ts, "victim": self.player_name or "",
                "killer": "", "weapon": "", "damage_type": "injury", "zone": "",
                "is_npc": False, "other": summary, "other_display": summary, "summary": summary,
            }
        if _INCAP_RE.search(line):
            with self.lock:
                recent_death = any(
                    e.get("kind") == "death" and abs(ts - float(e.get("ts_unix") or 0)) < 15.0
                    for e in list(self.events)[:5]
                )
                if recent_death:
                    if not self.death_location or abs(ts - float(self.death_location.get("ts_unix") or 0)) >= 15.0:
                        self._note_death({"kind": "death", "ts_unix": ts, "zone": ""})
                    return None
            summary = "Incapacitated — Emergency Services en route"
            return {
                "kind": "death", "ts_unix": ts, "victim": self.player_name or "",
                "killer": "", "weapon": "", "damage_type": "incapacitated", "zone": "",
                "is_npc": False, "other": summary, "other_display": summary, "summary": summary,
            }
        for rx in _CRIME_RES:
            cm = rx.search(line)
            if cm:
                killer = (cm.group("killer") or "").strip()
                if not killer or killer.lower() in _NON_PLAYER or killer.lower() == (self.player_name or "").lower():
                    continue
                crime = (cm.groupdict().get("crime2") or cm.groupdict().get("crime") or "Crime").strip(" :.-")
                k_npc = is_npc_name(killer)
                is_fatal = any(w in (crime + " " + line).lower() for w in ("homicide", "murder", "killed", "incapacitated"))
                kind = "death" if is_fatal else "injury"
                summary = f"{crime} by {killer}"
                return {
                    "kind": kind, "ts_unix": ts, "victim": self.player_name or "",
                    "killer": killer, "killer_is_npc": k_npc, "is_npc": k_npc,
                    "weapon": "", "damage_type": crime, "zone": "",
                    "other": killer, "other_display": killer, "summary": summary,
                }
        return None

    # -- live telemetry combat events -------------------------------------
    TELE_BADGE = {"missile_lock": "LOCK", "shield_hit": "HIT", "hull_hit": "HIT", "injury": "HIT"}

    def record_telemetry_event(self, kind: str, summary: str, ts_unix: float | None = None, **extra) -> dict:
        """Add a live-telemetry combat event (missile lock, shield/hull hit, on-foot injury) to the feed."""
        ev = {"type": "telemetry", "kind": str(kind), "summary": str(summary or ""),
              "badge": self.TELE_BADGE.get(kind, "HIT"),
              "ts_unix": float(ts_unix if ts_unix is not None else self.clock()),
              "zone": "", "is_npc": False}
        if "drop_pct" in extra:
            ev["drop_pct"] = extra["drop_pct"]
        with self.lock:
            self._seq += 1
            ev["id"] = self._seq
            self.events.appendleft(ev)
        if self.on_change:
            try:
                self.on_change(self.snapshot())
            except Exception:
                pass
        return ev

    @staticmethod
    def _frac(cur, mx=None):
        try:
            c = float(cur)
        except (TypeError, ValueError):
            return None
        try:
            m = float(mx) if mx is not None else None
        except (TypeError, ValueError):
            m = None
        if m and m > 0 and (m > 1.5 or c > 1.5):
            return max(0.0, min(1.0, c / m))
        return max(0.0, min(1.0, c / 100.0 if c > 1.5 else c))

    def observe_telemetry(self, state: dict, now: float | None = None, debounce_s: float = 4.0) -> list:
        """Detect combat events from live 5.0 telemetry (flat state dict). Returns new events."""
        now = self.clock() if now is None else now
        st = state or {}
        loco = str(st.get("actor.state.locomotion") or "").upper()
        on_foot = ("ON_FOOT" in loco or "EVA" in loco)
        ship = not on_foot and bool(st.get("vehicle.state.name") or st.get("vehicle.state.class_name")
                                    or st.get("vehicle.state.health.current") is not None
                                    or st.get("vehicle.state.shields.level") is not None)
        misl = str(st.get("vehicle.state.annunciators.misl") or "").upper()
        lock = bool(misl) and "NOMINAL" not in misl and "UNSPECIFIED" not in misl
        vals = {
            "shield": self._frac(st.get("vehicle.state.shields.level")) if ship else None,
            "hull": self._frac(st.get("vehicle.state.health.current", st.get("vehicle.state.health")),
                               st.get("vehicle.state.health.max")) if ship else None,
            "health": self._frac(st.get("actor.vitals.health.current", st.get("actor.vitals.health")),
                                 st.get("actor.vitals.health.max")) if on_foot else None,
        }
        new = []
        prev = self._tele_prev

        def debounced(kind):
            last = self._tele_last.get(kind)
            if last is not None and now - last < debounce_s:
                return True
            self._tele_last[kind] = now
            return False

        if ship and lock and prev.get("lock") is False:
            new.append(self.record_telemetry_event("missile_lock", "MISSILE LOCK", ts_unix=now))
        prev["lock"] = lock if ship else False
        # Parked / locked-door breach detection
        d_open = "OPENED" in str(st.get("vehicle.state.doors.open_state") or st.get("vehicle.state.doors.openState") or "").upper()
        d_lock_s = str(st.get("vehicle.state.doors.lock_state") or st.get("vehicle.state.doors.lockState") or "").upper()
        d_locked = ("LOCKED" in d_lock_s and "UNLOCKED" not in d_lock_s)
        landed = bool(st.get("vehicle.state.flight.state.is_landed") or st.get("vehicle.state.flight.state.isLanded"))
        if ship and d_locked and d_open and prev.get("door_open") is False:
            if not debounced("breach"):
                new.append(self.record_telemetry_event("breach", "DOOR BREACH · Locked door opened!", ts_unix=now))
        prev["door_open"] = d_open if ship else None
        if ship and landed and vals["hull"] is not None and prev.get("hull") is not None and (prev["hull"] - vals["hull"]) >= 0.02:
            if not debounced("breach"):
                new.append(self.record_telemetry_event("breach", "BREACH · Hull hit while parked!", ts_unix=now))
        for key, kind, thr, label in (("shield", "shield_hit", 0.05, "SHIELD HIT"),
                                      ("hull", "hull_hit", 0.03, "HULL HIT"),
                                      ("health", "injury", 0.05, "INJURY / HIT")):
            v = vals[key]
            base = prev.get(key)
            if v is None:
                prev[key] = None
                continue
            if base is None or v >= base:
                prev[key] = v
                continue
            drop = base - v
            if key == "health" and base > 0.0 and v <= 0.0:
                prev[key] = v
                last_d = self._tele_last.get("death")
                if last_d is None or now - last_d >= 15.0:
                    self._tele_last["death"] = now
                    ev = self.record_telemetry_event("death", "INCAPACITATED / DOWN (Health 0%)", ts_unix=now)
                    with self.lock:
                        self._note_death(ev)
                    new.append(ev)
            elif key == "hull" and base > 0.0 and v <= 0.0:
                prev[key] = v
                last_sl = self._tele_last.get("ship_loss")
                if last_sl is None or now - last_sl >= 15.0:
                    self._tele_last["ship_loss"] = now
                    ev = self.record_telemetry_event("ship_loss", "SHIP LOST / SOFT-DEATH (Hull 0%)", ts_unix=now)
                    with self.lock:
                        self._note_death(ev)
                    new.append(ev)
            elif drop >= thr - 1e-9:
                prev[key] = v
                if not debounced(kind):
                    new.append(self.record_telemetry_event(
                        kind, "%s −%d%% (%d%%)" % (label, round(drop * 100), round(v * 100)), ts_unix=now,
                        drop_pct=round(drop * 100, 1)))
            # smaller drops keep accumulating against the baseline until the threshold is crossed
        return new

    def parse_vehicle_destroyed_50(self, line: str) -> dict | None:
        """Parse Star Citizen 5.0 <Vehicle Destroyed> lines with owner/driver GEID and killer handle."""
        m = _VEH50_RE.search(line)
        if not m:
            return None
        vclass = (m.group("vclass") or m.group("veh") or "").strip()
        vehicle = clean_weapon_name(vclass)
        killer = (m.group("killer") or "").strip()
        if killer.lower() in _NON_PLAYER:
            killer = ""
        kgeid = (m.group("kgeid") or "").strip()
        owner_geid = (m.group("owner") or "").strip()
        driver_geid = (m.group("driver") or "").strip()
        reason = (m.group("reason") or "").strip()
        level = int(m.group("b"))
        ts = _ts_unix(line, self.clock())
        me = (self.player_name or "").lower()
        my_g = self.player_geid
        is_my_ship = bool(my_g and my_g != "0" and (owner_geid == my_g or driver_geid == my_g))
        is_my_kill = bool((me and killer.lower() == me) or (my_g and my_g != "0" and kgeid == my_g))
        k_npc = is_npc_name(killer) if killer else True
        if is_my_ship and not is_my_kill and killer:
            kind = "ship_loss"
            other = killer
        elif is_my_kill and not is_my_ship and reason.lower() != "selfdestruct":
            kind = "ship_kill"
            other = vehicle
        elif is_my_ship:
            kind = "ship_loss"
            other = reason or "SelfDestruct"
        else:
            kind = "nearby"
            other = killer or vehicle
        ev = {
            "type": "vehicle", "kind": kind, "vehicle": vehicle, "victim": "",
            "killer": killer, "killer_is_npc": k_npc, "is_npc": k_npc,
            "weapon": reason, "weapon_raw": reason, "damage_type": reason,
            "zone": "", "level": level, "ts_unix": ts,
            "suicide": bool(is_my_ship and (is_my_kill or reason.lower() == "selfdestruct")),
            "other": other, "other_display": other if killer else vehicle,
            "summary": f"{vehicle} ({reason})" + (f" by {killer}" if killer else ""),
        }
        return ev

    def parse_actor_death(self, line: str) -> dict | None:
        m = _ACTOR_RE.search(line)
        if not m:
            return None
        victim, killer = m.group("victim").strip(), m.group("killer").strip()
        ev = {"type": "actor", "victim": victim, "killer": killer,
              "weapon_raw": (m.group("weapon") or "").strip(),
              "weapon": clean_weapon_name(m.group("weapon")),
              "damage_type": (m.group("dtype") or "").strip(),
              "zone": (m.group("zone") or "").strip(),
              "ts_unix": _ts_unix(line, self.clock()), "level": None}
        self._classify(ev)
        return ev

    def parse_vehicle_destruction(self, line: str) -> dict | None:
        m = _VEH_RE.search(line)
        if not m:
            return None
        rest = m.group("rest") or ""
        lv = _VEH_LEVEL_RE.search(rest) or _VEH_LEVEL_RE.search(line)
        level = int(lv.group("b")) if lv else None
        if level == 0:
            return None                         # back to intact, not a combat event
        cm = _VEH_CAUSE_RE.search(rest)
        dm = _VEH_DRIVER_RE.search(rest)
        dt = _VEH_DMG_RE.search(line)
        veh = m.group("veh").strip()
        ev = {"type": "vehicle", "vehicle": clean_vehicle_name(veh), "vehicle_raw": veh,
              "victim": (dm.group("drv").strip() if dm else ""),
              "killer": (cm.group("who").strip() if cm else ""),
              "weapon_raw": (cm.group("weapon").strip() if cm and cm.group("weapon") else ""),
              "damage_type": (dt.group("dtype").strip() if dt else ""),
              "zone": (m.group("zone") or "").strip(),
              "level": level if level is not None else 2,
              "ts_unix": _ts_unix(line, self.clock())}
        ev["weapon"] = clean_weapon_name(ev["weapon_raw"])
        self._classify(ev)
        return ev

    def _classify(self, ev: dict) -> None:
        if ev.get("type") == "telemetry":
            return
        me = self.player_name
        killer, victim = ev.get("killer", ""), ev.get("victim", "")
        if ev["type"] == "actor":
            if _same(victim, me) and not _same(killer, me):
                kind, other = "death", killer
            elif _same(killer, me):
                kind, other = ("death" if _same(victim, me) else "kill"), victim
            else:
                kind, other = "nearby", victim
            ev["is_npc"] = is_npc_name(other) if kind != "death" else is_npc_name(killer)
            ev["other"] = other
        else:
            if victim and _same(victim, me):
                kind = "ship_loss"
            elif _same(killer, me) and not (victim and _same(victim, me)):
                kind = "ship_kill"
            elif not victim and _same(killer, me):
                kind = "ship_kill"
            else:
                kind = "nearby"
            # for vehicles the "other" party is the attacker for a loss, otherwise the ship / its driver
            if kind == "ship_loss":
                other = killer
                ev["is_npc"] = is_npc_name(killer)
            else:
                other = victim or ev.get("vehicle", "")
                ev["is_npc"] = is_npc_name(victim) if victim else False
            ev["other"] = other
        if kind == "death" and _same(killer, me):
            ev["suicide"] = True
        ev["kind"] = kind
        ev["killer_is_npc"] = is_npc_name(killer)

    def _reclassify(self) -> None:
        self.stats = {k: 0 for k in self.stats}
        for ev in self.events:
            self._classify(ev)
        for ev in reversed(self.events):
            self._count(ev, +1)

    def _count(self, ev: dict, d: int) -> None:
        k = ev.get("kind")
        if k == "kill":
            self.stats["kills_npc" if ev.get("is_npc") else "kills_pvp"] += d
        elif k == "death":
            self.stats["deaths"] += d
        elif k == "ship_kill":
            self.stats["ships_destroyed"] += d

    # -- NB-49: hot grid / mission marker / session ---------------------------
    def _note_hot(self, ev: dict) -> None:
        """Remember PvP combat kills / deaths (real player killer, not self-destruct) for the Hot Grid."""
        if ev.get("type") not in ("actor", "vehicle"):
            return
        if ev.get("kind") not in ("kill", "death", "ship_kill", "ship_loss", "nearby"):
            return
        killer = str(ev.get("killer") or "").strip()
        if ev.get("type") == "vehicle":
            reason = str(ev.get("damage_type") or "").strip().lower().replace(" ", "")
            if ev.get("weapon_raw") in ("Combat", "Collision", "SelfDestruct") or reason in (
                    "combat", "collision", "selfdestruct"):
                if reason != "combat":
                    return                      # 5.0 reason [..] present and not Combat
            elif "collision" in reason or "selfdestruct" in reason:
                return
        if ev.get("suicide"):
            return
        if not killer or killer.lower() in _NON_PLAYER or is_npc_name(killer) or ev.get("killer_is_npc"):
            return
        ship = ev.get("vehicle") or ev.get("victim") or ""
        with self.lock:
            self._hot.append((float(ev.get("ts_unix") or self.clock()), killer, ship))

    def hot_grid(self, now: float | None = None) -> dict:
        now = self.clock() if now is None else now
        with self.lock:
            hits = sorted(h for h in self._hot if now - h[0] <= HOT_GRID_WINDOW_S)
        if not hits:
            return {"active": False, "count": 0, "last_killer": "", "last_ship": "", "last_ts": None}
        ts, killer, ship = hits[-1]
        return {"active": True, "count": len(hits), "last_killer": killer, "last_ship": ship, "last_ts": ts}

    def get_mission_marker(self) -> dict | None:
        with self.lock:
            return dict(self.mission_marker) if self.mission_marker else None

    def _observe_session_notification(self, line: str) -> None:
        nm = _NOTIF_TEXT_RE.search(line)
        if not nm:
            return
        text = _TAG_STRIP_RE.sub("", nm.group("t")).strip(" :")
        if not text:
            return
        ts = _ts_unix(line, self.clock())
        with self.lock:
            key = text.lower()
            last = self._sess_seen.get(key)
            if last is not None and abs(ts - last) < 2.0:
                return                                   # duplicate banner (added + shown)
            done = bool(_CONTRACT_DONE_RE.search(text))
            bp = bool(_BP_RE.search(text))
            rep = bool(_REP_RE.search(text))
            if not (done or bp or rep):
                return
            self._sess_seen[key] = ts
            if len(self._sess_seen) > 200:
                self._sess_seen.clear()
            if done:
                self.contracts_done += 1
            row = {"text": text[:160], "ts_unix": ts}
            if bp:
                self.blueprints.appendleft(row)
            if rep and not bp:
                self.rep_events.appendleft(row)

    def observe_uec(self, state: dict) -> None:
        try:
            v = float((state or {}).get("actor.state.uec_balance"))
        except (TypeError, ValueError):
            return
        if v <= 0:
            return
        with self.lock:
            if self.uec_start is None:
                self.uec_start = v
            self.uec_now = v

    def session_snapshot(self) -> dict:
        with self.lock:
            start, now = self.uec_start, self.uec_now
            return {"uec_start": start, "uec_now": now,
                    "uec_delta": (now - start) if (start is not None and now is not None) else 0,
                    "contracts_done": self.contracts_done,
                    "blueprints": [dict(b) for b in self.blueprints],
                    "rep_events": [dict(r) for r in self.rep_events],
                    "since": self.session_start}

    def reset_session(self) -> dict:
        with self.lock:
            self.uec_start = self.uec_now
            self.contracts_done = 0
            self.blueprints.clear()
            self.rep_events.clear()
            self._sess_seen.clear()
            self.session_start = self.clock()
        return self.session_snapshot()

    # -- output ------------------------------------------------------------
    def clear(self) -> None:
        with self.lock:
            self._cleared_before = self.clock()
            self.events.clear()
            self.stats = {k: 0 for k in self.stats}
            if self.demo_events is not None:
                self.demo_events = []
            self.death_location = None
            self.interdicted = None

    def snapshot(self, demo: bool = False) -> dict:
        with self.lock:
            evs = [dict(e) for e in self.events]
            stats = dict(self.stats)
            found = self.log_found
            me = self.player_name
        if demo and self.demo_events is not None:
            evs = refresh_demo_events(self.demo_events)
            stats = {"kills_pvp": 0, "kills_npc": 0, "deaths": 0, "ships_destroyed": 0}
            for e in evs:
                k = e.get("kind")
                if k == "kill":
                    stats["kills_npc" if e.get("is_npc") else "kills_pvp"] += 1
                elif k == "death":
                    stats["deaths"] += 1
                elif k == "ship_kill":
                    stats["ships_destroyed"] += 1
            found = True
        for e in evs:
            for k in ("victim", "killer", "other"):
                if k in e:
                    e[k + "_display"] = display_name(e.get(k))
        last = None
        for e in evs:
            if e.get("kind") in ("death", "ship_loss"):
                last = {"killer": e.get("killer", ""), "is_npc": bool(e.get("killer_is_npc")),
                        "weapon": e.get("weapon", ""), "damage_type": e.get("damage_type", ""),
                        "zone": e.get("zone", ""), "ts_unix": e.get("ts_unix"), "kind": e.get("kind"),
                        "vehicle": e.get("vehicle", ""), "level": e.get("level"),
                        "killer_display": display_name(e.get("killer", ""))}
                break
        with self.lock:
            dl = dict(self.death_location) if self.death_location else None
            itd = dict(self.interdicted) if self.interdicted else None
        if demo and self.demo_events is not None:
            dl = None
        return {"events": evs, "stats": stats, "last_attacker": last, "death_location": dl, "log_found": bool(found),
                "player": me, "demo": bool(demo and self.demo_events is not None),
                "interdicted": itd, "hot_grid": self.hot_grid(), "session": self.session_snapshot(),
                "mission_marker": self.get_mission_marker()}

# ---- NB-49: Hot Grid, mission objective markers, session rep / blueprint feed ----
HOT_GRID_WINDOW_S = 300.0
SESSION_BP_MAX = 25
SESSION_REP_MAX = 30
_MISSION_TAG_RE = re.compile(r"CObjectiveMarkerComponent::AddToPlayerDataBank|CLocalMissionPhaseMarker::CreateMarker")
_NUMF = r"(-?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?)"
_ZONEPOS_RE = re.compile(r"ZonePos\s*:?\s*\[?\s*x\s*[:=]\s*" + _NUMF + r"\s*,?\s*y\s*[:=]\s*" + _NUMF + r"\s*,?\s*z\s*[:=]\s*" + _NUMF, re.I)
_POSBRACK_RE = re.compile(r"position\s*\[?\s*x\s*[:=]\s*" + _NUMF + r"\s*,?\s*y\s*[:=]\s*" + _NUMF + r"\s*,?\s*z\s*[:=]\s*" + _NUMF, re.I)
_MCONTRACT_RE = re.compile(r"contract\s*\[\s*([^\]]*)\]", re.I)
_MOBJECTIVE_RE = re.compile(r"(?:objective|marker)\s*\[\s*([^\]]*)\]", re.I)
_CONTRACT_DONE_RE = re.compile(r"Contract\s+Completed\b", re.I)
_BP_RE = re.compile(r"\[BP\]|\bblueprints?\b", re.I)
_REP_RE = re.compile(r"Contract\s+Completed\b|\breputation\b|\brep\b|\bguild\b|\bstanding\b|\brank\b", re.I)


def parse_mission_marker(line: str, now: float | None = None) -> dict | None:
    """SC 5.0 mission objective marker line -> {x, y, z, label, contract, ts_unix} or None."""
    if not _MISSION_TAG_RE.search(line):
        return None
    m = _ZONEPOS_RE.search(line) or _POSBRACK_RE.search(line)
    if not m:
        return None
    try:
        x, y, z = (float(m.group(i)) for i in (1, 2, 3))
    except ValueError:
        return None
    cm = _MCONTRACT_RE.search(line)
    contract = (cm.group(1).strip() if cm else "")
    om = _MOBJECTIVE_RE.search(line)
    label = contract or (om.group(1).strip() if om else "")
    return {"x": x, "y": y, "z": z, "label": label, "contract": contract,
            "ts_unix": _ts_unix(line, time.time() if now is None else now)}


def demo_events(now: float | None = None) -> list[dict]:
    """Sample combat feed for --demo (newest first): PvP kill, NPC kill, ship soft-death by you,
    recent PvP attacker on you, plus a nearby PvP death."""
    rows = [
        (35, "actor", "kill", "RustyCutlass", "SoCalExile", "BEHR_P4AR_Ballistic_556123456", "Bullet", False),
        (95, "actor", "kill", "PU_Human_NineTails_Heavy_2847193056", "SoCalExile", "KLWE_LaserRepeater_S3_987654", "Energy", True),
        (160, "vehicle", "ship_kill", "Drake_Cutlass_Black_4471203985", "SoCalExile", "BEHR_LaserCannon_S4_771234", "", False),
        (240, "actor", "death", "SoCalExile", "GrieferHandle", "KLWE_LaserRepeater_S3_112233", "Bullet", False),
        (400, "actor", "nearby", "TraderJoe", "PiratePete", "volt_smg_energy_01_556677", "Energy", False),
    ]
    out = []
    for i, (ago, typ, kind, victim, killer, weapon, dtype, npc) in enumerate(rows):
        e = {"id": 1000 - i, "type": typ, "kind": kind, "victim": victim, "killer": killer,
             "weapon_raw": weapon, "weapon": clean_weapon_name(weapon), "damage_type": dtype,
             "zone": "Pyro_Stanton_Jump", "ago_s": ago, "ts_unix": None, "level": 1 if typ == "vehicle" else None}
        if typ == "vehicle":
            e["vehicle"] = clean_vehicle_name(victim)
            e["vehicle_raw"] = victim
            e["victim"] = "CutlassPilot"
            e["other"] = "CutlassPilot"
        else:
            e["other"] = killer if kind == "death" else victim
        e["is_npc"] = npc
        e["killer_is_npc"] = is_npc_name(killer)
        out.append(e)
    return out


def refresh_demo_events(evs: list, now: float | None = None) -> list:
    """Demo events keep fixed ages so they always look recent."""
    now = time.time() if now is None else now
    out = []
    for e in evs:
        d = dict(e)
        if d.get("ago_s") is not None:
            d["ts_unix"] = now - float(d["ago_s"])
        out.append(d)
    return out
