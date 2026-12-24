"""Optional Wingman AI <-> Apex Dash bridge (Dash side).

Completely dormant unless Wingman AI Core is running on this PC: when it is not,
this module opens no sockets beyond a quiet loopback probe every ~12 s, logs
nothing, and adds nothing to the UI.  Everything is best-effort; no error here
may ever reach the rest of Dash.

Verified against ShipBit/wingman-ai (Core, Dec 2026):
  GET  /ping                 -> {"state": ..., "message": ..., "progress": ...}
  GET  /config               -> {"config": {"wingmen": {name: {"disabled": bool, ...}}}, "config_dir": ...}
  WS   /ws                   -> send {"command": "client_ready"}; receives broadcasts such as
                                {"command": "log", "text", "log_type", "source", "source_name", "tag", ...}
                                tag "playback_started" / "playback_stopped" = Wingman voice playback
                                source "wingman" + log_type "positive"/"filler" = a spoken Wingman line
  POST /stop-playback        -> stop the current Wingman voice playback
  POST /send-text-to-wingman -> form fields text, wingman_name

Config: wingman.json next to this file (personal, never shipped).
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import subprocess
import sys
import time
from pathlib import Path

log = logging.getLogger("sc-dash.wingman")
HERE = Path(__file__).resolve().parent
CONFIG_FILE = HERE / "wingman.json"
LAUNCHER_FILE = HERE / "launcher.json"

DEFAULTS = {"enabled": True, "host": "127.0.0.1", "port": 49111, "auto_mute_betty": True}
OFFLINE_PROBE_S = 12.0
ONLINE_CHECK_S = 5.0
SPEAK_TAIL_S = 1.5
MAX_SPEAK_S = 120.0          # safety: never hold Betty muted longer than this without a stop event
_LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1")

_active: "WingmanBridge | None" = None


def should_mute_betty() -> bool:
    """Module hook used by apex.Betty.say. False whenever the bridge is absent/offline."""
    b = _active
    if b is None:
        return False
    try:
        return b.should_mute_betty()
    except Exception:
        return False


def _clean_cfg(raw: dict, base: dict | None = None) -> dict:
    cfg = dict(base or DEFAULTS)
    if not isinstance(raw, dict):
        return cfg
    for k in ("enabled", "auto_mute_betty"):
        if k in raw:
            cfg[k] = bool(raw[k])
    if isinstance(raw.get("host"), str) and raw["host"].strip().lower() in _LOCAL_HOSTS:
        cfg["host"] = raw["host"].strip().lower()
    try:
        if "port" in raw:
            p = int(raw["port"])
            if 1 <= p <= 65535:
                cfg["port"] = p
    except (TypeError, ValueError):
        pass
    return cfg


def load_config(path: Path | None = None) -> dict:
    path = Path(path or CONFIG_FILE)
    try:
        return _clean_cfg(json.loads(path.read_text(encoding="utf-8-sig")))
    except Exception:
        return dict(DEFAULTS)


def save_config(cfg: dict, path: Path | None = None) -> bool:
    path = Path(path or CONFIG_FILE)
    try:
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(_clean_cfg(cfg), indent=1), encoding="utf-8")
        os.replace(tmp, path)
        return True
    except Exception:
        return False


class WingmanBridge:
    def __init__(self, config_path: Path | None = None, clock=time.monotonic):
        self.config_path = Path(config_path or CONFIG_FILE)
        self.cfg = load_config(self.config_path)
        self.clock = clock
        self.connected = False
        self.core_state = ""
        self.wingmen: list[dict] = []
        self.speaking = False
        self.speak_started = 0.0
        self.speak_ended = -1e9
        self.last_line = ""
        self.last_wingman = ""
        self._task: asyncio.Task | None = None
        self._wake: asyncio.Event | None = None
        self._on_change = None
        self._last_pub = None

    # ------------------------------------------------------------ status
    def status(self) -> dict:
        on = bool(self.connected and self.cfg["enabled"])
        return {"enabled": bool(self.cfg["enabled"]), "connected": on,
                "auto_mute_betty": bool(self.cfg["auto_mute_betty"]),
                "speaking": bool(on and self.speaking),
                "last_wingman": self.last_wingman if on else "",
                "last_line": self.last_line if on else "",
                "wingmen": list(self.wingmen) if on else [],
                "host": self.cfg["host"], "port": self.cfg["port"]}

    def should_mute_betty(self) -> bool:
        if not (self.cfg["enabled"] and self.cfg["auto_mute_betty"] and self.connected):
            return False
        now = self.clock()
        if self.speaking:
            if now - self.speak_started <= MAX_SPEAK_S:
                return True
            self.speaking = False
            self.speak_ended = now
        return (now - self.speak_ended) <= SPEAK_TAIL_S

    def update_config(self, body: dict) -> dict:
        self.cfg = _clean_cfg(body, self.cfg)
        save_config(self.cfg, self.config_path)
        if not self.cfg["enabled"]:
            self._reset()
        if self._wake is not None:
            self._wake.set()
        self._publish(force=True)
        return self.status()

    def _reset(self):
        self.connected = False
        self.speaking = False
        self.wingmen = []

    def _publish(self, force=False):
        st = self.status()
        key = json.dumps(st, sort_keys=True)
        if force or key != self._last_pub:
            self._last_pub = key
            if self._on_change is not None:
                try:
                    self._on_change(st)
                except Exception:
                    pass

    # ------------------------------------------------------------ Wingman events
    def handle_event(self, msg) -> None:
        """One decoded WebSocket broadcast from Wingman AI Core."""
        if not isinstance(msg, dict):
            return
        cmd = msg.get("command")
        if cmd == "log":
            tag = msg.get("tag")
            src = msg.get("source")
            name = str(msg.get("source_name") or msg.get("wingman_name") or "")
            now = self.clock()
            if tag == "playback_started":
                self.speaking = True
                self.speak_started = now
                if name:
                    self.last_wingman = name
            elif tag == "playback_stopped":
                if self.speaking:
                    self.speak_ended = now
                self.speaking = False
                if name:
                    self.last_wingman = name
            elif src == "wingman" and msg.get("log_type") in ("positive", "filler"):
                text = str(msg.get("text") or "").strip()
                if text:
                    self.last_line = text[:240]
                    if name:
                        self.last_wingman = name
        elif cmd == "core_state_changed":
            st = msg.get("state")
            if isinstance(st, str):
                self.core_state = st

    def set_wingmen_from_config(self, data) -> None:
        out = []
        try:
            wm = ((data or {}).get("config") or {}).get("wingmen") or {}
            if isinstance(wm, dict):
                for name, c in wm.items():
                    out.append({"name": str(name), "active": not bool((c or {}).get("disabled"))})
        except Exception:
            out = []
        self.wingmen = out

    # ------------------------------------------------------------ network
    def _base(self) -> str:
        host = self.cfg["host"]
        if ":" in host:
            host = f"[{host}]"
        return f"http://{host}:{self.cfg['port']}"

    async def _get_json(self, session, path):
        async with session.get(self._base() + path) as r:
            if r.status != 200:
                raise RuntimeError(f"HTTP {r.status}")
            return await r.json(content_type=None)

    async def probe(self, session) -> bool:
        try:
            data = await asyncio.wait_for(self._get_json(session, "/ping"), 2.0)
        except Exception:
            return False
        if isinstance(data, dict):
            self.core_state = str(data.get("state") or "")
        return True

    async def refresh_wingmen(self, session) -> None:
        try:
            self.set_wingmen_from_config(await asyncio.wait_for(self._get_json(session, "/config"), 3.0))
        except Exception:
            pass

    async def _listen(self, session) -> None:
        """Stay on Wingman's /ws until it closes; refresh the wingmen list now and then."""
        async with session.ws_connect(self._base().replace("http", "ws", 1) + "/ws", heartbeat=30) as ws:
            await ws.send_str(json.dumps({"command": "client_ready"}))
            last_cfg = 0.0
            while True:
                if self.clock() - last_cfg > 60.0:
                    await self.refresh_wingmen(session)
                    last_cfg = self.clock()
                try:
                    msg = await asyncio.wait_for(ws.receive(), ONLINE_CHECK_S)
                except asyncio.TimeoutError:
                    if not self.cfg["enabled"]:
                        return
                    self._publish()
                    continue
                if msg.type.name in ("CLOSE", "CLOSED", "CLOSING", "ERROR"):
                    return
                if msg.type.name == "TEXT":
                    try:
                        self.handle_event(json.loads(msg.data))
                    except Exception:
                        pass
                    self._publish()
                if not self.cfg["enabled"]:
                    return

    async def run_once(self, session) -> float:
        """One probe/listen cycle. Returns seconds to wait before the next cycle."""
        if not self.cfg["enabled"]:
            self._reset()
            self._publish()
            return OFFLINE_PROBE_S
        if not await self.probe(session):
            if self.connected:
                self._reset()
            self._publish()
            return OFFLINE_PROBE_S
        self.connected = True
        await self.refresh_wingmen(session)
        self._publish()
        try:
            await self._listen(session)
        except Exception:
            pass
        if not await self.probe(session):
            self._reset()
        self.speaking = False
        self._publish()
        return 1.0

    async def run(self) -> None:
        global _active
        _active = self
        self._wake = asyncio.Event()
        try:
            import aiohttp  # noqa: F401
        except Exception:
            return
        import aiohttp
        timeout = aiohttp.ClientTimeout(total=None, connect=2.0, sock_connect=2.0)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            while True:
                try:
                    wait = await self.run_once(session)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    wait = OFFLINE_PROBE_S
                self._wake.clear()
                try:
                    await asyncio.wait_for(self._wake.wait(), wait)
                except asyncio.TimeoutError:
                    pass

    def start(self, on_change=None) -> None:
        global _active
        _active = self
        self._on_change = on_change
        if self._task is None:
            self._task = asyncio.ensure_future(self.run())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            self._task = None

    async def control(self, action: str, text: str = "", wingman: str = "") -> dict:
        """Forward a safe control to Wingman: 'stop' (POST /stop-playback) or 'text' (POST /send-text-to-wingman)."""
        if not (self.cfg["enabled"] and self.connected):
            return {"ok": False, "error": "Wingman AI is not running"}
        import aiohttp
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=8)) as s:
                if action == "stop":
                    async with s.post(self._base() + "/stop-playback") as r:
                        return {"ok": r.status < 400, "action": "stop", "status": r.status}
                if action == "text":
                    text = str(text or "").strip()[:500]
                    if not text:
                        return {"ok": False, "error": "empty text"}
                    form = {"text": text, "wingman_name": str(wingman or self.last_wingman or "")}
                    async with s.post(self._base() + "/send-text-to-wingman", data=form) as r:
                        return {"ok": r.status < 400, "action": "text", "status": r.status}
        except Exception as e:
            return {"ok": False, "error": f"Wingman AI did not answer ({type(e).__name__})"}
        return {"ok": False, "error": "unknown action"}


# ------------------------------------------------------------ Star Comms launcher
def _launcher_cfg() -> dict:
    try:
        d = json.loads(LAUNCHER_FILE.read_text(encoding="utf-8-sig"))
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def launch_starcomms(cfg: dict | None = None) -> dict:
    """Start Star Comms: launcher.json "starcomms_exe" if set and present, else the starcomms:// URI protocol."""
    cfg = _launcher_cfg() if cfg is None else cfg
    exe = str((cfg or {}).get("starcomms_exe") or "").strip().strip('"')
    try:
        if exe and Path(exe).is_file():
            flags = 0x00000008 if sys.platform == "win32" else 0   # DETACHED_PROCESS
            subprocess.Popen([exe], cwd=str(Path(exe).parent), creationflags=flags, close_fds=True)
            return {"ok": True, "method": "exe", "error": ""}
        if sys.platform != "win32" or not hasattr(os, "startfile"):
            return {"ok": False, "method": "none", "error": "Star Comms launch is only available on Windows"}
        os.startfile("starcomms://")   # type: ignore[attr-defined]
        return {"ok": True, "method": "protocol", "error": ""}
    except FileNotFoundError:
        return {"ok": False, "method": "protocol", "error": "Star Comms is not installed (starcomms:// not registered)"}
    except OSError as e:
        return {"ok": False, "method": "exe" if exe else "protocol",
                "error": f"Could not start Star Comms ({getattr(e, 'strerror', None) or e})"}
    except Exception as e:
        return {"ok": False, "method": "exe" if exe else "protocol", "error": f"Could not start Star Comms ({type(e).__name__})"}


def starcomms_status() -> dict:
    cfg = _launcher_cfg()
    exe = str(cfg.get("starcomms_exe") or "").strip().strip('"')
    return {"ok": True, "windows": sys.platform == "win32", "exe_configured": bool(exe),
            "exe_found": bool(exe and Path(exe).is_file()),
            "auto_launch": bool(cfg.get("auto_launch_starcomms", False))}


# ------------------------------------------------------------ 1-click add-on setup helpers
SKILL_SRC = HERE / "wingman-skill" / "apex_dash"


def wingman_skill_target(override=None) -> Path | None:
    r"""Where Wingman AI loads custom skills: %APPDATA%\ShipBit\WingmanAI\custom_skills\apex_dash."""
    override = override or os.environ.get("APEX_WINGMAN_SKILL_DIR")   # test override
    if override:
        return Path(override)
    appdata = os.environ.get("APPDATA")
    if not appdata:
        return None
    return Path(appdata) / "ShipBit" / "WingmanAI" / "custom_skills" / "apex_dash"


def wingman_skill_installed(override=None) -> bool:
    t = wingman_skill_target(override)
    return bool(t and (t / "main.py").is_file())


def install_wingman_skill(override=None, force_windows: bool | None = None) -> dict:
    """Copy sc-dash/wingman-skill/apex_dash into Wingman AI's custom_skills folder (one click, no folder hunting)."""
    import shutil
    is_win = (sys.platform == "win32") if force_windows is None else force_windows
    if not is_win and not (override or os.environ.get("APEX_WINGMAN_SKILL_DIR")):
        return {"ok": False, "installed_path": "", "message": "The Wingman AI skill can only be installed on Windows."}
    target = wingman_skill_target(override)
    if target is None:
        return {"ok": False, "installed_path": "", "message": "Could not find the Windows AppData folder."}
    if not (SKILL_SRC / "main.py").is_file():
        return {"ok": False, "installed_path": "", "message": "The Apex Dash skill files are missing from this Dash folder."}
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(SKILL_SRC, target, dirs_exist_ok=True, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    except Exception as e:
        return {"ok": False, "installed_path": str(target),
                "message": f"Could not copy the skill ({type(e).__name__}). Close Wingman AI and try again."}
    return {"ok": True, "installed_path": str(target), "message": "Installed — restart Wingman AI to activate."}


def set_auto_launch_starcomms(value: bool, path: Path | None = None) -> dict:
    """Update only launcher.json "auto_launch_starcomms"; every other key (companion_apps, ptu_dir, ...) is kept."""
    path = Path(path) if path else LAUNCHER_FILE
    cfg = {}
    if path.exists():
        try:
            cfg = json.loads(path.read_text(encoding="utf-8-sig"))
        except Exception:
            return {**starcomms_status(), "ok": False, "error": "launcher.json could not be read (it may be damaged); nothing was changed."}
        if not isinstance(cfg, dict):
            return {**starcomms_status(), "ok": False, "error": "launcher.json has an unexpected format; nothing was changed."}
    cfg["auto_launch_starcomms"] = bool(value)
    try:
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
        os.replace(tmp, path)
    except Exception as e:
        return {**starcomms_status(), "ok": False, "error": f"Could not save launcher.json ({type(e).__name__})."}
    st = starcomms_status() if path == LAUNCHER_FILE else {"auto_launch": bool(value)}
    return {"ok": True, **st, "auto_launch_starcomms": bool(value)}


def open_maps_folder(maps_dir: Path | None = None) -> dict:
    """Create sc-dash/maps if missing and open it in Windows Explorer."""
    maps_dir = Path(maps_dir) if maps_dir else HERE / "maps"
    try:
        maps_dir.mkdir(parents=True, exist_ok=True)
    except Exception as e:
        return {"ok": False, "error": f"Could not create the maps folder ({type(e).__name__}).", "map_count": 0}
    exts = {".png", ".jpg", ".jpeg", ".webp"}
    count = sum(1 for p in maps_dir.rglob("*") if p.is_file() and p.suffix.lower() in exts)
    res = {"ok": True, "map_count": count, "maps_dir": str(maps_dir), "opened": False}
    if sys.platform == "win32" and hasattr(os, "startfile"):
        try:
            os.startfile(str(maps_dir))   # type: ignore[attr-defined]
            res["opened"] = True
        except Exception as e:
            res.update(ok=False, error=f"Could not open the maps folder ({type(e).__name__}).")
    else:
        res["message"] = "The maps folder opens in Explorer on Windows only."
    return res
