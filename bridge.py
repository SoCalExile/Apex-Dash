#!/usr/bin/env python3
"""Apex Dynamics Flight Dash (sc-dash) bridge: Star Citizen game telemetry -> tablet dashboard.

Connects to the game's local gRPC GameTelemetryService (127.0.0.1:2942),
flattens every message it streams into dotted keys (so unknown or changed
schema versions still show up), and serves a websocket + the touch
dashboard on http://0.0.0.0:8765 for any device on your home network.

Schema sources, tried in this order:
  1. --proto FILE         a .proto made by sc_make_proto (compiled at runtime)
  2. newest *.proto in ./schema/
  3. the running StarCitizen.exe (built-in copy of sc_make_proto's reader;
     Windows only, the game must be at least at the main menu)
  4. gRPC server reflection on the game port (if the game offers it)
  5. no schema: raw protobuf wire decoding (field numbers only)

Run with --demo to preview the dashboard with fake data, no game needed.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import math
import os
import random
import socket
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from pathlib import Path

from aiohttp import WSMsgType, web

HERE = Path(__file__).resolve().parent
WEB_DIR = HERE / "web"
SCHEMA_DIR = HERE / "schema"
SERVICE_NAME = "GameTelemetryService"
GUESSED_PACKAGE = "sc.game.telemetry.v1"  # verified on 5.0 PTU
DEFAULT_PTU_DIR = r"C:\Program Files\Roberts Space Industries\StarCitizen\PTU"
ATTRIBUTES_REL = Path("user") / "client" / "0" / "Profiles" / "default" / "attributes.xml"

HOLDABLE_ACTIONS = frozenset({
    "v_scanning_trigger_scan",
    "v_invoke_ping",
    "v_ifcs_speed_limiter_up",
    "v_ifcs_speed_limiter_down",
    "foip_viewownplayer",
})

# Existing Dash binds that map cleanly onto 5.0 native gRPC TriggerGameAction.
# Engineering power pips, countermeasures, and mining laser throttle stay on keysender.py.
BIND_TO_GRPC_ACTION = {
    "power_all": "v_power_toggle",
    "power_all_on": "v_power_set_on",
    "power_all_off": "v_power_set_off",
    "power_weapons": "v_power_toggle_weapons",
    "power_weapons_on": "v_power_set_weapons_on",
    "power_weapons_off": "v_power_set_weapons_off",
    "power_shields": "v_power_toggle_shields",
    "power_shields_on": "v_power_set_shields_on",
    "power_shields_off": "v_power_set_shields_off",
    "power_engines": "v_power_toggle_thrusters",
    "power_engines_on": "v_power_set_thrusters_on",
    "power_engines_off": "v_power_set_thrusters_off",
    "landing_gear": "v_toggle_landing_system",
    "doors_toggle": "v_toggle_all_doors",
    "headlights": "v_lights",
    "flight_ready": "v_flightready",
    "mining_mode": "v_set_mining_mode",
    "scan_mode": "v_set_scan_mode",
}

log = logging.getLogger("sc-dash")


def read_passphrase_xml(path: Path) -> str | None:
    """Read GameTelemetryPassphrase from Star Citizen's attributes.xml in memory. Never logs the value."""
    try:
        if not path.is_file():
            return None
        root = ET.parse(path).getroot()
        for el in root.iter("Attr"):
            if el.get("name") == "GameTelemetryPassphrase":
                val = (el.get("value") or "").strip()
                if val:
                    return val
    except Exception as e:
        log.debug("could not read passphrase xml %s: %s", path.name, e)
    return None


def _running_sc_channel_dir() -> Path | None:
    """StarCitizen/<CHANNEL> folder of the running StarCitizen.exe (process snapshot, no PowerShell)."""
    try:
        import scpaths
        return scpaths.channel_dir_of_exe(scpaths.running_exe_path())
    except Exception:
        return None


def _configured_sc_dir(args) -> str | None:
    """--ptu-dir if given on the command line, else the folder saved in launcher.json (read fresh each time,
    so a change in CONFIG takes effect without restarting the Dash)."""
    v = getattr(args, "ptu_dir", None)
    if v and getattr(args, "ptu_dir_cli", False):
        return v
    try:
        import scpaths
        saved = scpaths.read_saved_dir(HERE)
        if saved:
            return saved
    except Exception:
        pass
    return v or None


def discovered_channel_dirs(args) -> list[tuple[Path, str]]:
    try:
        import scpaths
        return scpaths.discover_channel_dirs(_configured_sc_dir(args))
    except Exception as e:
        log.debug("Star Citizen folder discovery failed: %s", type(e).__name__)
        return []


def _all_passphrase_candidates(args) -> list[tuple[str, str]]:
    """Return ordered, deduplicated (passphrase, source_label) pairs across running SC channel, LIVE, PTU, EPTU."""
    out: list[tuple[str, str]] = []
    seen_pw: set[str] = set()

    def add(pw: str | None, label: str):
        if pw and pw not in seen_pw:
            seen_pw.add(pw)
            out.append((pw, label))

    add((getattr(args, "passphrase", None) or "").strip(), "cli")
    add((os.environ.get("SC_TELEMETRY_PASSPHRASE") or "").strip(), "env")
    pfile = getattr(args, "passphrase_file", None)
    if pfile:
        add(read_passphrase_xml(Path(pfile)), "file")
    if out:
        return out

    dirs: list[tuple[Path, str]] = []
    seen_dirs: set[str] = set()

    def add_dir(d: Path | None, tag: str | None = None):
        if not d:
            return
        k = str(d).lower()
        if k not in seen_dirs:
            seen_dirs.add(k)
            dirs.append((d, tag or d.name.upper()))

    # 1. Currently running StarCitizen.exe channel takes top priority
    add_dir(_running_sc_channel_dir())
    # 2. LIVE first, then configured --ptu-dir, then PTU / EPTU / HOTFIX / TECH-PREVIEW
    cfg_dir = Path(getattr(args, "ptu_dir", None) or DEFAULT_PTU_DIR)
    base = cfg_dir.parent
    add_dir(base / "LIVE", "LIVE")
    add_dir(cfg_dir)
    for ch in ("PTU", "EPTU", "HOTFIX", "TECH-PREVIEW"):
        add_dir(base / ch, ch)
    # 3. saved folder, RSI Launcher libraries and a scan of the fixed drives (custom install locations)
    for d, how in discovered_channel_dirs(args):
        add_dir(d, f"{d.name.upper()}, {how}")

    for d, tag in dirs:
        add(read_passphrase_xml(d / ATTRIBUTES_REL), f"attributes.xml ({tag})")
    return out


def passphrase_files_found(args) -> bool:
    """True if any known channel folder has an attributes.xml that contains a passphrase."""
    return bool(_all_passphrase_candidates(args))


NO_PASSPHRASE_HELP = ("Can't find Star Citizen's telemetry passphrase - make sure Game Telemetry is on "
                      "(Settings > FOIP & Head Tracking > Game Telemetry), then restart Star Citizen. "
                      "If Star Citizen is installed somewhere unusual, set its folder in CONFIG > SC 5.0 TELEMETRY.")


def load_passphrase(args, attempt: int = 0) -> tuple[str | None, str]:
    """Return (passphrase, source_label). The source_label never contains the passphrase value."""
    cands = _all_passphrase_candidates(args)
    if not cands:
        pfile = getattr(args, "passphrase_file", None)
        return (None, "file (missing)") if pfile else (None, "none")
    return cands[attempt % len(cands)]


# --------------------------------------------------------------------------
# Generic protobuf -> python -> flat dotted keys
# --------------------------------------------------------------------------
def _is_repeated(f) -> bool:
    rep = getattr(f, "is_repeated", None)
    if rep is not None:
        return bool(rep)
    return f.label == 3  # LABEL_REPEATED


def _has_presence(f) -> bool:
    hp = getattr(f, "has_presence", None)
    if hp is not None:
        return bool(hp)
    return f.type == f.TYPE_MESSAGE or f.containing_oneof is not None


def _conv(f, v):
    if f.type == f.TYPE_MESSAGE:
        return msg_to_py(v)
    if f.type == f.TYPE_ENUM:
        ev = f.enum_type.values_by_number.get(v)
        return ev.name if ev else v
    if f.type == f.TYPE_BYTES:
        return v.hex()[:64]
    if isinstance(v, float):
        return round(v, 4) if math.isfinite(v) else None
    return v


def msg_to_py(msg) -> dict:
    """Message -> dict. Scalars are always present (0/false included) inside
    a present message; unset sub-messages / oneof members are skipped."""
    out = {}
    for f in msg.DESCRIPTOR.fields:
        val = getattr(msg, f.name)
        if _is_repeated(f):
            mt = f.message_type
            if mt is not None and mt.GetOptions().map_entry:
                vf = mt.fields_by_name["value"]
                out[f.name] = {str(k): _conv(vf, v) for k, v in val.items()}
            else:
                out[f.name] = [_conv(f, v) for v in val]
        else:
            if _has_presence(f) and not msg.HasField(f.name):
                continue
            out[f.name] = _conv(f, val)
    return out


def flatten(obj, prefix: str = "", out: dict | None = None) -> dict:
    if out is None:
        out = {}
    if isinstance(obj, dict):
        for k, v in obj.items():
            flatten(v, f"{prefix}.{k}" if prefix else str(k), out)
    elif isinstance(obj, (list, tuple)):
        for i, v in enumerate(obj):
            flatten(v, f"{prefix}.{i}" if prefix else str(i), out)
    else:
        if isinstance(obj, float):
            obj = round(obj, 4) if math.isfinite(obj) else None
        out[prefix or "value"] = obj
    return out


# --------------------------------------------------------------------------
# Schemaless fallback: decode protobuf wire format by field number
# --------------------------------------------------------------------------
def _rd_varint(b: bytes, i: int):
    v = s = 0
    while True:
        c = b[i]
        i += 1
        v |= (c & 0x7F) << s
        s += 7
        if c < 0x80:
            return v, i


def wire_decode(b: bytes, depth: int = 0):
    """Best-effort decode; raises on garbage so callers can fall back."""
    import struct
    out: dict = {}
    i, n = 0, len(b)
    while i < n:
        tag, i = _rd_varint(b, i)
        fno, wt = tag >> 3, tag & 7
        if fno == 0:
            raise ValueError("field 0")
        if wt == 0:
            v, i = _rd_varint(b, i)
        elif wt == 1:
            v = round(struct.unpack_from("<d", b, i)[0], 4)
            i += 8
        elif wt == 5:
            v = round(struct.unpack_from("<f", b, i)[0], 4)
            i += 4
        elif wt == 2:
            ln, i = _rd_varint(b, i)
            chunk = b[i:i + ln]
            if len(chunk) != ln:
                raise ValueError("truncated")
            i += ln
            v = None
            if depth < 8 and ln:
                try:
                    v = wire_decode(chunk, depth + 1)
                except Exception:
                    v = None
            if v is None:
                try:
                    v = chunk.decode("utf-8")
                    if not v.isprintable():
                        raise ValueError
                except Exception:
                    v = chunk.hex()[:64]
        else:
            raise ValueError(f"wire type {wt}")
        key = f"f{fno}"
        if key in out:  # repeated
            if not isinstance(out[key], list) or not getattr(out[key], "_rep", False):
                lst = _RepList([out[key]])
                out[key] = lst
            out[key].append(v)
        else:
            out[key] = v
    return out


class _RepList(list):
    _rep = True


# --------------------------------------------------------------------------
# Schema loading
# --------------------------------------------------------------------------
class Schema:
    """Descriptor pool + the telemetry service's methods."""

    def __init__(self, pool, service_full_name: str, source: str, version: str | None = None):
        from google.protobuf import message_factory

        self.pool = pool
        self.source = source
        self.version = version
        svc = pool.FindServiceByName(service_full_name)
        self.service = svc.full_name
        self.methods = {}
        for m in svc.methods:
            self.methods[m.name] = dict(
                path=f"/{svc.full_name}/{m.name}",
                req=message_factory.GetMessageClass(m.input_type),
                resp=message_factory.GetMessageClass(m.output_type),
                server_streaming=bool(getattr(m, "server_streaming", False)),
                client_streaming=bool(getattr(m, "client_streaming", False)),
            )

    def describe(self) -> str:
        names = ", ".join(sorted(self.methods)) or "none"
        v = f" v{self.version}" if self.version else ""
        return f"{self.service}{v} from {self.source} (rpcs: {names})"


def _register_well_known():
    # Make google/protobuf/*.proto available for dependency resolution.
    from google.protobuf import (any_pb2, duration_pb2, empty_pb2,  # noqa: F401
                                 struct_pb2, timestamp_pb2, wrappers_pb2)


def pool_from_fdps(fdps) -> "object":
    from google.protobuf import descriptor_pb2, descriptor_pool

    _register_well_known()
    pool = descriptor_pool.DescriptorPool()
    pending = {f.name: f for f in fdps}
    added: set[str] = set()

    def add_dep(name):
        if name in added or name in pending:
            return
        fd = descriptor_pool.Default().FindFileByName(name)
        p = descriptor_pb2.FileDescriptorProto()
        fd.CopyToProto(p)
        for d in p.dependency:
            add_dep(d)
        pool.Add(p)
        added.add(name)

    for f in list(pending.values()):
        for d in f.dependency:
            if d not in pending:
                try:
                    add_dep(d)
                except KeyError:
                    log.warning("schema dependency %s not available", d)
    progress = True
    while pending and progress:
        progress = False
        for name, f in list(pending.items()):
            if all(d in added for d in f.dependency):
                pool.Add(f)
                added.add(name)
                del pending[name]
                progress = True
    if pending:
        # Same-package files merged by sc_make_proto may still reference
        # each other; add whatever is left and let the pool complain.
        for f in pending.values():
            pool.Add(f)
    return pool


def _find_service(fdps) -> str | None:
    best = None
    for f in fdps:
        for s in f.service:
            full = f"{f.package}.{s.name}" if f.package else s.name
            if s.name == SERVICE_NAME:
                return full
            if "telemetry" in s.name.lower() and best is None:
                best = full
    return best


def schema_from_proto(path: Path) -> Schema:
    from google.protobuf import descriptor_pb2
    from grpc_tools import protoc
    try:
        import importlib.resources as ir
        inc = str(ir.files("grpc_tools") / "_proto")
    except Exception:  # pragma: no cover
        import grpc_tools
        inc = str(Path(grpc_tools.__file__).parent / "_proto")
    path = path.resolve()
    with tempfile.TemporaryDirectory() as td:
        out = Path(td) / "schema.pb"
        rc = protoc.main([
            "protoc", f"-I{path.parent}", f"-I{inc}", "--include_imports",
            f"--descriptor_set_out={out}", str(path),
        ])
        if rc != 0 or not out.exists():
            raise RuntimeError(f"protoc failed to compile {path} (exit {rc})")
        fds = descriptor_pb2.FileDescriptorSet.FromString(out.read_bytes())
    fdps = list(fds.file)
    svc = _find_service(fdps)
    if not svc:
        raise RuntimeError(f"no telemetry service found in {path.name}")
    version = None
    head = path.read_text(encoding="utf-8", errors="replace")[:4000]
    for line in head.splitlines():
        if "file version" in line:
            version = line.split("file version", 1)[1].strip().split(" ")[0]
            break
    return Schema(pool_from_fdps(fdps), svc, f"proto file {path.name}", version)


def _load_make_proto():
    """Import the vendored sc_make_proto reader (Windows only)."""
    sys.path.insert(0, str(HERE / "vendor"))
    try:
        import make_proto  # type: ignore
    finally:
        sys.path.pop(0)
    return make_proto


def schema_from_exe(exe_path: str | None = None, save: bool = True) -> Schema | None:
    """Read the telemetry descriptors straight out of StarCitizen.exe."""
    if exe_path is None and os.name != "nt":
        return None
    mp = _load_make_proto()
    exe = exe_path or mp.find_exe_path()
    if not exe:
        return None
    version, files = mp.read_exe(exe)
    if not files:
        raise RuntimeError(f"no telemetry schema inside {exe} (version {version})")
    fdps = list(files.values())
    svc = _find_service(fdps)
    if not svc:
        raise RuntimeError(f"telemetry schema in {exe} has no service")
    if save:
        try:
            SCHEMA_DIR.mkdir(exist_ok=True)
            _, text = mp.build(exe)
            if text:
                out = SCHEMA_DIR / f"sc_telemetry_{version}.proto"
                out.write_text(text, encoding="utf-8")
                log.info("saved schema copy to %s", out)
        except Exception as e:  # saving is a nicety only
            log.debug("could not save .proto copy: %s", e)
    return Schema(pool_from_fdps(fdps), svc, f"StarCitizen.exe ({Path(exe).parent.parent.name})", version)


def _channel_with_metadata(ch, metadata):
    import grpc
    if not metadata:
        return ch

    class _MdInterceptor(grpc.StreamStreamClientInterceptor, grpc.UnaryUnaryClientInterceptor):
        def _inject(self, details):
            md = list(details.metadata or [])
            md.extend(metadata)
            return details._replace(metadata=md) if hasattr(details, "_replace") else details

        def intercept_unary_unary(self, continuation, client_call_details, request):
            return continuation(self._inject(client_call_details), request)

        def intercept_stream_stream(self, continuation, client_call_details, request_iterator):
            return continuation(self._inject(client_call_details), request_iterator)

    return grpc.intercept_channel(ch, _MdInterceptor())


def schema_from_reflection(target: str, metadata=None) -> Schema | None:
    import grpc
    from google.protobuf import descriptor_pool
    try:
        from grpc_reflection.v1alpha.proto_reflection_descriptor_database import \
            ProtoReflectionDescriptorDatabase
    except ImportError:
        return None
    ch = grpc.insecure_channel(target)
    try:
        db = ProtoReflectionDescriptorDatabase(_channel_with_metadata(ch, metadata))
        services = db.get_services()
        svc = next((s for s in services if s.endswith(SERVICE_NAME)), None) or next(
            (s for s in services if "telemetry" in s.lower()), None)
        if not svc:
            return None
        pool = descriptor_pool.DescriptorPool(db)
        return Schema(pool, svc, "gRPC reflection")
    finally:
        ch.close()


# --------------------------------------------------------------------------
# Hub: shared state + websocket fan-out
# --------------------------------------------------------------------------
class Hub:
    def __init__(self):
        self.state: dict = {}
        self.clients: set[web.WebSocketResponse] = set()
        self.status = {"level": "starting", "text": "bridge starting", "since": time.time()}
        self.actions: list[dict] = []
        self.meta: dict = {}
        self._dirty: dict = {}
        self._deleted: set = set()
        self.frames = 0
        self.trigger_handler = None  # async fn(action_id, raw) -> (ok, text)
        self.keys = None  # KeySender or None
        self.manual_mode = None   # dash FLIGHT/MINING toggle, used when the game sends no operatorMode
        self.ore = None   # latest ore scan (oreocr.py) or None
        self.sig = None   # latest radar signature read from the HUD (oreocr.py, signature.enabled)
        self.sig_burst = None   # oreocr: start reading signatures now (tablet SCAN button)
        self.mine = None        # minemode.MineMode: the MINE layout switch (mining-mode key)
        self.game_link = None   # live GameLink instance for native gRPC actions
        self.shutdown_event = None  # asyncio.Event set by POST /api/shutdown

    # -- state -----------------------------------------------------------
    def apply_frame(self, obj: dict, prefix: str = ""):
        """Merge one decoded frame. Each top-level part present in the frame
        replaces that part of the state (handles partial/oneof frames and
        lists that shrink)."""
        self.frames += 1
        for top, val in obj.items():
            top = f"{prefix}.{top}" if prefix else str(top)
            new = flatten(val, top)
            pre = top + "."
            for k in [k for k in self.state if k == top or k.startswith(pre)]:
                if k not in new:
                    del self.state[k]
                    self._deleted.add(k)
                    self._dirty.pop(k, None)
            for k, v in new.items():
                if self.state.get(k, object()) != v or k not in self.state:
                    self.state[k] = v
                    self._dirty[k] = v
                    self._deleted.discard(k)

    def apply_flat(self, flat: dict):
        """Replace the whole state with an already-flattened dict (used by --replay)."""
        self.frames += 1
        for k in [k for k in self.state if k not in flat]:
            del self.state[k]
            self._deleted.add(k)
            self._dirty.pop(k, None)
        for k, v in flat.items():
            if k not in self.state or self.state[k] != v:
                self.state[k] = v
                self._dirty[k] = v
                self._deleted.discard(k)

    def clear_state(self):
        self._deleted.update(self.state.keys())
        self.state.clear()
        self._dirty.clear()

    def set_status(self, level: str, text: str, **extra):
        if self.status.get("text") != text or self.status.get("level") != level:
            log.info("[%s] %s", level, text)
            self.status = {"level": level, "text": text, "since": time.time(), **extra}
            self.broadcast({"type": "status", "status": self.status})

    def set_actions(self, actions: list[dict]):
        if actions != self.actions:
            self.actions = actions
            self.broadcast({"type": "actions", "actions": actions})

    # -- fan-out ---------------------------------------------------------
    def broadcast(self, msg: dict):
        if not self.clients:
            return
        data = json.dumps(msg, separators=(",", ":"), default=str)
        for ws in list(self.clients):
            asyncio.ensure_future(self._send(ws, data))

    async def _send(self, ws, data):
        try:
            await ws.send_str(data)
        except Exception:
            self.clients.discard(ws)

    async def flush_loop(self, hz: float):
        while True:
            await asyncio.sleep(1.0 / hz)
            if self._dirty or self._deleted:
                msg = {"type": "delta", "set": self._dirty, "del": sorted(self._deleted)}
                self._dirty, self._deleted = {}, set()
                self.broadcast(msg)

    def hello(self) -> dict:
        return {"type": "hello", "state": self.state, "status": self.status,
                "actions": self.actions, "meta": self.meta,
                "keybinds": self.keys.describe() if self.keys else {}, "ore": self.ore, "sig": self.sig,
                "minemode": self.mine.snapshot() if self.mine else None, "apex": getattr(self, "apex", None),
                "emotes": emote_groups(),
                "extras": self.extras.snapshot() if getattr(self, "extras", None) else None,
                "vg": self.vg.snapshot() if getattr(self, "vg", None) else None,
                "wingman": self.wingman.status() if getattr(self, "wingman", None) else None,
                "demo": self.demo.status() if getattr(self, "demo", None) else None,
                "qrf": self.qrf.compact() if getattr(self, "qrf", None) else None,
                "shards": hub_shards_snapshot(self),
                "bfs": getattr(self, "bfs", None),
                "qrf_pins": getattr(self, "qrf_pins", None),
                "fps_map_overlay": dict(getattr(self, "fps_map_overlay", None) or {"on": False}),
                "combat": self.combat_snapshot() if hasattr(self, "combat_snapshot") else None,
                "session": self.session_snapshot() if hasattr(self, "session_snapshot") else None,
                "combat_mode": combat_mode_for(self).snapshot()}

    def combat_snapshot(self):
        fn = getattr(self, "_combat_fn", None)
        try:
            return fn() if fn else None
        except Exception:
            return None


# --------------------------------------------------------------------------
# Real game connection
# --------------------------------------------------------------------------
async def port_open(host: str, port: int, timeout: float = 1.0) -> bool:
    try:
        r, w = await asyncio.wait_for(asyncio.open_connection(host, port), timeout)
        w.close()
        try:
            await w.wait_closed()
        except Exception:
            pass
        return True
    except Exception:
        return False


def build_stream_request(schema: Schema, args) -> object:
    from google.protobuf import json_format
    m = schema.methods["TelemetryStream"]
    req = m["req"]()
    if args.request_json:
        json_format.ParseDict(json.loads(args.request_json), req)
        return req
    if args.no_auto_request:
        return req
    # Heuristics for an unknown request shape: subscribe to everything and
    # ask for a sensible update rate. Logged so it can be checked/overridden.
    for f in req.DESCRIPTOR.fields:
        name = f.name.lower()
        try:
            if _is_repeated(f) and f.type == f.TYPE_ENUM:
                vals = [v.number for v in f.enum_type.values if v.number != 0]
                getattr(req, f.name).extend(vals)
            elif f.type in (f.TYPE_FLOAT, f.TYPE_DOUBLE, f.TYPE_UINT32, f.TYPE_INT32,
                            f.TYPE_UINT64, f.TYPE_INT64) and not _is_repeated(f):
                if any(t in name for t in ("hz", "rate", "frequency", "fps")):
                    setattr(req, f.name, type(getattr(req, f.name))(args.rate))
                elif "interval" in name or "period" in name:
                    ms = 1000.0 / args.rate
                    setattr(req, f.name, type(getattr(req, f.name))(ms if "ms" in name else ms / 1000.0))
            elif f.type == f.TYPE_BOOL and not _is_repeated(f):
                if any(t in name for t in ("all", "full", "include", "snapshot")):
                    setattr(req, f.name, True)
        except Exception as e:
            log.debug("auto request field %s skipped: %s", f.name, e)
    return req


def _label_for(action: dict, idx: int) -> str:
    for k in ("display_name", "label", "name", "title", "action_name", "id", "action_id", "key", "action"):
        v = action.get(k)
        if isinstance(v, str) and v:
            return v
    for v in action.values():
        if isinstance(v, str) and v:
            return v
    return f"action {idx}"


class GameLink:
    def __init__(self, hub: Hub, args):
        self.hub = hub
        self.args = args
        self.schema: Schema | None = None
        self.schema_key = None
        self.channel = None
        self.action_msgs: list = []
        self.action_by_name: dict[str, dict] = {}
        self.target = f"{args.game_host}:{args.game_port}"
        self._passphrase: str | None = None
        self._passphrase_src: str = "none"
        self._passphrase_attempt: int = 0
        self._refresh_passphrase()
        hub.trigger_handler = self.trigger
        hub.game_link = self

    def _refresh_passphrase(self, advance: bool = False):
        if advance:
            self._passphrase_attempt += 1
        self._passphrase, self._passphrase_src = load_passphrase(self.args, attempt=self._passphrase_attempt)
        self.hub.meta = {
            **self.hub.meta,
            "passphrase": f"loaded ({self._passphrase_src})" if self._passphrase else f"not set ({self._passphrase_src})",
        }

    def _metadata(self):
        if self._passphrase:
            return [("authorization", f"Bearer {self._passphrase}")]
        return None

    def has_action(self, action_name: str) -> bool:
        return bool(action_name and action_name in self.action_by_name and self.channel is not None)

    # -- schema ------------------------------------------------------------
    def _load_schema_sync(self) -> Schema | None:
        a = self.args
        if a.proto:
            p = Path(a.proto)
            key = ("proto", str(p), p.stat().st_mtime)
            if key != self.schema_key:
                self.schema, self.schema_key = schema_from_proto(p), key
            return self.schema
        # Prefer bundled/saved schema/*.proto before any exe fallback (never touches StarCitizen.exe by default).
        protos = sorted(SCHEMA_DIR.glob("*.proto"), key=lambda p: p.stat().st_mtime, reverse=True)
        if protos:
            p = protos[0]
            key = ("proto", str(p), p.stat().st_mtime)
            if key != self.schema_key:
                self.schema, self.schema_key = schema_from_proto(p), key
            return self.schema
        if not a.no_exe:
            try:
                exe = a.exe
                if exe is None and os.name == "nt":
                    exe = _load_make_proto().find_exe_path()
                if exe:
                    key = ("exe", exe, os.stat(exe).st_mtime)
                    if key != self.schema_key:
                        self.schema, self.schema_key = schema_from_exe(exe), key
                    return self.schema
            except Exception as e:
                log.warning("reading schema from StarCitizen.exe failed: %s", e)
        if not a.no_reflection:
            try:
                s = schema_from_reflection(self.target, metadata=self._metadata())
                if s:
                    self.schema, self.schema_key = s, ("reflection",)
                    return s
            except Exception as e:
                log.debug("reflection unavailable: %s", e)
        return None

    async def ensure_schema(self) -> Schema | None:
        try:
            s = await asyncio.to_thread(self._load_schema_sync)
        except Exception as e:
            log.warning("schema load failed: %s", e)
            self.hub.set_status("warn", f"schema load failed: {e}")
            s = None
        self.hub.meta = {**self.hub.meta, "schema": s.describe() if s else "none (raw field numbers)"}
        return s

    # -- main loop ---------------------------------------------------------
    async def run(self):
        import grpc
        a = self.args
        while True:
            if not await port_open(a.game_host, a.game_port):
                self.hub.set_status(
                    "searching",
                    f"game telemetry not found on {self.target} - retrying every {a.retry:g}s",
                    hint="Start Star Citizen (5.0+ / PTU). If the game is running, enable telemetry "
                         "in the console: server.game.telemetry.enabled 1")
                self.hub.set_actions([])
                await asyncio.sleep(a.retry)
                continue
            schema = await self.ensure_schema()
            self.channel = grpc.aio.insecure_channel(self.target)
            tasks = []
            try:
                if schema and "TelemetryStream" in schema.methods:
                    tasks.append(asyncio.create_task(self.actions_loop(schema)))
                    await self.stream_schema(schema)
                else:
                    await self.stream_raw()
                self.hub.set_status("warn", "telemetry stream ended - reconnecting")
            except grpc.aio.AioRpcError as e:
                code = e.code().name
                if code == "UNAVAILABLE":
                    txt = f"game telemetry not found on {self.target} ({e.details()}) - retrying"
                    lvl = "searching"
                elif code == "UNAUTHENTICATED":
                    detail = (e.details() or "").lower()
                    if not self._passphrase or "no passphrase" in detail or "not ready" in detail:
                        # 5.0 startup race: the game has not written its passphrase yet - keep retrying quietly
                        self._refresh_passphrase()
                        if passphrase_files_found(a):
                            txt = "waiting for the game telemetry passphrase (Star Citizen still starting) - retrying"
                        else:
                            txt = NO_PASSPHRASE_HELP
                        lvl = "searching"
                    else:
                        self._refresh_passphrase(advance=True)
                        txt = "passphrase rejected — check Settings > FOIP > Game Telemetry"
                        lvl = "error"
                elif code == "UNIMPLEMENTED":
                    txt = (f"port {a.game_port} is open but has no telemetry service "
                           f"({e.details()}). Older game build or wrong schema?")
                    lvl = "error"
                else:
                    txt = f"telemetry error {code}: {e.details()} - retrying"
                    lvl = "error"
                self.hub.set_status(lvl, txt)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.exception("telemetry loop error")
                self.hub.set_status("error", f"bridge error: {e} - retrying")
            finally:
                for t in tasks:
                    t.cancel()
                try:
                    await self.channel.close()
                except Exception:
                    pass
                self.channel = None
                self.action_msgs = []
                self.action_by_name = {}
            await asyncio.sleep(a.retry)

    async def stream_schema(self, schema: Schema):
        m = schema.methods["TelemetryStream"]
        req = build_stream_request(schema, self.args)
        from google.protobuf import json_format
        req_txt = json.dumps(json_format.MessageToDict(req, preserving_proto_field_name=True))
        log.info("TelemetryStream request: %s", req_txt)
        self.hub.meta = {**self.hub.meta, "request": req_txt, "mode": "schema"}
        self.hub.set_status("connecting", f"connected to {self.target}, waiting for first frame "
                                          f"(schema: {schema.describe()})")
        md = self._metadata()
        if m["server_streaming"]:
            call = self.channel.unary_stream(m["path"], request_serializer=m["req"].SerializeToString,
                                             response_deserializer=m["resp"].FromString)(req, metadata=md)
            first = True
            async for frame in call:
                if first:
                    self.hub.clear_state()
                    self.hub.set_status("live", f"live - {schema.describe()}")
                    first = False
                self.hub.apply_frame(msg_to_py(frame))
        else:  # unary fallback: poll
            fn = self.channel.unary_unary(m["path"], request_serializer=m["req"].SerializeToString,
                                          response_deserializer=m["resp"].FromString)
            while True:
                frame = await fn(req, timeout=3, metadata=md)
                self.hub.set_status("live", f"live (polling) - {schema.describe()}")
                self.hub.apply_frame(msg_to_py(frame))
                await asyncio.sleep(1.0 / self.args.rate)

    async def stream_raw(self):
        path = self.args.raw_path or f"/{GUESSED_PACKAGE}.{SERVICE_NAME}/TelemetryStream"
        self.hub.meta = {**self.hub.meta, "mode": "raw", "request": "(empty)"}
        self.hub.set_status("connecting", f"no schema - trying raw stream {path}",
                            hint="Put a .proto in the schema folder for named fields")
        ident = lambda b: b  # noqa: E731
        call = self.channel.unary_stream(path, request_serializer=ident, response_deserializer=ident)(
            b"", metadata=self._metadata())
        first = True
        async for raw in call:
            if first:
                self.hub.clear_state()
                self.hub.set_status("live", "live (RAW: field numbers only, no schema loaded)")
                first = False
            try:
                obj = wire_decode(raw)
            except Exception:
                obj = {"undecoded": raw.hex()[:256]}
            self.hub.apply_frame(obj, prefix="raw")

    # -- actions -----------------------------------------------------------
    async def actions_loop(self, schema: Schema):
        m = schema.methods.get("ListTriggerableActions")
        if not m:
            self.hub.meta = {**self.hub.meta, "actions": "not offered by this game build"}
            return
        fn = self.channel.unary_unary(m["path"], request_serializer=m["req"].SerializeToString,
                                      response_deserializer=m["resp"].FromString)
        while True:
            try:
                resp = await fn(m["req"](), timeout=3, metadata=self._metadata())
                msgs = []
                for f in resp.DESCRIPTOR.fields:
                    if _is_repeated(f) and f.type == f.TYPE_MESSAGE:
                        msgs.extend(getattr(resp, f.name))
                    elif _is_repeated(f) and f.type in (f.TYPE_STRING, f.TYPE_ENUM):
                        for v in getattr(resp, f.name):
                            msgs.append((f, v))
                self.action_msgs = msgs
                out = []
                by_name: dict[str, dict] = {}
                for i, am in enumerate(msgs):
                    if isinstance(am, tuple):
                        f, v = am
                        lbl = f.enum_type.values_by_number[v].name if f.type == f.TYPE_ENUM and v in f.enum_type.values_by_number else str(v)
                        out.append({"id": i, "label": lbl, "raw": {f.name: lbl}})
                    else:
                        d = msg_to_py(am)
                        out.append({"id": i, "label": _label_for(d, i), "raw": d})
                        an = d.get("action_name")
                        if isinstance(an, str) and an:
                            by_name[an] = d
                self.action_by_name = by_name
                self.hub.set_actions(out)
                self.hub.meta = {**self.hub.meta, "actions": f"{len(out)} actions listed"}
            except Exception as e:
                log.debug("ListTriggerableActions failed: %s", e)
                self.hub.meta = {**self.hub.meta, "actions": f"list failed: {e}"}
            await asyncio.sleep(self.args.actions_refresh)

    def _build_trigger(self, schema: Schema, action_id, raw):
        from google.protobuf import json_format
        m = schema.methods["TriggerGameAction"]
        req = m["req"]()
        if raw is not None:
            json_format.ParseDict(raw, req)
            return m, req
        am = self.action_msgs[int(action_id)]
        if isinstance(am, tuple):  # list of plain strings / enums
            f, v = am
            for rf in req.DESCRIPTOR.fields:
                if rf.type == f.type and not _is_repeated(rf) and (
                        f.type != f.TYPE_ENUM or rf.enum_type.full_name == f.enum_type.full_name):
                    setattr(req, rf.name, v)
                    return m, req
            raise RuntimeError("cannot map action onto TriggerGameAction request")
        # 1) request field of the same message type as the listed action
        for rf in req.DESCRIPTOR.fields:
            if rf.type == rf.TYPE_MESSAGE and rf.message_type.full_name == am.DESCRIPTOR.full_name:
                if _is_repeated(rf):
                    getattr(req, rf.name).add().CopyFrom(am)
                else:
                    getattr(req, rf.name).CopyFrom(am)
                return m, req
        # 2) copy same-named scalar fields (id, name, ...)
        copied = 0
        for rf in req.DESCRIPTOR.fields:
            af = am.DESCRIPTOR.fields_by_name.get(rf.name)
            if af and af.type == rf.type and not _is_repeated(rf) and rf.type != rf.TYPE_MESSAGE:
                setattr(req, rf.name, getattr(am, af.name))
                copied += 1
        if copied:
            return m, req
        # 3) any id-like string -> first string field of the request
        idval = next((getattr(am, n) for n in ("id", "action_id", "name", "key", "action")
                      if n in am.DESCRIPTOR.fields_by_name
                      and am.DESCRIPTOR.fields_by_name[n].type == am.DESCRIPTOR.fields_by_name[n].TYPE_STRING), None)
        for rf in req.DESCRIPTOR.fields:
            if rf.type == rf.TYPE_STRING and not _is_repeated(rf) and idval:
                setattr(req, rf.name, idval)
                return m, req
        raise RuntimeError("cannot map action onto TriggerGameAction request")

    @staticmethod
    def _format_trigger_resp(d: dict, label: str = "") -> tuple[bool, str]:
        if not d:
            return True, f"{label}: OK" if label else "ok"
        st = d.get("status")
        if isinstance(st, str):
            short = st.replace("TRIGGER_GAME_ACTION_STATUS_", "")
            msg = (d.get("message") or "").strip()
            ok = short == "OK"
            txt = f"{label}: {short}" if label else short
            if msg:
                txt += f" ({msg})"
            return ok, txt
        return True, json.dumps(d)

    async def trigger_action(self, action_name: str, hold_ms: int | None = None) -> tuple[bool, str]:
        s = self.schema
        if not s or "TriggerGameAction" not in s.methods or self.channel is None:
            return False, "TriggerGameAction not available (game not connected or build < 5.0)"
        try:
            m = s.methods["TriggerGameAction"]
            req = m["req"]()
            if "action_name" in req.DESCRIPTOR.fields_by_name:
                setattr(req, "action_name", action_name)
            else:
                for rf in req.DESCRIPTOR.fields:
                    if rf.type == rf.TYPE_STRING and not _is_repeated(rf):
                        setattr(req, rf.name, action_name)
                        break
            if hold_ms is not None and int(hold_ms) > 0 and "hold_ms" in req.DESCRIPTOR.fields_by_name:
                meta = self.action_by_name.get(action_name)
                if meta is None or meta.get("holdable", False) or action_name in HOLDABLE_ACTIONS:
                    setattr(req, "hold_ms", int(hold_ms))
            fn = self.channel.unary_unary(m["path"], request_serializer=m["req"].SerializeToString,
                                          response_deserializer=m["resp"].FromString)
            resp = await fn(req, timeout=3, metadata=self._metadata())
            return self._format_trigger_resp(msg_to_py(resp), action_name)
        except Exception as e:
            return False, f"{type(e).__name__}: {getattr(e, 'details', lambda: e)()}"

    async def trigger(self, action_id, raw=None):
        s = self.schema
        if not s or "TriggerGameAction" not in s.methods or self.channel is None:
            return False, "TriggerGameAction not available (game not connected or build < 5.0)"
        if raw is None and isinstance(action_id, str) and not action_id.isdigit():
            return await self.trigger_action(action_id)
        try:
            m, req = self._build_trigger(s, action_id, raw)
            fn = self.channel.unary_unary(m["path"], request_serializer=m["req"].SerializeToString,
                                          response_deserializer=m["resp"].FromString)
            resp = await fn(req, timeout=3, metadata=self._metadata())
            label = getattr(req, "action_name", "") if "action_name" in req.DESCRIPTOR.fields_by_name else ""
            return self._format_trigger_resp(msg_to_py(resp), label)
        except Exception as e:
            return False, f"{type(e).__name__}: {getattr(e, 'details', lambda: e)()}"


# --------------------------------------------------------------------------
# Demo mode
# --------------------------------------------------------------------------
class Demo:
    """Fake ship + player feed shaped like the reported 5.0 data."""

    ACTIONS = [
        ("toggle_landing_gear", "Landing Gear"), ("toggle_doors", "Doors"),
        ("toggle_flight_assist", "Flight Assist (Coupled)"),
        ("set_master_mode_scm", "Set Master Mode SCM"), ("set_master_mode_nav", "Set Master Mode NAV"),
        ("set_operator_mode_mining", "Set Mining Operator Mode"), ("set_operator_mode_salvage", "Set Salvage Operator Mode"),
        ("set_operator_mode_scanning", "Set Scanning Operator Mode"), ("set_operator_mode_quantum", "Set Quantum Operator Mode"),
        ("toggle_quantum_drive", "Quantum Drive Spool"), ("toggle_quantum_dampener", "Toggle Quantum Dampener"),
        ("toggle_lights", "Headlights"), ("flight_ready", "Flight Ready"),
        ("toggle_power_all", "Toggle Power - All"), ("toggle_power_weapons", "Toggle Power - Weapons"),
        ("toggle_power_shields", "Toggle Power - Shields"), ("toggle_power_thrusters", "Toggle Power - Thrusters"),
        ("toggle_power_coolers", "Toggle Power - Coolers"),
        ("power_weapons_increase", "Weapons - Increase"), ("power_weapons_decrease", "Weapons - Decrease"),
        ("power_shields_increase", "Shields - Increase"), ("power_shields_decrease", "Shields - Decrease"),
        ("power_thrusters_increase", "Engines - Increase"), ("power_thrusters_decrease", "Engines - Decrease"),
        ("power_coolers_increase", "Coolers - Increase"), ("power_coolers_decrease", "Coolers - Decrease"),
        ("power_reset_assignments", "Reset Power Assignments"), ("request_landing", "Request Landing"),
    ]
    MAXP = {"weapons": 4, "shields": 4, "thrusters": 5, "coolers": 3}

    def __init__(self, hub: Hub, rate: float):
        self.hub, self.rate = hub, rate
        self.t0 = time.time()
        self.s = dict(gear=True, doors=False, coupled=True, master="SCM", op="FLIGHT", qt=False, qd=False,
                      lights=True, power=True)
        self.sys_on = {k: True for k in self.MAXP}
        self.alloc = {"weapons": 3, "shields": 3, "thrusters": 4, "coolers": 2}
        self.h2, self.qt_fuel, self.hp, self.o2 = 0.82, 0.64, 1.0, 1.0
        self.ammo = [1200, 1200, 8]
        hub.trigger_handler = self.trigger
        hub.set_actions([{"id": i, "label": lbl, "raw": {"id": aid, "display_name": lbl}}
                         for i, (aid, lbl) in enumerate(self.ACTIONS)])
        hub.meta = {**hub.meta, "schema": "DEMO (fake field names - real names come from your game's .proto)",
                    "mode": "demo", "actions": "demo actions"}

    async def trigger(self, action_id, raw=None):
        aid = self.ACTIONS[int(action_id)][0]
        s = self.s
        simple = {"toggle_landing_gear": "gear", "toggle_doors": "doors", "toggle_flight_assist": "coupled",
                  "toggle_quantum_drive": "qt", "toggle_quantum_dampener": "qd", "toggle_lights": "lights",
                  "toggle_power_all": "power"}
        if aid in simple:
            s[simple[aid]] = not s[simple[aid]]
        elif aid.startswith("set_master_mode_"):
            s["master"] = aid.rsplit("_", 1)[1].upper()
        elif aid.startswith("set_operator_mode_"):
            m = aid.rsplit("_", 1)[1].upper()
            s["op"] = "FLIGHT" if s["op"] == m else m  # toggles like the game's operator modes
        elif aid.startswith("toggle_power_"):
            k = aid.rsplit("_", 1)[1]
            self.sys_on[k] = not self.sys_on[k]
        elif aid.startswith("power_") and aid.endswith(("_increase", "_decrease")):
            k = aid.split("_")[1]
            d = 1 if aid.endswith("increase") else -1
            self.alloc[k] = max(0, min(self.MAXP[k], self.alloc[k] + d))
        elif aid == "power_reset_assignments":
            self.alloc = {"weapons": 3, "shields": 3, "thrusters": 4, "coolers": 2}
        elif aid == "flight_ready":
            s["power"] = True
            self.sys_on = {k: True for k in self.MAXP}
        return True, f"demo: {aid} ok"

    def frame(self) -> dict:
        t = time.time() - self.t0
        s = self.s
        on = lambda k: s["power"] and self.sys_on[k]  # noqa: E731
        cruise = 0 if s["gear"] else (1100 if s["master"] == "NAV" else 215)
        if s["op"] in ("MINING", "SALVAGE"):
            cruise = min(cruise, 40)
        speed = max(0.0, cruise + 25 * math.sin(t / 3) + random.uniform(-2, 2)) if on("thrusters") else 0.0
        self.h2 = max(0.05, self.h2 - speed * 2e-7) if self.h2 > 0.06 else 0.95
        if s["qt"]:
            self.qt_fuel = max(0.0, self.qt_fuel - 0.0008)
        self.hp = min(1.0, max(0.3, self.hp + random.uniform(-0.002, 0.0018)))
        self.o2 = 1.0 if not s["doors"] else max(0.2, self.o2 - 0.0005)
        for i in range(2):
            if random.random() < 0.15:
                self.ammo[i] = max(0, self.ammo[i] - random.randint(1, 6))
        heat = 0.55 + 0.45 * max(0, math.sin(t / 11))
        overheat = heat > 0.93

        def g(c, m):  # Gauge{current,max}
            return {"current": round(c, 3), "max": m}
        pwr = {k: g(self.alloc[k] if on(k) else 0, self.MAXP[k]) for k in self.MAXP}
        pwr.update({"life_support": g(1 if s["power"] else 0, 1), "quantum_drive": g(2 if s["power"] and s["qt"] else 0, 2),
                    "radar": g(1 if s["power"] else 0, 1), "quantum_dampener": g(2 if s["power"] and s["qd"] else 0, 2)})
        sh = 1 if on("shields") else 0
        return {
            "vehicle": {
                "name": "Gatac Hyun",
                "flight_instruments": {
                    "speed": round(speed, 2),
                    "hydrogen_fuel": round(self.h2, 4),
                    "quantum_fuel": round(self.qt_fuel, 4),
                    "flight_assist": s["coupled"],
                    "g_force": round(1 + 0.4 * math.sin(t), 2),
                    "throttle": round(0.5 + 0.5 * math.sin(t / 5), 3),
                },
                "master_mode": s["master"],
                "operator_mode": s["op"],
                "power_on": s["power"],
                "landing_gear": "DEPLOYED" if s["gear"] else "RETRACTED",
                "doors_open": s["doors"],
                "lights_on": s["lights"],
                "quantum_dampener": {"active": s["qd"] and s["power"]},
                "quantum_drive": {"state": "SPOOLING" if s["qt"] else "IDLE", "spool": round((t % 5) / 5 if s["qt"] else 0, 2)},
                "power": pwr,
                "systems_enabled": {k: on(k) for k in self.MAXP},
                "shields": {"front": g(3200 * (0.7 + 0.3 * math.sin(t / 4)) * sh, 3200),
                            "rear": g(3200 * sh, 3200), "left": g(3100 * sh, 3200), "right": g(2900 * sh, 3200)},
                "hull": g(18500 * self.hp, 18500),
                "warning_lights": {"overheat": overheat, "low_fuel": self.h2 < 0.15,
                                   "missile_lock": (int(t) % 40) in range(30, 34),
                                   "hull_breach": self.hp < 0.4, "shields_down": not sh,
                                   "power_failure": not s["power"], "decoupled": not s["coupled"]},
                "cooling": {"temperature": round(heat * 100, 1), "coolers_used": round(heat, 3)},
                "weapons": [
                    {"name": "S3 Ballistic Repeater L", "ammo": g(self.ammo[0], 1200), "heat": round(heat * 0.6, 2)},
                    {"name": "S3 Ballistic Repeater R", "ammo": g(self.ammo[1], 1200), "heat": round(heat * 0.6, 2)},
                    {"name": "Missile Rack S2", "ammo": g(self.ammo[2], 8), "heat": 0.0},
                ],
            },
            "player": {
                "health": g(100 * min(1, self.hp + 0.2), 100), "oxygen": g(100 * self.o2, 100),
                "hunger": round(72 - (t / 60) % 40, 1), "thirst": round(64 - (t / 50) % 40, 1),
                "body_temperature": round(36.8 + 0.3 * math.sin(t / 20), 2),
                "heart_rate": int(72 + 25 * max(0, math.sin(t / 8)) + random.randint(-2, 2)),
            },
            "session": {"frame": int(t * self.rate), "game_time": round(t, 2), "build": "demo-5.0"},
        }

    async def run(self):
        self.hub.set_status("live", "DEMO MODE - fake data, game not connected")
        import apex
        op = os.environ.get("APEX_DEMO_OP", "FLIGHT")
        while True:
            self.hub.apply_frame(apex.demo_frame(time.time() - self.t0, op))
            await asyncio.sleep(1.0 / self.rate)


class Replay:
    """Mock feed built from a real /api/state snapshot (e.g. dev/sample_state_hyun.json):
    replays the exact field names/values the game sent, with small live-looking changes."""

    def __init__(self, hub: Hub, path: str, rate: float, cycle_alerts: bool = False):
        self.hub, self.path, self.rate, self.cycle = hub, Path(path), max(1.0, min(rate, 20.0)), cycle_alerts
        self.base = self.load(self.path)

    @staticmethod
    def load(path: Path) -> dict:
        text = path.read_text(encoding="utf-8-sig")
        try:
            d = json.loads(text)
            st = d.get("state", d) if isinstance(d, dict) else {}
            if st:
                return dict(st)
        except ValueError:
            pass
        # truncated snapshot: salvage every complete "key": value pair after "state"
        import re
        part = text[text.find('"state"'):] if '"state"' in text else text
        out = {}
        for k, v in re.findall(r'"([A-Za-z0-9_.]+)":\s*("(?:[^"\\]|\\.)*"|-?[0-9][0-9.eE+-]*|true|false|null)', part):
            try:
                out[k] = json.loads(v)
            except ValueError:
                pass
        out.pop("state", None)
        return out

    def frame(self, t: float) -> dict:
        st = dict(self.base)
        def jit(key, fn):
            if isinstance(st.get(key), (int, float)) and not isinstance(st.get(key), bool) and abs(st[key]) < 1e37:
                st[key] = fn(st[key])
        p = "vehicle.state.flight.instruments."
        jit(p + "speed", lambda v: round(max(0.0, v + 0.6 * math.sin(t / 3) + random.uniform(-0.05, 0.05)), 4))
        jit(p + "heading", lambda v: round((v + 2 * math.sin(t / 9)) % 360, 4))
        jit(p + "hydrogen_fuel", lambda v: round(max(0.0, v - t * 0.0002), 4))
        jit(p + "vertical_speed_indicator", lambda v: round(v + 0.3 * math.sin(t / 4), 3))
        jit(p + "g_meter.current", lambda v: round(abs(v + 0.15 * math.sin(t / 2)), 3))
        jit("actor.vitals.heart_rate", lambda v: round(v + 3 * math.sin(t / 6), 2))
        if self.cycle and int(t) % 12 < 4:   # show what a red (MAJOR) light looks like
            k = "vehicle.state.annunciators.hit"
            if k in st:
                st[k] = "ANNUNCIATOR_STATE_MAJOR_ON"
        return st

    async def run(self):
        self.hub.meta["mode"] = "replay"
        self.hub.meta["actions"] = "not offered by this game build"
        self.hub.set_status("live", f"REPLAY of a real game snapshot ({self.path.name}, {len(self.base)} fields) - game not connected")
        t0 = time.time()
        while True:
            self.hub.apply_flat(self.frame(time.time() - t0))
            await asyncio.sleep(1.0 / self.rate)


# --------------------------------------------------------------------------
# Web server
# --------------------------------------------------------------------------
def lan_ips() -> list[str]:
    ips = []
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("192.168.0.1", 9))  # no packet is sent
        ips.append(s.getsockname()[0])
        s.close()
    except Exception:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip not in ips and not ip.startswith("127."):
                ips.append(ip)
    except Exception:
        pass
    return ips or ["127.0.0.1"]


def ensure_cert(ips: list[str]) -> tuple[Path, Path]:
    """Self-signed certificate for --https (kept in ./certs, re-made when the PC's IPs change)."""
    d = HERE / "certs"
    crt, key, sans_f = d / "sc-dash.crt", d / "sc-dash.key", d / "sans.txt"
    sans = sorted(set(ips) | {"127.0.0.1"})
    if crt.exists() and key.exists() and sans_f.exists() and sans_f.read_text().strip() == ",".join(sans):
        return crt, key
    try:
        import datetime
        import ipaddress
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import ec
        from cryptography.x509.oid import NameOID
    except ImportError:
        raise SystemExit("--https needs the 'cryptography' package. Install it once with:\n"
                         "    .venv\\Scripts\\python.exe -m pip install cryptography\n"
                         "then run start.bat --https again.")
    d.mkdir(exist_ok=True)
    k = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "SC-DASH (self-signed)")])
    now = datetime.datetime.now(datetime.timezone.utc)
    alt = [x509.DNSName("localhost"), x509.DNSName(socket.gethostname())] + [x509.IPAddress(ipaddress.ip_address(i)) for i in sans]
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(k.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(days=1))
            .not_valid_after(now + datetime.timedelta(days=800))
            .add_extension(x509.SubjectAlternativeName(alt), critical=False)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .sign(k, hashes.SHA256()))
    key.write_bytes(k.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL,
                                    serialization.NoEncryption()))
    crt.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    sans_f.write_text(",".join(sans))
    return crt, key


def dash_mode_kind_key(bind: str) -> str | None:
    """A keybinds.json button name -> toggle (mining cycle), salvage_toggle, exit, or None."""
    from minemode import DASH_EXIT_KEYS, DASH_MINE_KEYS, DASH_SALVAGE_KEYS, DASH_SCAN_KEYS
    if bind in DASH_MINE_KEYS:
        return "toggle"
    if bind in DASH_SALVAGE_KEYS:
        return "salvage_toggle"
    if bind in DASH_SCAN_KEYS:
        return "scan_toggle"
    if bind in DASH_EXIT_KEYS:
        return "exit"
    return None


def dash_mode_kind_action(hub: "Hub", data: dict) -> tuple[str | None, str]:
    """A game action sent from the dash (TriggerGameAction) -> (kind, label)."""
    from minemode import action_kind
    raw = data.get("raw") or {}
    act = next((a for a in hub.actions if str(a.get("id")) == str(data.get("id"))), {})
    label = " ".join(str(x) for x in (act.get("label"), (act.get("raw") or {}).get("id"),
                                       raw.get("id") if isinstance(raw, dict) else raw,
                                       raw.get("display_name") if isinstance(raw, dict) else "") if x)
    return action_kind(label), str(act.get("label") or label)


async def minemode_loop(hub: "Hub", args):
    """Watch the mining-mode bind (read-only) and follow the seat in the telemetry."""
    import minemode
    w, tap, notes = None, None, []
    if not args.no_mine_key:
        try:
            w, tap, notes = await asyncio.to_thread(minemode.build, {"actionmaps": args.actionmaps or ""})
        except Exception as e:
            notes = [f"mining-mode watcher failed: {e}"]
    for n in notes:
        log.info("mining-mode key: %s", n)
    hub.meta["mine_trigger"] = ("from your mining-mode key: " + ", ".join(b.describe() for b in w.binds)) if w else \
        ("off (--no-mine-key)" if args.no_mine_key else "mining-mode key not watched (" + (notes[-1] if notes else "?") + ")")
    if w:
        asyncio.create_task(minemode.watch(hub.mine, w, tap))
    while True:                     # vehicle picks the cycle table; leaving the seat returns to normal
        loc = hub.state.get("actor.state.locomotion")
        hub.mine.vehicle_name(hub.state.get("vehicle.state.class_name"), hub.state.get("vehicle.state.name"))
        hub.mine.seat(loc if isinstance(loc, str) else None)
        await asyncio.sleep(0.5)


def set_native_dash(hub, delta: int):
    """A native (never-activating) Edge window connected/disconnected: with it, focus never leaves the game,
    so 'auto' refocus becomes 'off' and the focus guard stops handing focus back (no focus bounces)."""
    keys = getattr(hub, "keys", None)
    hub.native_dash = max(0, getattr(hub, "native_dash", 0) + delta)
    if keys is not None:
        keys.native_dash = hub.native_dash
    focus = getattr(hub, "focus", None)
    if focus is not None:
        focus.handback = (keys.effective_refocus() != "off") if keys is not None else not hub.native_dash
    hub.meta["native_dash"] = hub.native_dash
    log.info("native dash clients: %d (refocus %s)", hub.native_dash,
             keys.effective_refocus() if keys is not None else "n/a")


def emote_groups() -> list:
    import dashmodel as dm
    return [[g, [list(it) for it in items]] for g, items in dm.EMOTE_GROUPS]


def hub_shards_snapshot(hub):
    fn = getattr(hub, "shards_snapshot", None)
    try:
        return fn() if fn is not None else None
    except Exception:
        return None



# --------------------------------------------------------------------------
# COMBAT MODE: one-button Apex Combat Flight pre-flight toggle (FLIGHT view)
# --------------------------------------------------------------------------
COMBAT_STEP_S = 0.07          # gap between TriggerGameAction calls so SC processes each one
_CM_FS = "vehicle.state.flight.settings."

# key, label, telemetry paths, combat target, gRPC toggle action, words for ON / restored
COMBAT_ITEMS = (
    ("coupled", "Coupled", (_CM_FS + "ifcs_coupled.active", _CM_FS + "ifcsCoupled.active"), False,
     "v_ifcs_vector_decoupling_toggle", "Decoupled", "Coupled"),
    ("gsafe", "G-Safe", (_CM_FS + "ifcs_g_safe.active", _CM_FS + "ifcsGSafe.active"), False,
     "v_ifcs_toggle_gforce_safety", "G-Safe OFF", "G-Safe"),
    ("lag_pip", "Weapon Pip", ("weapons.settings.use_lag_pips", "weapons.settings.useLagPips"), False,
     "v_weapon_pip_toggle_lead_lag", "Lead Pip", "Lag Pip"),
    ("gimbals_locked", "Gimbals", ("weapons.settings.gimbals_locked", "weapons.settings.gimbalsLocked"), True,
     "v_weapon_gimbals_state_toggle", "Fixed", "Gimbals"),
    ("speed_limiter", "Speed Limiter", (_CM_FS + "ifcs_speed_limiter.active", _CM_FS + "ifcsSpeedLimiter.active"), False,
     "v_ifcs_speed_limiter_toggle", "Spd Lim OFF", "Spd Lim"),
    ("prox_assist", "Proximity Assist", (_CM_FS + "ifcs_proximity_assist.active", _CM_FS + "ifcsProximityAssist.active"), False,
     "v_ifcs_proximity_assist_toggle", "Prox OFF", "Prox"),
)
_CM_BY_KEY = {it[0]: it for it in COMBAT_ITEMS}
_CM_VERIFIED = ("coupled", "gsafe", "lag_pip", "gimbals_locked")     # always telemetry-checked
_CM_NO_READBACK = ("speed_limiter", "prox_assist")                   # checked too when telemetry reports them
_CM_CRUISE_DEFAULT = {"coupled": True, "gsafe": True}                # used on exit when there is no saved snapshot


def _cm_demo_active(hub) -> bool:
    d = getattr(hub, "demo", None)
    try:
        return bool(d is not None and d.status().get("active"))
    except Exception:
        return False


class CombatMode:
    """COMBAT MODE state + the telemetry-checked toggle sequence.

    ON : remember the pilot's current settings (prior), then flip only what differs from the
         Apex Combat setup (Decoupled, G-Safe OFF, Lead Pip, Gimbals Fixed, Speed Limiter OFF,
         Proximity Assist OFF).
    OFF: put back the saved prior settings (only the ones that differ now)."""

    def __init__(self, hub: "Hub", step_s: float = COMBAT_STEP_S):
        self.hub = hub
        self.step_s = step_s
        self.enabled = False
        self.prior: dict | None = None
        self.changed_on: dict = {}        # key -> value Combat Mode set it to (entry)
        self.blind_flips: dict = {}       # no-readback keys flipped on entry while telemetry had no value
        self.demo_vals: dict = {}         # simulated settings while Demo feeds (path -> value)
        self.last_text = ""
        self.lock = asyncio.Lock()

    # -- telemetry ---------------------------------------------------------
    def read(self, key):
        st = self.hub.state or {}
        for p in _CM_BY_KEY[key][2]:
            v = st.get(p)
            if isinstance(v, bool):
                return v
        return None

    def snapshot(self) -> dict:
        return {"enabled": self.enabled, "text": self.last_text,
                "settings": {it[0]: self.read(it[0]) for it in COMBAT_ITEMS}}

    def publish(self):
        try:
            self.hub.broadcast({"type": "combat_mode", "combat_mode": self.snapshot()})
        except Exception:
            pass

    # -- demo simulation ---------------------------------------------------
    def apply_demo_overlay(self):
        """Demo regenerates its frame every tick, so re-apply the simulated toggle results."""
        if not self.demo_vals or not _cm_demo_active(self.hub):
            if self.demo_vals and not _cm_demo_active(self.hub):
                self.demo_vals = {}
            return
        st = self.hub.state
        if not any(k.startswith("vehicle.") for k in st):
            return                                   # demo pilot is on foot: no ship telemetry
        for p, v in self.demo_vals.items():
            if p.startswith("weapons.") or p in st or p.replace(".active", ".enabled") in st:
                if st.get(p) != v:
                    st[p] = v
                    self.hub._dirty[p] = v

    def _demo_seed(self):
        # demo frames carry no weapon settings: start from the cruise picture (gimbals free, lag pip)
        for p, v in (("weapons.settings.gimbals_locked", False), ("weapons.settings.use_lag_pips", True)):
            self.demo_vals.setdefault(p, v)
        self.apply_demo_overlay()

    # -- actions -----------------------------------------------------------
    async def _fire(self, action: str) -> tuple[bool, str]:
        hub = self.hub
        if _cm_demo_active(hub):
            return True, "demo"
        gl = getattr(hub, "game_link", None)
        ex = getattr(hub, "extras", None)
        tele_ok = ex is None or (ex.settings.data["actions"].get("enabled", True) and ex.action_allowed(action))
        if tele_ok and gl is not None and gl.has_action(action):
            return await gl.trigger_action(action)
        return False, f"{action}: unavailable (5.0 telemetry not connected)"

    def _simulate(self, key, value):
        if _cm_demo_active(self.hub):
            self.demo_vals[_CM_BY_KEY[key][2][0]] = value

    async def _set_to(self, key, want: bool, cur, changed: list, failed: list) -> bool:
        it = _CM_BY_KEY[key]
        ok, why = await self._fire(it[4])
        if self.step_s > 0:
            await asyncio.sleep(self.step_s)
        if not ok:
            failed.append(f"{it[1]} ({why})")
            return False
        new = want if cur is None else (not cur)
        self._simulate(key, new)
        changed.append(key)
        return True

    @staticmethod
    def _word(key, value: bool) -> str:
        it = _CM_BY_KEY[key]
        if key == "coupled":
            return "Coupled" if value else "Decoupled"
        if key == "lag_pip":
            return "Lag Pip" if value else "Lead Pip"
        if key == "gimbals_locked":
            return "Fixed" if value else "Gimbals Free"
        base = {"gsafe": "G-Safe", "speed_limiter": "Spd Lim", "prox_assist": "Prox"}[key]
        return f"{base} {'ON' if value else 'OFF'}"

    # -- toggle ------------------------------------------------------------
    async def set(self, enabled=None) -> dict:
        async with self.lock:
            want = (not self.enabled) if enabled is None else bool(enabled)
            if want == self.enabled:
                txt = "COMBAT MODE " + ("ON" if want else "OFF") + " · already " + ("on" if want else "off")
                return {"ok": True, "enabled": self.enabled, "changed": [], "skipped": [], "failed": [],
                        "text": txt, "combat_mode": self.snapshot()}
            res = await (self._turn_on() if want else self._turn_off())
            res["combat_mode"] = self.snapshot()
            self.publish()
            return res

    async def _turn_on(self) -> dict:
        if _cm_demo_active(self.hub):
            self._demo_seed()
        prior = {it[0]: self.read(it[0]) for it in COMBAT_ITEMS}
        changed, skipped, failed = [], [], []
        self.changed_on, self.blind_flips = {}, {}
        for it in COMBAT_ITEMS:
            key, target = it[0], it[3]
            cur = prior[key]
            if cur is None and key in _CM_NO_READBACK:
                # no telemetry readback: flip once on entry, remember it so exit flips it back
                if await self._set_to(key, target, None, changed, failed):
                    self.blind_flips[key] = True
                    self.changed_on[key] = target
                continue
            if cur is None:
                skipped.append(f"{it[1]} (no telemetry)")
                continue
            if cur == target:
                skipped.append(f"{it[1]} already {self._word(key, target)}")
                continue
            if await self._set_to(key, target, cur, changed, failed):
                self.changed_on[key] = target
        if failed and not changed:
            self.last_text = "COMBAT MODE not changed · " + "; ".join(failed)
            return {"ok": False, "enabled": False, "changed": [], "skipped": skipped, "failed": failed,
                    "text": self.last_text, "error": self.last_text}
        self.prior = prior
        self.enabled = True
        words = [self._word(k, self.changed_on[k]) for k in self.changed_on]
        self.last_text = "COMBAT ON" + (" · " + ", ".join(words) if words else " · already set")
        if failed:
            self.last_text += " · failed: " + "; ".join(failed)
        return {"ok": not failed, "enabled": True, "changed": changed, "skipped": skipped, "failed": failed,
                "text": self.last_text}

    async def _turn_off(self) -> dict:
        if _cm_demo_active(self.hub):
            self.apply_demo_overlay()
        prior = self.prior
        changed, skipped, failed = [], [], []
        restored: dict = {}
        for it in COMBAT_ITEMS:
            key = it[0]
            cur = self.read(key)
            if prior is None:
                if key in _CM_CRUISE_DEFAULT:
                    want = _CM_CRUISE_DEFAULT[key]
                elif key in self.changed_on or key in self.blind_flips:
                    want = not self.changed_on.get(key, it[3])
                else:
                    skipped.append(f"{it[1]} unchanged by Combat Mode")
                    continue
            else:
                want = prior.get(key)
                if want is None:
                    if key in self.blind_flips:
                        want = not it[3]
                    else:
                        skipped.append(f"{it[1]} (no saved state)")
                        continue
            if cur is None and key in _CM_NO_READBACK:
                # no readback: flip back only if Combat Mode flipped it on entry and it is still there
                if key in self.blind_flips and key in self.changed_on:
                    if await self._set_to(key, want, None, changed, failed):
                        restored[key] = want
                else:
                    skipped.append(f"{it[1]} not flipped by Combat Mode")
                continue
            if cur is None:
                if key in self.changed_on:
                    if await self._set_to(key, want, None, changed, failed):
                        restored[key] = want
                else:
                    skipped.append(f"{it[1]} (no telemetry)")
                continue
            if cur == want:
                skipped.append(f"{it[1]} already {self._word(key, want)}")
                continue
            if await self._set_to(key, want, cur, changed, failed):
                restored[key] = want
        if failed and not changed:
            # nothing restored and every attempt failed: stay ON so the pilot can retry
            self.last_text = "COMBAT MODE still ON · " + "; ".join(failed)
            return {"ok": False, "enabled": True, "changed": [], "skipped": skipped, "failed": failed,
                    "text": self.last_text, "error": self.last_text}
        self.enabled = False
        self.prior = None
        self.changed_on, self.blind_flips = {}, {}
        words = [self._word(k, restored[k]) for k in restored]
        self.last_text = "COMBAT MODE OFF" + (" · restored " + ", ".join(words) if words else " · nothing to restore")
        if failed:
            self.last_text += " · failed: " + "; ".join(failed)
        return {"ok": not failed, "enabled": False, "changed": changed, "skipped": skipped, "failed": failed,
                "text": self.last_text}


def combat_mode_for(hub: "Hub") -> CombatMode:
    cm = getattr(hub, "combat_mode", None)
    if cm is None:
        cm = hub.combat_mode = CombatMode(hub)
        orig = hub.apply_frame

        def apply_frame(obj, prefix: str = ""):
            orig(obj, prefix)
            cm.apply_demo_overlay()
        hub.apply_frame = apply_frame
    return cm


async def _power_preset_send(hub: "Hub", data: dict) -> tuple[bool, str]:
    """Send one queued preset step exactly as the websocket handler would have sent it."""
    if data.get("type") == "action":
        act_name = str(data.get("action_name", "")).strip()
        fb_bind = str(data.get("fallback_bind") or "").strip()
        gl = getattr(hub, "game_link", None)
        ex = getattr(hub, "extras", None)
        tele_ok = ex is None or (ex.settings.data["actions"].get("enabled", True)
                                 and ex.action_allowed(act_name))
        if tele_ok and gl is not None and gl.has_action(act_name):
            ok, text = await gl.trigger_action(act_name, hold_ms=data.get("hold_ms"))
        elif fb_bind and hub.keys is not None:
            ok, text = await hub.keys.press(fb_bind, 1)
        else:
            ok, text = False, f"{act_name}: unavailable (5.0 telemetry not connected)"
        log.info("action %s -> ok=%s (%s)", act_name, ok, text)
        return ok, text
    bind = str(data.get("bind", ""))
    if hub.keys is None:
        return False, "keypress fallback is off"
    return await hub.keys.press(bind, 1)


def power_pacer_for(hub: "Hub"):
    """Bridge-side pacing / reordering / single-run lock for power preset recalls (see power_presets.PresetPacer)."""
    pacer = getattr(hub, "power_pacer", None)
    if pacer is None:
        import power_presets as pp

        async def sender(m):
            return await _power_preset_send(hub, m)
        pacer = hub.power_pacer = pp.PresetPacer(sender)
    return pacer



def _ask_native_to_show(timeout: float = 2.6) -> dict:
    """Ask the native dash to show itself and wait for its ack."""
    import uuid
    nonce = uuid.uuid4().hex
    req = HERE / ".dash_show_request"
    ack_path = HERE / ".dash_show_ack"
    try:
        ack_path.unlink()
    except OSError:
        pass
    try:
        req.write_text(json.dumps({"nonce": nonce}), encoding="utf-8")
    except OSError:
        return {}
    end = time.time() + timeout
    while time.time() < end:
        try:
            data = json.loads(ack_path.read_text(encoding="utf-8"))
        except Exception:
            data = None
        if isinstance(data, dict) and str(data.get("nonce") or "") == nonce:
            return data
        time.sleep(0.15)
    return {}


def shield_faces_actions():
    import shield_faces
    return set(shield_faces.SHIELD_ACTIONS.values())


def shield_faces_binds():
    import shield_faces
    return shield_faces.SHIELD_BIND_NAMES


def make_app(hub: Hub) -> web.Application:
    combat_mode_for(hub)
    def set_native(delta):
        set_native_dash(hub, delta)

    async def ws_handler(request):
        ws = web.WebSocketResponse(heartbeat=20)
        await ws.prepare(request)
        native = False
        hub.clients.add(ws)
        peer = str(request.remote or "")
        if peer and peer not in ("127.0.0.1", "::1", "::ffff:127.0.0.1", "localhost"):
            hub.lan_client_seen = True
        await ws.send_str(json.dumps(hub.hello(), default=str))
        try:
            async for msg in ws:
                if msg.type != WSMsgType.TEXT:
                    continue
                try:
                    data = json.loads(msg.data)
                except ValueError:
                    continue
                if data.get("type") == "trigger" and hub.trigger_handler:
                    kind, label = dash_mode_kind_action(hub, data)
                    if kind and hub.mine:
                        hub.mine.dash_begin()
                    ok, text = await hub.trigger_handler(data.get("id"), data.get("raw"))
                    if kind and hub.mine:
                        hub.mine.dash_end(kind, ok, label)
                    await ws.send_str(json.dumps({"type": "action_result", "id": data.get("id"),
                                                  "ok": ok, "text": text}))
                elif data.get("type") == "action":
                    _paced = await power_pacer_for(hub).feed(data)
                    if _paced is not None:
                        await ws.send_str(json.dumps({"type": "action_result", "id": data.get("action_name"),
                                                      "bind": data.get("fallback_bind") or None,
                                                      "ok": _paced[0], "text": _paced[1]}))
                        continue
                    act_name = str(data.get("action_name", "")).strip()
                    hold_ms = data.get("hold_ms")
                    fb_bind = str(data.get("fallback_bind") or "").strip()
                    gl = getattr(hub, "game_link", None)
                    ex = getattr(hub, "extras", None)
                    tele_ok = ex is None or (ex.settings.data["actions"].get("enabled", True)
                                             and ex.action_allowed(act_name))
                    if tele_ok and gl is not None and gl.has_action(act_name):
                        ok, text = await gl.trigger_action(act_name, hold_ms=hold_ms)
                    elif fb_bind and hub.keys is not None:
                        ok, text = await hub.keys.press(fb_bind, 1)
                    else:
                        ok, text = False, f"{act_name}: unavailable (5.0 telemetry not connected)"
                    if (not ok) and (act_name in shield_faces_actions() or fb_bind in shield_faces_binds()):
                        import shield_faces
                        text = shield_faces.not_sent(text)
                    log.info("action %s -> ok=%s (%s)", act_name, ok, text)
                    await ws.send_str(json.dumps({"type": "action_result", "id": act_name, "bind": fb_bind or None,
                                                  "ok": ok, "text": text}))
                elif data.get("type") == "emote":
                    from keysender import send_chat_command
                    ok, text = await send_chat_command(hub.keys, data.get("cmd"), vg=getattr(hub, "vg", None))
                    await ws.send_str(json.dumps({"type": "emote_result", "cmd": data.get("cmd"), "ok": ok,
                                                  "text": text, **({} if ok else {"error": text})}))
                elif data.get("type") == "key":
                    _paced = await power_pacer_for(hub).feed(data)
                    if _paced is not None:
                        await ws.send_str(json.dumps({"type": "action_result", "id": None,
                                                      "bind": str(data.get("bind", "")),
                                                      "ok": _paced[0], "text": _paced[1]}))
                        continue
                    bind = str(data.get("bind", ""))
                    times = int(data.get("times") or 1)
                    grpc_act = BIND_TO_GRPC_ACTION.get(bind) if times == 1 else None
                    gl = getattr(hub, "game_link", None)
                    ex = getattr(hub, "extras", None)
                    if ex is not None and not ex.settings.data["actions"].get("enabled", True):
                        grpc_act = None
                    if grpc_act and gl is not None and gl.has_action(grpc_act):
                        kind = dash_mode_kind_key(bind)
                        if kind and hub.mine:
                            hub.mine.dash_begin()
                        ok, text = await gl.trigger_action(grpc_act)
                        if kind and hub.mine:
                            hub.mine.dash_end(kind, ok, grpc_act)
                    elif hub.keys is None:
                        ok, text = False, "keypress fallback is off"
                    else:
                        kind = dash_mode_kind_key(bind)
                        if kind and hub.mine:
                            hub.mine.dash_begin()
                        ok, text = await hub.keys.press(bind, times)
                        if kind and hub.mine:     # dry-run sends nothing to the game: don't switch the layout
                            hub.mine.dash_end(kind, ok and not str(text).startswith("dry-run"), bind)
                    await ws.send_str(json.dumps({"type": "action_result", "id": None, "bind": bind,
                                                  "ok": ok, "text": text}))
                elif data.get("type") == "minemode_set":
                    ok = bool(hub.mine)
                    if ok:
                        hub.mine.set(bool(data.get("on")), str(data.get("why") or "dash MINE layout")[:60], "manual")
                    await ws.send_str(json.dumps({"type": "action_result", "id": None, "bind": "minemode", "ok": ok,
                                                  "text": ("mining mode " + ("ON" if hub.mine.on else "OFF")) if ok else
                                                  "mining-mode tracking is off"}))
                elif data.get("type") == "minemode_cycle":
                    ok = bool(hub.mine)
                    if ok:
                        hub.mine.cycle("dash long-press resync", "resync")
                    mode = (hub.mine.mode if ok else "normal").upper()
                    await ws.send_str(json.dumps({"type": "action_result", "id": None, "bind": "minemode", "ok": ok,
                                                  "text": (f"dash thinks {mode} (resync; game key not sent)") if ok else
                                                  "mining-mode tracking is off"}))
                elif data.get("type") == "sig_scan":
                    ok = bool(hub.sig_burst and hub.sig_burst("tablet"))
                    await ws.send_str(json.dumps({"type": "action_result", "id": None, "bind": "scan", "ok": ok,
                                                  "text": "reading the HUD for scan signatures" if ok else
                                                  "signature reader is off (start the bridge with --ore-ocr)"}))
                elif data.get("type") == "betty_pitch" and getattr(hub, "apex_ctl", None):
                    # direct form: {"type": "betty_pitch", "semitones": -4} (optional "test": true plays a preview)
                    ok, text = await hub.apex_ctl.handle({**data, "type": "apex", "cmd": "betty_pitch"})
                    await ws.send_str(json.dumps({"type": "action_result", "id": None, "bind": "apex", "ok": ok,
                                                  "text": text}))
                    if ok:
                        try:
                            msg = hub.apex_ctl.tick()
                            hub.apex = msg
                            hub.broadcast(msg)          # updated Betty state (pitch_st) to every dash
                        except Exception:
                            pass
                elif data.get("type") == "betty_fx" and getattr(hub, "apex_ctl", None):
                    # direct form: {"type": "betty_fx", "fx": [...] | "legacy string"} or {"type": "betty_fx", "toggle": "robot"}
                    ok, text = await hub.apex_ctl.handle({**data, "type": "apex", "cmd": "betty_fx"})
                    await ws.send_str(json.dumps({"type": "action_result", "id": None, "bind": "apex", "ok": ok,
                                                  "text": text}))
                    if ok:
                        try:
                            msg = hub.apex_ctl.tick()
                            hub.apex = msg
                            hub.broadcast(msg)          # updated Betty state (fx layer list) to every dash
                        except Exception:
                            pass
                elif data.get("type") == "apex" and getattr(hub, "apex_ctl", None):
                    ok, text = await hub.apex_ctl.handle(data)
                    await ws.send_str(json.dumps({"type": "action_result", "id": None, "bind": "apex", "ok": ok,
                                                  "text": text}))
                elif data.get("type") == "fps_map_overlay_state":
                    # Edge native dash reports whether the in-game FPS minimap overlay is showing
                    hub.fps_map_overlay = {"on": bool(data.get("on")), "auto_foot": bool(data.get("auto_foot")),
                                           "native": True}
                    hub.broadcast({"type": "fps_map_overlay_state", **hub.fps_map_overlay})
                elif data.get("type") == "client":
                    if data.get("native") and not native:
                        native = True
                        set_native(+1)
                    await ws.send_str(json.dumps({"type": "action_result", "id": None, "bind": "client", "ok": True,
                                                  "text": "native dash attached (refocus "
                                                  + (hub.keys.effective_refocus() if hub.keys else "n/a") + ")"}))
                elif data.get("type") == "sync_controls":
                    res = await sync_controls(hub, data)
                    await ws.send_str(json.dumps({"type": "sync_controls_result", **res}, default=str))
                elif data.get("type") == "ping":
                    await ws.send_str(json.dumps({"type": "pong", "t": data.get("t")}))
        finally:
            hub.clients.discard(ws)
            if native:
                set_native(-1)
        return ws

    async def index(request):
        return web.FileResponse(WEB_DIR / "apex.html", headers={"Cache-Control": "no-cache"})

    async def classic(request):
        return web.FileResponse(WEB_DIR / "index.html", headers={"Cache-Control": "no-cache"})

    async def mapping(request):
        p = HERE / "mapping.json"
        if p.exists():
            return web.FileResponse(p, headers={"Cache-Control": "no-cache"})
        return web.json_response({})

    async def state(request):
        return web.json_response({"status": hub.status, "meta": hub.meta, "frames": hub.frames,
                                  "actions": hub.actions, "state": hub.state,
                                  "combat_mode": combat_mode_for(hub).snapshot()})

    app = web.Application()
    app.router.add_get("/", index)
    app.router.add_get("/classic", classic)
    app.router.add_get("/manifest.json", lambda r: web.FileResponse(WEB_DIR / "manifest.json"))
    app.router.add_get("/ws", ws_handler)
    app.router.add_get("/mapping.json", mapping)
    app.router.add_get("/api/state", state)
    if getattr(hub, "extras", None) is None:          # extras module unavailable: still serve built-in packs
        async def locales_fallback(request):
            try:
                import i18n
                return web.json_response(i18n.api_payload("auto"))
            except Exception as e:
                return web.json_response({"language": "auto", "resolved": "en", "available": [], "packs": {}, "error": str(e)})
        app.router.add_get("/api/locales", locales_fallback)

    async def ore(request):
        return web.json_response(hub.ore or {"state": "off"})
    app.router.add_get("/api/ore", ore)

    async def signatures(request):
        # editable table for the tablet's signature number pad (signatures.json next to bridge.py)
        p = Path(__file__).resolve().parent / "signatures.json"
        try:
            return web.Response(text=p.read_text(encoding="utf-8-sig"), content_type="application/json",
                                headers={"Cache-Control": "no-cache"})
        except FileNotFoundError:
            return web.json_response({"types": []}, status=404)
    app.router.add_get("/signatures.json", signatures)

    async def shutdown(request):
        peer = request.remote or ""
        if peer not in ("127.0.0.1", "::1", "::ffff:127.0.0.1") or "X-Forwarded-For" in request.headers:
            return web.json_response({"ok": False, "error": "shutdown allowed from loopback only"}, status=403)
        log.info("shutdown requested via /api/shutdown from %s", peer)
        try:   # tell the launcher this is QUIT DASH, not an UPDATE DASH restart
            (Path(__file__).resolve().parent / ".dash_quit").write_text("quit", encoding="utf-8")
        except OSError:
            pass
        hub.broadcast({"type": "shutdown"})
        ev = getattr(hub, "shutdown_event", None)
        if ev is not None:
            asyncio.get_running_loop().call_soon(ev.set)
        return web.json_response({"ok": True, "text": "shutting down"})

    app.router.add_post("/api/shutdown", shutdown)

    async def emote_post(request):
        from keysender import send_chat_command
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"ok": False, "error": "bad json"}, status=400)
        cmd = body.get("cmd") if isinstance(body, dict) else None
        ok, text = await send_chat_command(getattr(hub, "keys", None), cmd, vg=getattr(hub, "vg", None))
        return web.json_response({"ok": ok, "cmd": cmd, "text": text, **({} if ok else {"error": text})})

    app.router.add_post("/api/emote", emote_post)

    # ---- Standalone NAV (/showlocation clipboard, read-only) + custom POIs
    async def chat_toggle_post(request):
        """NAV 'CHAT' button: tap the in-game chat toggle (F12 by default, keybinds.json toggle_chat)
        with a 50 ms hold, through the same safe keypress path (focus check / dry-run) as other binds."""
        keys = getattr(hub, "keys", None)
        if keys is None:
            return web.json_response({"ok": False, "error": "keypress fallback is off"})
        bind = "toggle_chat"
        if bind not in getattr(keys, "binds", {}):
            try:
                from keysender import parse_combo
                keys.binds[bind] = {"keys": parse_combo("f12"), "label": "f12", "hold": False, "taps": 1,
                                    "verified": False}
            except Exception:
                pass
        ok, text = await keys.press(bind, tap_ms=50)
        return web.json_response({"ok": ok, "bind": bind, "text": text, **({} if ok else {"error": text})})

    def _vg_or_503():
        vg = getattr(hub, "vg", None)
        if vg is None:
            return None, web.json_response({"ok": False, "error": "NAV unavailable"}, status=503)
        return vg, None

    async def vg_get(request):
        vg, err = _vg_or_503()
        if err:
            return err
        return web.json_response({"ok": True, "vg": vg.snapshot()}, headers={"Cache-Control": "no-store"})

    async def _body(request):
        try:
            b = await request.json()
        except Exception:
            return {}
        return b if isinstance(b, dict) else {}

    async def vg_overlay(request):
        return web.json_response({"ok": False, "error": "Dash NAV is standalone; use VerseGuide Desktop's own overlays"},
                                 status=409)

    async def vg_reconnect(request):
        vg, err = _vg_or_503()
        if err:
            return err
        return web.json_response({"ok": True, "vg": vg.snapshot()})

    async def vg_settings(request):
        vg, err = _vg_or_503()
        if err:
            return err
        return web.json_response({"ok": True, "settings": vg.public_settings(), "vg": vg.snapshot()})

    def _ping_lock():
        lk = getattr(hub, "_nav_ping_lock", None)
        if lk is None:
            lk = hub._nav_ping_lock = asyncio.Lock()
        return lk

    async def radar_ping(hub) -> tuple[bool, str, str]:
        """Manual NAV PING: fire the pilot's own in-game radar ping action (v_invoke_ping).
        Never opens or types into chat. SC 5.0 TriggerGameAction first, then the keypress fallback
        using the keyboard bind for v_invoke_ping from the player's actionmaps (default Tab)."""
        gl = getattr(hub, "game_link", None)
        ex = getattr(hub, "extras", None)
        tele_ok = ex is None or ex.settings.data["actions"].get("enabled", True)
        why = ""
        if tele_ok and gl is not None and gl.has_action("v_invoke_ping"):
            ok, text = await gl.trigger_action("v_invoke_ping", hold_ms=150)
            if ok:
                return True, "Radar ping sent (v_invoke_ping)", "sc_api"
            why = text
        keys = getattr(hub, "keys", None)
        if keys is not None and getattr(keys, "active", False):
            combo = await asyncio.to_thread(_radar_ping_keyboard_combo)
            if combo:
                binds = getattr(keys, "binds", None)
                if isinstance(binds, dict):
                    try:
                        from keysender import parse_combo
                        binds["radar_ping"] = {"keys": parse_combo(combo), "hold": False, "taps": 1,
                                               "label": combo, "verified": False}
                    except Exception as e:
                        return False, f"Radar ping keybind '{combo}' not usable ({e})", "none"
                ok, text = await keys.press("radar_ping", 1)
                if ok:
                    return True, f"Radar ping sent ({combo})", "keybind"
                why = text
        return False, "Radar ping not sent: " + (why or "Star Citizen 5.0 telemetry not connected and no keybind fallback"), "none"

    def _radar_ping_keyboard_combo() -> str:
        try:
            import inputwatch as iw
            binds, _prod, _notes = iw.resolve_binds({"actions": ["v_invoke_ping"]})
            for b in binds:
                if b.startswith("kb"):
                    combo = b.split("_", 1)[1].strip().lower()
                    if combo:
                        return combo
        except Exception:
            pass
        return "tab"

    async def nav_radar_ping_post(request):
        async with _ping_lock():
            hub._nav_ping_t = time.monotonic()
            ok, text, via = await radar_ping(hub)
        return web.json_response({"ok": ok, "cmd": "v_invoke_ping", "via": via, "text": text,
                                  **({} if ok else {"error": text})})

    async def showlocation_post(request):
        # NAV never opens chat: the legacy /showlocation endpoint now fires the radar ping action instead.
        return await nav_radar_ping_post(request)

    async def nav_pos_fix_post(request):
        """Manual-only NAV POS FIX: sends /showlocation into Star Citizen chat so the clipboard
        watcher captures planetary lat/lon coordinates. Never runs automatically."""
        vg, err = _vg_or_503()
        if err:
            return err
        keys = getattr(hub, "keys", None)
        if keys is None or not getattr(keys, "active", False):
            return _nav_reply(vg, False, "POS FIX needs keypress fallback active while Star Citizen is focused")
        async with _ping_lock():
            hub._nav_ping_t = time.monotonic()
            import verseguide as vgm
            ok, text = await vgm.send_showlocation(keys, vg)
        return _nav_reply(vg, ok, text, cmd="showlocation")

    def _nav_reply(vg, ok, text, status_bad=400, **extra):
        vg._dirty = False
        return web.json_response({"ok": ok, "text": text, **({} if ok else {"error": text}), **extra,
                                  "vg": vg.snapshot()}, status=200 if ok else status_bad)

    async def nav_poi_post(request):
        vg, err = _vg_or_503()
        if err:
            return err
        ok, text, poi = vg.add_poi(await _body(request))
        return _nav_reply(vg, ok, text, poi=poi)

    async def nav_target_post(request):
        vg, err = _vg_or_503()
        if err:
            return err
        body = await _body(request)
        ok, text = vg.target_request(body)
        return _nav_reply(vg, ok, text, status_bad=404)

    async def nav_poi_db_refresh(request):
        vg, err = _vg_or_503()
        if err:
            return err
        ok, text = await asyncio.to_thread(vg.refresh_poi_db)
        return _nav_reply(vg, ok, text, status_bad=502)

    async def nav_maps_get(request):
        vg, err = _vg_or_503()
        if err:
            return err
        maps = await asyncio.to_thread(vg.maps)
        root = vg.maps_dir().resolve()
        out = {}
        for k, pth in sorted(maps.items()):
            try:
                out[k] = str(pth.relative_to(root)).replace("\\", "/")
            except ValueError:
                continue
        return web.json_response({"ok": True, "maps": out, "count": len(out)}, headers={"Cache-Control": "no-store"})

    async def nav_map_get(request):
        import verseguide as vgm
        vg, err = _vg_or_503()
        if err:
            return err
        raw = request.match_info.get("body", "")
        if not raw or len(raw) > 80 or "." in raw or "/" in raw or "\\" in raw or "\x00" in raw or "%" in raw:
            return web.json_response({"ok": False, "error": "bad body"}, status=404)
        pth = vg.map_for(raw)
        if pth is None:
            return web.json_response({"ok": False, "error": "no map for that body"}, status=404)
        root = vg.maps_dir().resolve()
        try:
            rp = pth.resolve()
            rp.relative_to(root)
        except (OSError, ValueError):
            return web.json_response({"ok": False, "error": "bad map path"}, status=404)
        if not rp.is_file() or rp.suffix.lower() not in vgm.MAP_EXTS:
            return web.json_response({"ok": False, "error": "no map for that body"}, status=404)
        st = rp.stat()
        etag = f'"{st.st_mtime_ns:x}-{st.st_size:x}"'
        headers = {"Content-Type": vgm.MAP_TYPES[rp.suffix.lower()], "Cache-Control": "no-cache",
                   "ETag": etag, "X-Content-Type-Options": "nosniff"}
        if request.headers.get("If-None-Match") == etag:
            return web.Response(status=304, headers=headers)
        return web.Response(body=rp.read_bytes(), headers=headers)

    async def nav_poi_delete(request):
        vg, err = _vg_or_503()
        if err:
            return err
        ok, text = vg.delete_poi(request.match_info.get("id", ""))
        return _nav_reply(vg, ok, text, status_bad=404)

    async def nav_autoping_post(request):
        vg, err = _vg_or_503()
        if err:
            return err
        body = await _body(request)
        ok, text = vg.set_autoping(body.get("interval_s") if "interval_s" in body else None)
        if ok:
            hub.broadcast({"type": "verseguide", "vg": vg.snapshot()})
        return _nav_reply(vg, ok, text)

    async def nav_trail_clear_post(request):
        vg, err = _vg_or_503()
        if err:
            return err
        ok, text = vg.clear_trail()
        hub.broadcast({"type": "verseguide", "vg": vg.snapshot()})
        return _nav_reply(vg, ok, text)

    async def nav_clipboard_post(request):
        vg, err = _vg_or_503()
        if err:
            return err
        body = await _body(request)
        ok, text = vg.ingest_pasted(body.get("text"))
        return _nav_reply(vg, ok, text)

    app.router.add_get("/api/verseguide", vg_get)
    app.router.add_post("/api/verseguide/overlay", vg_overlay)
    app.router.add_post("/api/verseguide/reconnect", vg_reconnect)
    app.router.add_post("/api/verseguide/settings", vg_settings)
    app.router.add_post("/api/showlocation", showlocation_post)
    app.router.add_post("/api/nav/radar-ping", nav_radar_ping_post)
    app.router.add_post("/api/nav/pos-fix", nav_pos_fix_post)
    app.router.add_post("/api/chat-toggle", chat_toggle_post)
    app.router.add_post("/api/nav/poi", nav_poi_post)
    app.router.add_post("/api/nav/target", nav_target_post)
    app.router.add_delete("/api/nav/poi/{id}", nav_poi_delete)
    app.router.add_post("/api/nav/poi/{id}/delete", nav_poi_delete)   # same, for clients that only POST
    app.router.add_post("/api/nav/clipboard", nav_clipboard_post)
    app.router.add_post("/api/nav/autoping", nav_autoping_post)
    app.router.add_post("/api/nav/trail/clear", nav_trail_clear_post)
    app.router.add_post("/api/nav/poi-db/refresh", nav_poi_db_refresh)
    app.router.add_get("/api/nav/maps", nav_maps_get)
    app.router.add_get("/api/nav/map/{body}", nav_map_get)

    # Power Level Presets shared with the native dash (power_presets.json). GET reads; POST saves one slot.
    async def power_presets_get(request):
        import power_presets as pp
        store = pp.PowerPresets()
        store.load()
        ship = request.query.get("ship", "")
        return web.json_response({"ok": True, "ship": pp.normalize_ship(ship), "scope": store.scope_key(ship),
                                  "has_ship": store.has_ship(ship), "step_delay_ms": store.step_delay_ms,
                                  "slots": store.slots_for(ship), "default_slots": store.slots_for(ship, "DEFAULT"),
                                  "data": store.data}, headers={"Cache-Control": "no-cache"})

    async def power_presets_post(request):
        import power_presets as pp
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"ok": False, "error": "bad json"}, status=400)
        n = str(body.get("slot", ""))
        if n not in pp.SLOTS or not isinstance(body.get("data"), dict):
            return web.json_response({"ok": False, "error": "slot must be 1, 2 or 3 with data"}, status=400)
        store = pp.PowerPresets()
        store.load()
        scope = body.get("scope") if body.get("scope") in ("ship", "DEFAULT") else None
        saved = store.set_slot(str(body.get("ship") or ""), n, body["data"], scope=scope, save=True)
        return web.json_response({"ok": True, "slot": n, "saved": saved})

    app.router.add_get("/api/power_presets", power_presets_get)
    app.router.add_post("/api/power_presets", power_presets_post)

    # ---- optional Wingman AI bridge + Star Comms launcher (wingman_bridge.py); never affects standalone Dash
    class _WM:
        def __getattr__(self, name):          # resolved per request: the bridge object is created after make_app()
            w = getattr(hub, "wingman", None)
            if w is None:
                raise AttributeError(name)
            return getattr(w, name)
    WM = _WM()

    async def wingman_status(request):
        import wingman_bridge as wb
        if getattr(hub, "wingman", None) is None:
            st = {"enabled": False, "connected": False, "auto_mute_betty": True, "speaking": False,
                  "last_wingman": "", "last_line": "", "wingmen": []}
        else:
            st = dict(WM.status())
        st["skill_installed"] = wb.wingman_skill_installed()
        return web.json_response(st, headers={"Cache-Control": "no-store"})

    async def wingman_config(request):
        if getattr(hub, "wingman", None) is None:
            return web.json_response({"ok": False, "error": "Wingman bridge unavailable"}, status=503)
        body = await _body(request)
        return web.json_response({"ok": True, "wingman": WM.update_config(body)})

    async def wingman_control(request):
        if getattr(hub, "wingman", None) is None:
            return web.json_response({"ok": False, "error": "Wingman bridge unavailable"}, status=503)
        body = await _body(request)
        res = await WM.control(str(body.get("action") or ""), body.get("text") or "", body.get("wingman") or "")
        return web.json_response(res, status=200 if res.get("ok") else 409)

    async def nav_status(request):
        """Compact read-only NAV summary (used by the optional Wingman AI skill)."""
        vg, err = _vg_or_503()
        if err:
            return err
        snap = vg.snapshot()
        spot = snap.get("spot") or {}
        route = snap.get("route") or {}
        guide = snap.get("guide") or {}
        tgt = route.get("to") if route.get("active") else None
        def poi(q):
            return {k: q.get(k) for k in ("id", "name", "body", "lat", "lon", "scar", "distance_text", "bearing_deg", "type")
                    if q.get(k) is not None}
        return web.json_response({
            "ok": True,
            "body": snap.get("body"),
            "has_fix": bool(spot),
            "lat": spot.get("lat_deg"), "lon": spot.get("lon_deg"), "scar": spot.get("scar"),
            "fix_age_s": spot.get("age_s"), "status": (snap.get("link") or {}).get("hint"),
            "heading_deg": snap.get("heading_deg"),
            "target": ({"name": tgt.get("name"), "body": route.get("body_name"), "scar": tgt.get("scar"),
                        "bearing_deg": guide.get("bearing_deg"), "distance_text": guide.get("distance_text"),
                        "instruction": guide.get("instruction"), "eta_text": guide.get("eta_text")} if tgt else None),
            "pois": [poi(q) for q in (snap.get("pois") or [])],
            "nearby": [poi(q) for q in (snap.get("nearby") or [])],
        }, headers={"Cache-Control": "no-store"})

    async def power_preset_apply(request):
        """Ask the Edge (native) dash to recall a saved power preset by slot number or label/name."""
        import power_presets as pp
        body = await _body(request)
        want = str(body.get("name") or body.get("slot") or "").strip()
        if not want:
            return web.json_response({"ok": False, "error": "name required"}, status=400)
        store = pp.PowerPresets()
        store.load()
        ship = str(body.get("ship") or hub.state.get("vehicle.state.name") or "")
        slots = store.slots_for(ship)
        slot = None
        if want in pp.SLOTS:
            slot = want
        else:
            w = want.lower()
            aliases = {"combat": "cmbt", "shield": "shld", "shields": "shld", "navigation": "nav", "travel": "nav"}
            w2 = aliases.get(w, w)
            for n, sl in slots.items():
                lab_ = str(sl.get("label") or "").lower()
                if lab_ and (lab_ == w or lab_ == w2):
                    slot = n
                    break
            if slot is None:
                for n, sl in slots.items():
                    lab_ = str(sl.get("label") or "").lower()
                    if lab_ and (lab_.startswith(w2) or w2.startswith(lab_)):
                        slot = n
                        break
            if slot is None and w in ("1", "one", "first"):
                slot = "1"
        if slot is None:
            names = ", ".join(f"{n} ({sl.get('label')})" for n, sl in slots.items())
            return web.json_response({"ok": False, "error": f"no power preset called {want!r}; saved: {names}"}, status=404)
        if not getattr(hub, "native_dash", 0):
            return web.json_response({"ok": False, "slot": slot, "error": "the Edge dash window is not open, so the preset cannot be applied"},
                                     status=409)
        hub.broadcast({"type": "power_preset_apply", "slot": slot})
        return web.json_response({"ok": True, "slot": slot, "label": slots[slot].get("label"),
                                  "text": f"Applied power preset {slots[slot].get('label') or slot}"})

    async def launch_starcomms(request):
        try:
            import wingman_bridge as wb
            res = await asyncio.to_thread(wb.launch_starcomms)
        except Exception as e:
            res = {"ok": False, "method": "none", "error": f"Could not start Star Comms ({type(e).__name__})"}
        return web.json_response(res)

    async def launch_status(request):
        try:
            import wingman_bridge as wb
            st = dict(wb.starcomms_status())
            st["auto_launch_starcomms"] = bool(st.get("auto_launch", False))
            try:
                md = HERE / "maps"
                st["map_count"] = sum(1 for q in md.rglob("*") if q.is_file() and q.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp")) if md.is_dir() else 0
            except Exception:
                st["map_count"] = 0
            return web.json_response(st)
        except Exception:
            return web.json_response({"ok": False})

    app.router.add_get("/api/wingman/status", wingman_status)
    app.router.add_post("/api/wingman/config", wingman_config)
    app.router.add_post("/api/wingman/control", wingman_control)
    app.router.add_get("/api/nav/status", nav_status)
    app.router.add_post("/api/power_presets/apply", power_preset_apply)
    app.router.add_post("/api/launch/starcomms", launch_starcomms)
    app.router.add_get("/api/launch/status", launch_status)
    # ---- tablet/phone pairing QR + OBS overlay URL, and runtime Demo/Simulator mode
    async def lan_info(request):
        import qr_svg
        ips = [ip for ip in lan_ips() if not ip.startswith("127.")]
        port = int(getattr(getattr(hub, "args", None), "port", 8765) or 8765)
        url = f"http://{ips[0] if ips else '127.0.0.1'}:{port}/"
        local = f"http://127.0.0.1:{port}/"
        fb = getattr(hub, "port_fallback_from", None)
        note = "" if not fb else (f"Apex Dash is using port {port} this time, because another app is using {fb}. "
                                  "If a tablet or phone was paired before, scan this QR code again.")
        return web.json_response({"url": url, "obs_url": local + "?obs=1", "obs_lan_url": url + "?obs=1",
                                  "port": port, "default_port": 8765, "port_note": note,
                                  "svg": qr_svg.qr_svg(url), "matrix": qr_svg.qr_matrix(url)},
                                 headers={"Cache-Control": "no-store"})

    async def whoami(request):
        try:
            version = (HERE / "VERSION").read_text(encoding="utf-8").strip()
        except OSError:
            version = ""
        return web.json_response({"app": "apex-dash", "pid": os.getpid(), "root": str(HERE), "version": version,
                                  "port": int(getattr(hub.args, "port", 8765) or 8765)},
                                 headers={"Cache-Control": "no-store"})

    async def show_dash(request):
        """A second launch asks the running Dash to bring its window to the front (loopback only)."""
        peer = request.remote or ""
        if peer not in ("127.0.0.1", "::1", "localhost"):
            return web.json_response({"ok": False}, status=403)
        try:
            import apex_instance
            n = await asyncio.to_thread(apex_instance.focus_dash_windows)
        except Exception:
            n = 0
        ack = await asyncio.to_thread(_ask_native_to_show)
        visible = bool(ack.get("visible")) if isinstance(ack, dict) else False
        if not visible and n:
            visible = True
        return web.json_response({"ok": bool(visible), "visible": bool(visible), "windows": n, "ack": bool(ack)})

    async def setup_status(request):
        """CONFIG > SETUP checklist: folder, Game Telemetry, phone/tablet address, Discord (plain status only)."""
        import setup_checklist
        import scpaths
        import dash_extras
        try:
            folder = await asyncio.to_thread(scpaths.folder_status, HERE)
        except Exception:
            folder = {}
        chans = []
        try:
            ex = getattr(hub, "extras", None)
            if ex is not None:
                chans = await asyncio.to_thread(dash_extras.telemetry_cfg_status, ex.extra_dir())
        except Exception:
            chans = []
        st = hub.status if isinstance(hub.status, dict) else {}
        live = st.get("level") == "live" and "DEMO" not in str(st.get("text") or "").upper()
        ips = [ip for ip in lan_ips() if not ip.startswith("127.")]
        port = int(getattr(getattr(hub, "args", None), "port", 8765) or 8765)
        lan = f"http://{ips[0]}:{port}/" if ips else ""
        q = {}
        try:
            if getattr(hub, "qrf", None) is not None:
                q = hub.qrf.public_status()
        except Exception:
            q = {}
        return web.json_response(setup_checklist.build(folder, chans, live, lan, q),
                                 headers={"Cache-Control": "no-store"})

    async def setup_wizard_get(request):
        """First-run wizard: whether to show it, plus live setup status."""
        import setup_wizard
        import setup_checklist
        import scpaths
        import dash_extras
        try:
            folder = await asyncio.to_thread(scpaths.folder_status, HERE)
        except Exception:
            folder = {}
        chans = []
        try:
            ex = getattr(hub, "extras", None)
            if ex is not None:
                chans = await asyncio.to_thread(dash_extras.telemetry_cfg_status, ex.extra_dir())
        except Exception:
            chans = []
        st = hub.status if isinstance(hub.status, dict) else {}
        live = st.get("level") == "live" and "DEMO" not in str(st.get("text") or "").upper()
        ips = [ip for ip in lan_ips() if not ip.startswith("127.")]
        port = int(getattr(getattr(hub, "args", None), "port", 8765) or 8765)
        lan = f"http://{ips[0]}:{port}/" if ips else ""
        q = {}
        try:
            if getattr(hub, "qrf", None) is not None:
                q = hub.qrf.public_status()
        except Exception:
            q = {}
        status = setup_checklist.build(folder, chans, live, lan, q)
        folder_found = bool((status.get("steps") or {}).get("folder", {}).get("ok"))
        tele_on = bool((status.get("steps") or {}).get("telemetry", {}).get("ok"))
        decision = await asyncio.to_thread(setup_wizard.should_show, HERE, folder_found, tele_on)
        betty = {}
        try:
            raw = json.loads((HERE / "betty.json").read_text(encoding="utf-8-sig"))
            if isinstance(raw, dict):
                betty = {"voice": raw.get("voice"), "muted": bool(raw.get("muted", False))}
        except Exception:
            betty = {}
        lan_client = bool(getattr(hub, "lan_client_seen", False))
        invite = ""
        try:
            invite = setup_checklist.tester_invite()
        except Exception:
            invite = ""
        old_folder = ""
        try:
            import apex_userdata
            if apex_userdata.is_installer_install(HERE) and not apex_userdata.personal_items(HERE):
                found = await asyncio.to_thread(apex_userdata.find_old_folders, HERE)
                old_folder = found[0]["path"] if found else ""
        except Exception:
            old_folder = ""
        decision.update({
            "ok": True,
            "old_folder": old_folder,
            "status": status,
            "lan_client": lan_client,
            "betty": betty,
            "complete": setup_wizard.step_completion(status, lan_client, betty.get("voice")),
            "steps": setup_wizard.wizard_steps(invite),
            "tester_invite": invite,
        })
        return web.json_response(decision, headers={"Cache-Control": "no-store"})

    async def setup_wizard_post(request):
        """Mark the first-run wizard finished (DONE, or closed after the last step)."""
        import setup_wizard
        try:
            body = await request.json()
        except Exception:
            body = {}
        if not isinstance(body, dict):
            body = {}
        if body.get("import_settings"):
            # First-run wizard: copy settings from an old zip folder (never overwrites files already here).
            import apex_userdata
            peer = request.remote or ""
            if peer not in ("127.0.0.1", "::1", "::ffff:127.0.0.1") or "X-Forwarded-For" in request.headers:
                return web.json_response({"ok": False, "message": "Import is only available on the PC."}, status=403)
            src = str(body.get("import_settings") or "")
            res = await asyncio.to_thread(apex_userdata.import_settings, Path(src), HERE)
            return web.json_response(res, headers={"Cache-Control": "no-store"})
        if body.get("done", True):
            res = await asyncio.to_thread(setup_wizard.mark_done, HERE)
        else:
            res = await asyncio.to_thread(setup_wizard.should_show, HERE)
        res["ok"] = True
        return web.json_response(res, headers={"Cache-Control": "no-store"})

    async def sc_folder_get(request):
        import scpaths
        st = await asyncio.to_thread(scpaths.folder_status, HERE)
        found = await asyncio.to_thread(discovered_channel_dirs, hub.args)
        st.update({"ok": True, "saved": scpaths.manual_dir(HERE) or "",
                   "found": [{"channel": d.name, "path": str(d), "how": how} for d, how in found]})
        return web.json_response(st, headers={"Cache-Control": "no-store"})

    def _repoint_gamelog():
        gl = getattr(hub, "gamelog", None)
        if gl is not None:
            try:
                gl._settings_seen = None     # forces a re-discover on the next poll
                gl.poll()
            except Exception:
                pass

    async def sc_folder_post(request):
        peer = request.remote or ""
        if peer not in ("127.0.0.1", "::1", "localhost"):
            return web.json_response({"ok": False, "message": "Set the Star Citizen folder on the Dash PC."}, status=403)
        import scpaths
        body = await _body(request)
        body = body if isinstance(body, dict) else {}
        action = str(body.get("action") or "save")
        if action == "reset":
            res = await asyncio.to_thread(scpaths.reset_dir, HERE)
        else:
            path = str(body.get("path") or "").strip()
            if action == "browse":
                picked = await asyncio.to_thread(scpaths.browse_dialog, path or None)
                if not picked:
                    st = await asyncio.to_thread(scpaths.folder_status, HERE)
                    st.update({"ok": False, "message": "No folder picked."})
                    return web.json_response(st)
                path = picked
            res = await asyncio.to_thread(scpaths.save_dir, path, HERE)
        if res.get("ok"):
            gl = getattr(hub, "game_link", None)
            if gl is not None:
                try:
                    gl._refresh_passphrase()
                except Exception:
                    pass
            await asyncio.to_thread(_repoint_gamelog)
        st = await asyncio.to_thread(scpaths.folder_status, HERE)
        st.update(res)
        return web.json_response(st)

    async def demo_get(request):
        d = getattr(hub, "demo", None)
        return web.json_response({"ok": d is not None, "demo": d.status() if d else {"enabled": False, "active": False}})

    async def demo_post(request):
        d = getattr(hub, "demo", None)
        if d is None:
            return web.json_response({"ok": False, "error": "demo not available"}, status=503)
        try:
            body = await request.json()
        except Exception:
            body = {}
        want = (not d.enabled) if "enabled" not in body else bool(body.get("enabled"))
        st = d.set_enabled(want)
        return web.json_response({"ok": True, "demo": st})

    async def setup_guide_get(request):
        import setup_guide
        return web.json_response(setup_guide.guide(), headers={"Cache-Control": "no-store"})

    app.router.add_get("/api/setup-guide", setup_guide_get)

    # ---- Discord QRF / MAYDAY panic button + 1-click add-on setup (qrf.py, wingman_bridge.py helpers)
    def _qrf():
        q = getattr(hub, "qrf", None)
        if q is None:
            import qrf as qrfm
            q = hub.qrf = qrfm.QrfManager()
        return q

    def _vg_snap():
        vg = getattr(hub, "vg", None)
        try:
            return vg.snapshot() if vg is not None else None
        except Exception:
            return None

    async def qrf_status(request):
        return web.json_response(_qrf().public_status(), headers={"Cache-Control": "no-store"})

    async def qrf_config(request):
        body = await _body(request)
        res = _qrf().update_config(body)
        hub.broadcast({"type": "qrf", "qrf": _qrf().compact()})
        return web.json_response(res, status=200 if res.get("ok") else 400)

    async def qrf_login(request):
        """Start Connect Discord: returns the org relay login URL (opens the PC browser if open_browser)."""
        body = await _body(request)
        port = int(getattr(getattr(hub, "args", None), "port", 8765) or 8765)
        res = _qrf().start_login(port)
        if res.get("ok") and body.get("open_browser"):
            import webbrowser
            try:
                res["opened"] = bool(await asyncio.to_thread(webbrowser.open, res["url"]))
            except Exception:
                res["opened"] = False
        res.pop("state", None)
        return web.json_response(res, status=200 if res.get("ok") else 400)

    async def qrf_callback(request):
        """Discord/relay sends the browser here on 127.0.0.1 after the member clicks Authorize."""
        import html as _html
        q = request.query
        res = _qrf().complete_login(q.get("token", ""), q.get("user", ""), q.get("state", ""))
        hub.broadcast({"type": "qrf", "qrf": _qrf().compact()})
        ok = bool(res.get("ok"))
        user = _html.escape(str(res.get("discord_user") or q.get("user") or "member"))
        title = f"Connected to Apex QRF as {user} — you can close this tab." if ok else "QRF login failed"
        msg = "" if ok else _html.escape(str(res.get("error") or "Please try CONNECT DISCORD again."))
        col = "#3dff9a" if ok else "#ff6b6b"
        page = (f'<!doctype html><html><head><meta charset="utf-8"><title>{title}</title></head>'
                f'<body style="margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;'
                f'background:#070d14;color:#d6e6f5;font:18px system-ui,Segoe UI,sans-serif"><div style="max-width:560px;'
                f'padding:32px;border:1px solid #1e3a52;border-radius:10px;background:#0b1622;text-align:center">'
                f'<h2 style="color:{col}">{title}</h2><p>{msg}</p></div></body></html>')
        return web.Response(text=page, content_type="text/html", status=200 if ok else 400,
                            headers={"Cache-Control": "no-store"})

    async def qrf_send(request):
        body = await _body(request)
        res = await _qrf().send_alert(dict(hub.state), _vg_snap(), test=bool(body.get("test")),
                                      note=str(body.get("note") or "")[:300], combat=hub.combat_snapshot(),
                                      shard=hub_shards_snapshot(hub),
                                      status_hint=str(body.get("status") or ""))
        hub.broadcast({"type": "qrf", "qrf": _qrf().compact()})
        if res.get("ok") and not body.get("test"):
            # also drop a QRF pin on every orgmate's NAV / mini radar (Org Relay beacon, 15 min)
            pin = await _publish_qrf_pin()
            res = {**res, "nav_pin": pin}
            # MAYDAY auto location ping: runs in the background AFTER the alert is posted (no added delay)
            try:
                _mayday_autoping_start()
            except Exception as e:
                log.debug("mayday autoping not started: %s", type(e).__name__)
        return web.json_response(res, status=200 if res.get("ok") else (429 if res.get("cooldown") else 409))

    def _mayday_autoping_start():
        """Start at most one auto-ping for the MAYDAY that was just posted."""
        q = _qrf()
        a = q.autoping_target()
        if a is None or a.get("autoping_started"):
            return None
        if not bool(q.cfg.get("mayday_autoping", True)):
            return None
        a["autoping_started"] = True
        t = asyncio.create_task(mayday_autoping(hub, q, a))
        hub._mayday_autoping_task = t
        return t

    async def qrf_all_clear(request):
        """NB-76: post 'All clear' (no role ping) for the open MAYDAY."""
        res = await _qrf().send_all_clear()
        hub.broadcast({"type": "qrf", "qrf": _qrf().compact()})
        return web.json_response(res, status=200 if res.get("ok") else 409)

    async def qrf_threat(request):
        """NB-76: edit the open MAYDAY with a tapped THREAT chip."""
        body = await _body(request)
        res = await _qrf().update_threat(body.get("threat"))
        hub.broadcast({"type": "qrf", "qrf": _qrf().compact()})
        return web.json_response(res, status=200 if res.get("ok") else 409)

    def _fps_map_state():
        st = dict(getattr(hub, "fps_map_overlay", None) or {"on": False, "auto_foot": False})
        st["native"] = bool(getattr(hub, "native_dash", 0))
        return st

    async def fps_map_overlay_get(request):
        """FPS minimap game overlay state (as last reported by the Edge native dash)."""
        return web.json_response({"ok": True, **_fps_map_state()})

    async def fps_map_overlay_post(request):
        """Toggle / set the in-game FPS minimap overlay. The overlay window belongs to the Edge native
        dash, so the command is relayed to it over the dash websocket. Body: {"on": true|false} or {} = toggle."""
        body = await _body(request)
        if not getattr(hub, "native_dash", 0):
            return web.json_response({"ok": False, "error": "Edge dash (nativedash.py) is not running",
                                      **_fps_map_state()}, status=409)
        if isinstance(body.get("on"), bool):
            msg = {"type": "fps_map_overlay", "cmd": "set", "on": body["on"]}
        else:
            msg = {"type": "fps_map_overlay", "cmd": "toggle"}
        hub.broadcast(msg)
        return web.json_response({"ok": True, "cmd": msg["cmd"], **_fps_map_state()})

    async def qrf_minimize(request):
        """NB-76c: minimize / reopen the post-MAYDAY strip for the open MAYDAY."""
        body = await _body(request)
        res = _qrf().set_minimized(body.get("minimized", True))
        hub.broadcast({"type": "qrf", "qrf": _qrf().compact()})
        return web.json_response(res, status=200 if res.get("ok") else 409)

    def _pin_page(title, msg, status=200, close=True):
        import html as _html
        t, m = _html.escape(title), _html.escape(msg)
        try:
            import i18n as _i18n
            _close_txt = _i18n.tr("qrf.pin_close", "You can close this tab.")
            _lang = _i18n.current_lang()
        except Exception:
            _close_txt, _lang = "You can close this tab.", "en"
        col = "#3dff9a" if status < 400 else "#ff6b6b"
        script = ("<script>setTimeout(function(){try{window.close();}catch(e){}},"
                  "1500);<" + "/script>") if close else ""
        doc = (f'<!doctype html><html lang="{_html.escape(str(_lang))}"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
               f'<title>{t}</title></head><body style="margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;'
               f'background:#070d14;color:#d6e6f5;font:18px system-ui,Segoe UI,sans-serif"><div style="max-width:560px;padding:32px;'
               f'border:1px solid #1e3a52;border-radius:10px;background:#0b1622;text-align:center">'
               f'<h2 style="color:{col}">{t}</h2><p>{m}</p>'
               f'<p style="color:#7fb4d4;font-size:15px">{_html.escape(_close_txt)}</p></div>{script}</body></html>')
        return web.Response(text=doc, content_type="text/html", status=status,
                            headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
                                     "Content-Security-Policy": "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'",
                                     "Referrer-Policy": "no-referrer"})

    def _ptr(key, default):
        try:
            import i18n as _i18n
            return str(_i18n.tr(key, default) or default)
        except Exception:
            return default

    async def pin_drop(request):
        """NB-77: GET /pin?... from the MAYDAY embed link. Drops a QRF pin on this Dash's NAV. Pins only."""
        import qrf as _qm
        peer = request.remote or ""
        if peer not in ("127.0.0.1", "::1", "::ffff:127.0.0.1"):
            return _pin_page(_ptr("qrf.pin_not_dropped", "QRF pin not dropped"), _ptr("qrf.pin_pc_only", "This link only works in a browser on the Dash PC."), 403, close=False)
        q = _qrf()
        if not q.pin_rate_ok():
            return _pin_page(_ptr("qrf.pin_not_dropped", "QRF pin not dropped"), _ptr("qrf.pin_rate", "Too many pin links opened - wait a minute and try again."), 429, close=False)
        pin, err = _qm.clean_pin_params(request.query)
        if pin is None and err:
            err = {"Bad coordinates.": _ptr("qrf.pin_bad_coords", "Bad coordinates."),
                   "This link has no position.": _ptr("qrf.pin_no_pos", "This link has no position.")}.get(err, err)
        if pin is None:
            return _pin_page(_ptr("qrf.pin_not_dropped", "QRF pin not dropped"), err or _ptr("qrf.pin_bad", "Bad pin link."), 400, close=False)
        q.add_local_pin(pin, "link")
        hub._qrf_pins_at = 0.0
        _refresh_qrf_pins_now()
        where = pin.get("poi") or pin.get("body") or f"{pin['lat']:.4f}, {pin['lon']:.4f}"
        return _pin_page(_ptr("qrf.pin_dropped_title", "QRF pin dropped"), _ptr("qrf.pin_dropped", "QRF pin dropped on your NAV: {cs} at {where}").replace("{cs}", str(pin["cs"])).replace("{where}", str(where)))

    def _refresh_qrf_pins_now():
        try:
            import org_relay as _orgm
            now = time.time()
            pins = list(_orgm.qrf_pins_from_beacons(getattr(hub, "_qrf_pins_raw", []) or [], now, []))
            pins += _qrf().active_local_pins(now)
            snap = {"pins": pins, "demo": False}
            hub.qrf_pins = snap
            hub.broadcast({"type": "qrf_pins", "qrf_pins": snap})
        except Exception as e:
            log.debug("pin refresh failed: %s", type(e).__name__)

    async def _publish_qrf_pin():
        import org_relay as _orgm
        cli = getattr(hub, "_org_shards_client", None)
        if cli is None:
            return {"ok": False, "error": "Org Relay not available"}
        try:
            if await asyncio.to_thread(cli.mode) not in ("relay", "demo", "test"):
                return {"ok": False, "error": "Org Relay not connected"}
        except Exception as e:
            return {"ok": False, "error": type(e).__name__}
        vg = _vg_snap() or {}
        spot = vg.get("spot") or {}
        loc = {"body": spot.get("body_name") or vg.get("body") or "",
               "lat": spot.get("lat_deg"), "lon": spot.get("lon_deg")}
        if loc["lat"] is None or loc["lon"] is None:
            loc.pop("lat", None)
            loc.pop("lon", None)
        st = hub.state or {}
        ship = str(st.get("vehicle.state.name") or "").replace("_", " ")
        try:
            cs = cli.callsign()
        except Exception:
            cs = ""
        pin = await asyncio.to_thread(_orgm.publish_qrf_pin, cli, loc, ship, cs)
        if pin.get("ok"):
            hub._qrf_pins_at = 0.0
        return pin

    async def wingman_install_skill(request):
        import wingman_bridge as wb
        res = await asyncio.to_thread(wb.install_wingman_skill)
        return web.json_response(res, status=200 if res.get("ok") else 409)

    async def open_maps_folder(request):
        import wingman_bridge as wb
        vg = getattr(hub, "vg", None)
        md = None
        try:
            md = vg.maps_dir() if vg is not None and hasattr(vg, "maps_dir") else None
        except Exception:
            md = None
        res = await asyncio.to_thread(wb.open_maps_folder, md)
        return web.json_response(res)

    async def launch_config(request):
        import wingman_bridge as wb
        body = await _body(request)
        if "auto_launch_starcomms" not in body:
            return web.json_response({"ok": False, "error": "auto_launch_starcomms required"}, status=400)
        res = await asyncio.to_thread(wb.set_auto_launch_starcomms, bool(body.get("auto_launch_starcomms")))
        return web.json_response(res, status=200 if res.get("ok") else 500)

    async def combat_get(request):
        return web.json_response(hub.combat_snapshot() or {"events": [], "stats": {}, "last_attacker": None,
                                                           "log_found": False},
                                 headers={"Cache-Control": "no-store"})

    async def combat_clear(request):
        gl = getattr(hub, "gamelog", None)
        if gl is not None:
            gl.clear()
        snap = hub.combat_snapshot()
        hub.broadcast({"type": "combat", "combat": snap})
        return web.json_response({"ok": gl is not None, "combat": snap})

    async def combat_refresh(request):
        # Manual SYNC button: read Game.log right now instead of waiting for the next poll
        gl = getattr(hub, "gamelog", None)
        if gl is not None and hasattr(gl, "force_refresh"):
            try:
                await asyncio.to_thread(gl.force_refresh)
            except Exception:
                pass
        snap = hub.combat_snapshot()
        hub.broadcast({"type": "combat", "combat": snap})
        return web.json_response({"ok": True, "combat": snap}, headers={"Cache-Control": "no-store"})

    async def session_get(request):
        gl = getattr(hub, "gamelog", None)
        snap = gl.session_snapshot() if gl is not None and hasattr(gl, "session_snapshot") else {}
        return web.json_response({"ok": gl is not None, "session": snap}, headers={"Cache-Control": "no-store"})

    async def session_reset(request):
        gl = getattr(hub, "gamelog", None)
        snap = gl.reset_session() if gl is not None and hasattr(gl, "reset_session") else {}
        hub.broadcast({"type": "session", "session": snap})
        return web.json_response({"ok": gl is not None, "session": snap})

    app.router.add_get("/api/session", session_get)
    app.router.add_post("/api/session/reset", session_reset)
    app.router.add_get("/api/combat", combat_get)
    app.router.add_post("/api/combat/clear", combat_clear)
    app.router.add_post("/api/combat/refresh", combat_refresh)
    app.router.add_get("/api/qrf/status", qrf_status)
    app.router.add_post("/api/qrf/config", qrf_config)
    app.router.add_post("/api/qrf/send", qrf_send)
    app.router.add_post("/api/qrf/all-clear", qrf_all_clear)
    app.router.add_post("/api/qrf/threat", qrf_threat)
    app.router.add_post("/api/qrf/minimize", qrf_minimize)
    app.router.add_get("/api/fps/map-overlay", fps_map_overlay_get)
    app.router.add_post("/api/fps/map-overlay", fps_map_overlay_post)
    app.router.add_post("/api/qrf/login", qrf_login)
    app.router.add_get("/api/qrf/callback", qrf_callback)
    app.router.add_get("/pin", pin_drop)
    app.router.add_post("/api/wingman/install-skill", wingman_install_skill)
    app.router.add_post("/api/open-folder/maps", open_maps_folder)
    app.router.add_post("/api/launch/config", launch_config)
    app.router.add_get("/api/lan-info", lan_info)
    app.router.add_get("/api/whoami", whoami)
    app.router.add_post("/api/show-dash", show_dash)
    app.router.add_get("/api/setup-status", setup_status)
    app.router.add_get("/api/setup-wizard", setup_wizard_get)
    app.router.add_post("/api/setup-wizard", setup_wizard_post)
    app.router.add_get("/api/sc-folder", sc_folder_get)
    app.router.add_post("/api/sc-folder", sc_folder_post)
    app.router.add_get("/api/lan-qr", lan_info)
    async def betty_sound(request):
        """CONFIG > BETTY preview for browser clients: the current voice's clip with the active VOICE FX applied."""
        import apex as _apex
        clip = str(request.match_info.get("clip") or "calibrated")
        if not clip.replace("_", "").isalnum():
            return web.Response(status=404)
        ctl = getattr(hub, "apex_ctl", None)
        betty = getattr(ctl, "betty", None)
        voice = betty.cfg.get("voice", _apex.DEFAULT_VOICE) if betty else _apex.DEFAULT_VOICE
        fx = request.query.get("fx") or (betty.cfg.get("fx", "off") if betty else "off")
        f = _apex.sound_file(Path(_apex.__file__).resolve().parent / "sounds", clip, "standard", voice)
        if not f.exists():
            return web.Response(status=404)
        pitch = request.query.get("pitch")
        if pitch is None or str(pitch).strip() == "":
            pitch = betty.cfg.get("pitch_st", 0) if betty else 0
        f = _apex.apply_voice_fx(f, fx, pitch_st=_apex.normalize_pitch(pitch))
        return web.FileResponse(f, headers={"Content-Type": "audio/wav", "Cache-Control": "no-store"})

    # ---- Shard tracker + shard-hop checklist (shard_tracker.py, fed by the Game.log watcher)
    def _shard_tracker():
        gl = getattr(hub, "gamelog", None)
        return getattr(gl, "shard_tracker", None) if gl is not None else None

    def _shards_snapshot():
        st = _shard_tracker()
        snap = st.snapshot() if st is not None else {"ok": False, "current": None, "repeat_warning": None,
                                                    "history": [], "version": 0, "log_found": False}
        try:
            import shard_tracker as _stm
            _stm.publish_current(st)
        except Exception:
            pass
        org = dict(getattr(hub, "org_shards", None) or {"ok": False, "connected": False, "shards": []})
        if st is not None and org.get("shards"):
            # show friendly shard names the local checklist already learned for org shards
            groups = []
            for g in org.get("shards") or []:
                g = dict(g) if isinstance(g, dict) else g
                if isinstance(g, dict) and not g.get("friendly_name"):
                    try:
                        fn_ = st.friendly_name_of(g.get("shard_id"))
                    except Exception:
                        fn_ = ""
                    if fn_:
                        g["friendly_name"] = fn_
                groups.append(g)
            org["shards"] = groups
        snap["org_shards"] = org
        return snap
    hub.shards_snapshot = _shards_snapshot

    async def _shards_body(request):
        try:
            b = await request.json()
            return b if isinstance(b, dict) else {}
        except Exception:
            return {}

    async def shards_get(request):
        if request.query.get("org") == "1":
            await _org_shards_refresh(force=True)
        return web.json_response(_shards_snapshot(), headers={"Cache-Control": "no-store"})

    async def shards_tag(request):
        st = _shard_tracker()
        body = await _shards_body(request)
        if st is None:
            return web.json_response({"ok": False, "error": "Shard tracker unavailable"}, status=503)
        res = await asyncio.to_thread(st.tag, body.get("shard_id"), body.get("status"),
                                      body.get("note") if "note" in body else None,
                                      body.get("checked") if "checked" in body else None)
        snap = _shards_snapshot()
        hub.broadcast({"type": "shards", "shards": snap})
        return web.json_response({**res, "shards": snap}, status=200 if res.get("ok") else 400)

    async def shards_clear(request):
        st = _shard_tracker()
        body = await _shards_body(request)
        if st is None:
            return web.json_response({"ok": False, "error": "Shard tracker unavailable"}, status=503)
        res = await asyncio.to_thread(st.clear, body.get("shard_id") or None)
        snap = _shards_snapshot()
        hub.broadcast({"type": "shards", "shards": snap})
        return web.json_response({**res, "shards": snap}, status=200 if res.get("ok") else 400)

    app.router.add_get("/api/shards", shards_get)
    app.router.add_post("/api/shards/tag", shards_tag)
    app.router.add_post("/api/shards/clear", shards_clear)

    async def combat_mode_get(request):
        return web.json_response({"ok": True, "combat_mode": combat_mode_for(hub).snapshot(),
                                  "enabled": combat_mode_for(hub).enabled})

    async def combat_mode_post(request):
        body = await _body(request)
        en = body.get("enabled")
        if en is not None and not isinstance(en, bool):
            if isinstance(en, str) and en.strip().lower() in ("true", "false", "on", "off", "1", "0"):
                en = en.strip().lower() in ("true", "on", "1")
            else:
                en = None
        res = await combat_mode_for(hub).set(en)
        log.info("combat mode -> enabled=%s changed=%s skipped=%s", res.get("enabled"), res.get("changed"),
                 res.get("skipped"))
        return web.json_response(res, status=200 if res.get("ok") else 503)

    app.router.add_get("/api/flight/combat-mode", combat_mode_get)
    app.router.add_post("/api/flight/combat-mode", combat_mode_post)

    app.router.add_get("/api/demo", demo_get)
    app.router.add_get("/api/betty/sound/{clip}", betty_sound)
    app.router.add_post("/api/demo", demo_post)
    if getattr(hub, "extras", None) is not None:
        hub.extras.routes(app)
    app.router.add_static("/static/", WEB_DIR)
    return app


async def sync_controls(hub: "Hub", data: dict) -> dict:
    """CONFIG > SYNC SC CONTROLS: read the player's actionmaps.xml, merge into keybinds.json and reload
    the keypress binds live (no restart). Works even if the bridge was started without --actionmaps."""
    import actionmaps as am
    args = getattr(hub, "args", None)
    channel = str(data.get("channel") or "auto")
    paths = data.get("paths") if isinstance(data.get("paths"), list) else None
    extra = [args.actionmaps] if args is not None and getattr(args, "actionmaps", None) else []
    kb_file = Path(getattr(args, "keybinds_file", None) or (HERE / "keybinds.json"))
    j2k = getattr(args, "joytokey", None) if args is not None else None
    try:
        res = await asyncio.to_thread(am.sync_to_keybinds, paths, kb_file, channel, extra, None, j2k)
    except Exception as e:
        res = {"ok": False, "source": None, "channel": None, "total_binds": 0, "custom_count": 0,
               "updated_count": 0, "unbound_count": 0, "conflicts": [], "message": f"Control sync failed: {e}"}
    if res.get("ok") and hub.keys is not None:
        try:
            cfg = json.loads(kb_file.read_text(encoding="utf-8-sig"))
            binds = {}
            for name, b in (cfg.get("binds") or {}).items():
                if name.startswith("_") or not isinstance(b, dict) or not b.get("keys"):
                    continue
                binds[name] = {"keys": b["keys"], "hold": bool(b.get("hold")), "taps": b.get("taps") or 1,
                               "verified": bool(b.get("verified"))}
            hub.keys.set_binds(binds)          # live: new keys take effect immediately
            hub.meta["keybinds"] = hub.keys.status_text()
            try:
                import shield_faces
                shield_faces.install_shield_binds(hub.keys)
            except Exception as e:
                log.warning("shield face binds not loaded: %s", e)
        except Exception as e:
            res["message"] += f" (saved, but live reload failed: {e})"
    hub.meta["actionmaps"] = res.get("message", "")
    hub.broadcast({"type": "keybinds", "keybinds": hub.keys.describe() if hub.keys else {}})
    hub.broadcast({"type": "meta", "meta": hub.meta})
    log.info("control sync: %s", res.get("message"))
    return res


async def actionmaps_sync_loop(hub: "Hub", args):
    """Keep the keypress fallback in sync with the user's Star Citizen binds (+ JoyToKey)."""
    import actionmaps as am
    files = [Path(f) for f in (args.actionmaps, args.joytokey) if f]
    last = None
    while True:
        try:
            stamp = tuple((str(f), f.stat().st_mtime) for f in files if f.exists())
            if stamp != last:
                present = [f for f in files if f.exists()]
                if not present:
                    hub.meta["actionmaps"] = "not found: " + ", ".join(map(str, files))
                else:
                    user, j2k, notes = await asyncio.to_thread(am.load_files, present)
                    if any("not recognised" in n for n in notes):
                        # half-written file (game/JoyToKey still saving): keep the old binds, retry
                        raise RuntimeError("; ".join(notes))
                    res = am.resolve(user, j2k, am.load_defaults())
                    binds = {n: {"keys": b["kb"]["combo"], "hold": b["kb"]["hold"], "taps": b["kb"]["taps"],
                                 "verified": b["kb"]["from"] == "your actionmaps"}
                             for n, b in res["buttons"].items() if b["kb"]}
                    hub.keys.set_binds(binds)
                    missing = [b["label"] for b in res["buttons"].values() if not b["kb"]]
                    hub.meta["actionmaps"] = (f"synced {len(binds)} keys from {'; '.join(notes)}"
                                              + (f"; no keyboard key: {', '.join(missing)}" if missing else "")
                                              + (f"; {len(res['conflicts'])} conflict note(s), run actionmaps.py for details"
                                                 if res["conflicts"] else ""))
                    log.info("keybinds %s", hub.meta["actionmaps"])
                    hub.meta["keybinds"] = hub.keys.status_text()
                    hub.broadcast({"type": "keybinds", "keybinds": hub.keys.describe()})
                last = stamp
        except Exception as e:
            log.warning("actionmaps sync failed: %s", e)
            hub.meta["actionmaps"] = f"sync failed: {e}"
        await asyncio.sleep(args.actionmaps_poll)


async def verseguide_push_loop(hub: "Hub", hz: float = 10.0):
    """Broadcast {type: verseguide, vg: ...} when NAV state changed, at most hz times a second.
    Also feeds live telemetry (heading, speed, altitude, body) into the NAV dead-reckoning."""
    vg = hub.vg
    last = None
    while True:
        await asyncio.sleep(1.0 / hz)
        try:
            if hasattr(vg, "update_telemetry"):
                vg.update_telemetry(hub.state)
            if vg._dirty:
                vg._dirty = False
                snap = vg.snapshot()
                key = json.dumps([snap["link"], snap["values"], snap.get("pois"), snap.get("active_poi_id"),
                                  snap.get("trail"), snap.get("autoping_s"), snap.get("mission_poi")],
                                 sort_keys=True, default=str)
                if key != last:
                    last = key
                    hub.broadcast({"type": "verseguide", "vg": snap})
        except Exception as e:
            log.debug("verseguide push: %s", e)


MAYDAY_AUTOPING_WINDOW_S = 20.0     # a fix this soon after the MAYDAY is added to the same Discord alert


async def _mayday_sc_focused(hub) -> bool:
    """True only when StarCitizen.exe is the foreground window (same check as AUTO POS; never refocuses)."""
    keys = getattr(hub, "keys", None)
    if keys is None or not getattr(keys, "platform_ok", False):
        return False
    win = getattr(keys, "_win", None)
    if win is None:
        from keysender import _Win
        keys._win = win = _Win()
    if not hasattr(win, "foreground_exe"):
        return False
    fg = await asyncio.to_thread(win.foreground_exe)
    return (fg or "").lower() == str(getattr(keys, "process", "StarCitizen.exe")).lower()


def _mayday_fix_marker(vg):
    """Identity of NAV's current /showlocation fix (changes whenever a new fix is applied)."""
    fix = getattr(vg, "fix", None) if vg is not None else None
    if not isinstance(fix, dict):
        return None
    return (fix.get("t"), fix.get("lat"), fix.get("lon"), fix.get("x"), fix.get("y"), fix.get("z"))


async def mayday_autoping(hub, q, target, *, window_s: float = MAYDAY_AUTOPING_WINDOW_S,
                          ping=None, focused=None, sleep=None, clock=time.monotonic) -> str:
    """After a MAYDAY was posted: paste /showlocation into game chat once (the same safe clipboard paste
    AUTO POS / POS FIX use), and when the fix arrives within `window_s` of the MAYDAY, edit that same
    Discord alert to add Position + PIN ON MY DASH (threat_update edit path: never pings again).

    Skips silently when the setting is off, in demo mode, or when Star Citizen is not focused.
    Returns a short outcome string (for logs / tests)."""
    sleep = sleep or asyncio.sleep
    focused = focused or _mayday_sc_focused
    try:
        if not bool(q.cfg.get("mayday_autoping", True)):
            return "off"
        d = getattr(hub, "demo", None)
        if d is not None and getattr(d, "enabled", False):
            return "demo"
        vg = getattr(hub, "vg", None)
        keys = getattr(hub, "keys", None)
        if vg is None or keys is None:
            return "unavailable"
        if not await focused(hub):
            return "not_focused"                  # skip silently
        if q.open_alert is not target:
            return "closed"
        import verseguide as vgm
        if ping is None:
            ping = vgm.send_showlocation_ex
        before = _mayday_fix_marker(vg)
        t0 = float(target.get("at", q.clock()))
        lk = getattr(hub, "_nav_ping_lock", None)
        if lk is None:
            lk = hub._nav_ping_lock = asyncio.Lock()
        async with lk:                            # never overlap AUTO POS / POS FIX clipboard use
            hub._nav_ping_t = time.monotonic()
            r = await ping(keys, vg)
        got = bool((r or {}).get("fix")) or _mayday_fix_marker(vg) != before
        # the game may copy the coordinates a little after the paste returns: keep watching NAV's fix
        while not got and q.clock() - t0 < window_s:
            await sleep(0.25)
            got = _mayday_fix_marker(vg) != before
        if not got:
            log.info("MAYDAY auto-ping: no position fix came back (%s)", (r or {}).get("text", ""))
            return "no_fix"
        if q.clock() - t0 > window_s + 5.0:
            return "late"
        if q.open_alert is not target:
            return "closed"                       # ALL CLEAR posted, or a newer MAYDAY replaced it
        try:
            snap = vg.snapshot()
        except Exception:
            return "unavailable"
        res = await q.update_position(target, dict(hub.state), snap)
        if res.get("ok"):
            hub.broadcast({"type": "qrf", "qrf": q.compact()})
            log.info("MAYDAY auto-ping: position added to the MAYDAY alert")
            return "edited"
        log.info("MAYDAY auto-ping: alert not updated (%s)", res.get("error"))
        return "edit_failed"
    except asyncio.CancelledError:
        raise
    except Exception as e:
        log.debug("mayday autoping: %s", type(e).__name__)
        return "error"


AUTOPING_MAX_MISSES = 2


async def nav_autoping_loop(hub: "Hub"):
    """Optional AUTO POS loop (OFF by default). When toggled to 30s/60s, pastes /showlocation (never types
    letters) only while StarCitizen.exe is the foreground window. A ping with no fix doubles the wait;
    AUTOPING_MAX_MISSES in a row turns AUTO POS off and shows "CHAT DIDN'T OPEN · AUTO POS PAUSED"."""
    import verseguide as vgm
    waited = 0.0
    misses = 0
    while True:
        await asyncio.sleep(1.0)
        try:
            vg = getattr(hub, "vg", None)
            iv = int(getattr(vg, "autoping_s", 0) or 0) if vg is not None else 0
            if iv <= 0:
                waited = 0.0
                misses = 0
                continue
            waited += 1.0
            if waited < iv:
                continue
            waited = 0.0
            d = getattr(hub, "demo", None)
            if d is not None and getattr(d, "enabled", False):
                continue
            keys = getattr(hub, "keys", None)
            if keys is None or not getattr(keys, "platform_ok", False):
                continue
            win = getattr(keys, "_win", None)
            if win is None:
                from keysender import _Win
                keys._win = win = _Win()
            if not hasattr(win, "foreground_exe"):
                continue
            fg = await asyncio.to_thread(win.foreground_exe)
            if (fg or "").lower() != str(getattr(keys, "process", "StarCitizen.exe")).lower():
                continue                                   # skip silently
            lk = getattr(hub, "_nav_ping_lock", None)
            if lk is None:
                lk = hub._nav_ping_lock = asyncio.Lock()
            if lk.locked() or time.monotonic() - getattr(hub, "_nav_ping_t", 0.0) < 5.0:
                continue                                   # a manual ping just happened / is running
            async with lk:
                hub._nav_ping_t = time.monotonic()
                r = await vgm.send_showlocation_ex(keys, vg)
            if r.get("fix"):
                misses = 0
            elif r.get("sent") or r.get("miss"):
                misses += 1
                log.warning("NAV AUTO POS: no fix from ping (%d in a row): %s", misses, r.get("text"))
                if misses >= AUTOPING_MAX_MISSES:
                    misses = 0
                    vg.set_autoping(0)
                    vg.ping_note = vgm.PING_MISS_NOTE
                    vg._touch()
                    log.warning("NAV: chat didn't open, AUTO POS paused")
                    hub.broadcast({"type": "verseguide", "vg": vg.snapshot()})
                else:
                    waited = -float(iv)                    # back off: next try after twice the interval
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.debug("nav auto-ping: %s", e)


async def main_async(args):
    hub = Hub()
    hub.meta = {"bridge": "sc-dash 1.1", "game": f"{args.game_host}:{args.game_port}"}
    hub.port_fallback_from = getattr(args, "port_fallback_from", None)
    hub.args = args
    try:
        from keysender import KeySender
        hub.keys = KeySender(Path(args.keybinds_file), force_enable=args.keybinds,
                             force_dry_run=args.keybinds_dry_run)
        hub.meta["keybinds"] = hub.keys.status_text()
        try:
            import shield_faces
            shield_faces.install_shield_binds(hub.keys)
        except Exception as e:
            log.warning("shield face binds not loaded: %s", e)
    except Exception as e:
        log.warning("keybinds.json not loaded: %s", e)
        hub.meta["keybinds"] = f"not loaded: {e}"
    # tapping the Edge-window Dash must not take keyboard focus from the game (see focusguard.py)
    hub.focus = hub.focus_watcher = None
    kcfg = (hub.keys.cfg if hub.keys is not None else {}) or {}
    if os.name == "nt" and kcfg.get("focus_guard", True):
        try:
            import focusguard
            hub.focus, hub.focus_watcher = focusguard.start_watcher(str(kcfg.get("game_process", "StarCitizen.exe")))
            if hub.keys is not None:
                hub.keys.focus = hub.focus
            hub.meta["focus_guard"] = ("on (NOACTIVATE + hand focus back to the game)" if hub.focus_watcher
                                       else "unavailable")
            log.info("focus guard: %s", hub.meta["focus_guard"])
        except Exception as e:
            log.warning("focus guard not started: %s", e)
    try:
        import dash_extras
        hub.extras = dash_extras.Extras(hub, args)
        hub.extras.action_allowed = dash_extras.action_allowed
    except Exception as e:
        hub.extras = None
        log.warning("dash extras not loaded: %s", e)
    hub.vg = None
    try:
        import verseguide as vgm
        hub.vg = vgm.VerseGuide(HERE / "verseguide.json")
        hub.vg.start_poi_db_autoload()      # background StarMap download only if nothing is cached
    except Exception as e:
        log.warning("VerseGuide link not loaded: %s", e)
    app = make_app(hub)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    site = web.TCPSite(runner, args.host, args.port)
    await site.start()
    if args.https:
        import ssl
        crt, key = ensure_cert(lan_ips())
        ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
        ctx.load_cert_chain(str(crt), str(key))
        await web.TCPSite(runner, args.host, args.https_port, ssl_context=ctx).start()
    bar = "=" * 64
    print(bar)
    print(" APEX DYNAMICS - FLIGHT DASH is running" + ("  [DEMO MODE]" if args.demo else "") + ("  [REPLAY]" if args.replay else ""))
    print(" Open this on your tablet (same Wi-Fi / network):")
    for ip in lan_ips():
        print(f"     http://{ip}:{args.port}/")
    print(f" On this PC:  http://localhost:{args.port}/")
    if args.https:
        for ip in lan_ips():
            print(f"     https://{ip}:{args.https_port}/   (self-signed: accept the warning once; real screen wake lock)")
    print(" Strip layout (Xeneon Edge): add ?layout=strip to the address")
    print(f" Keypress fallback: {hub.meta.get('keybinds')}")
    print(" Press Ctrl+C to stop.")
    print(bar, flush=True)
    tasks = [asyncio.create_task(hub.flush_loop(args.push_hz))]
    import apex
    steps = 20
    try:
        steps = int(json.loads(Path(args.keybinds_file).read_text(encoding="utf-8")).get("mining_power_steps", 20))
    except Exception:
        pass
    hub.apex_ctl = apex.Apex(hub, steps)
    tasks.append(asyncio.create_task(hub.apex_ctl.loop()))
    if args.legacy_mine_keys:
        # 4.x only: guess mining/scan mode from key presses. 5.0 PTU sends actor.state.operatorMode instead.
        import minemode
        cfg_path = Path(args.ore_config) if getattr(args, "ore_config", None) else None
        hub.mine = minemode.MineMode(
            on_change=lambda snap: hub.broadcast({"type": "minemode", "minemode": snap}),
            cycles=minemode.load_cycles(path=cfg_path),
        )
        tasks.append(asyncio.create_task(minemode_loop(hub, args)))
    if (args.actionmaps or args.joytokey) and hub.keys is not None:
        tasks.append(asyncio.create_task(actionmaps_sync_loop(hub, args)))
    if args.ore_ocr or args.ore_image:
        from oreocr import OreScanner
        hub.meta["ore_ocr"] = "starting"
        tasks.append(asyncio.create_task(OreScanner(hub, Path(args.ore_config) if args.ore_config else None,
                                                    image=args.ore_image).run()))
    if args.replay:
        tasks.append(asyncio.create_task(Replay(hub, args.replay, args.rate, args.replay_alerts).run()))
    elif args.demo:
        # --demo: simulated telemetry, but keep watching for the real game so live telemetry can take over
        tasks.append(asyncio.create_task(GameLink(hub, args).run()))
    else:
        tasks.append(asyncio.create_task(GameLink(hub, args).run()))
    hub.demo = None
    if not args.replay:
        import demo_sim
        hub.demo = demo_sim.DemoController(hub, enabled=bool(args.demo), rate=args.rate)
        tasks.append(asyncio.create_task(hub.demo.run()))
    if getattr(hub, "vg", None) is not None:
        try:
            hub.vg.start()
            tasks.append(asyncio.create_task(verseguide_push_loop(hub)))
            tasks.append(asyncio.create_task(nav_autoping_loop(hub)))
        except Exception as e:
            log.warning("VerseGuide link not started: %s", e)
    if getattr(hub, "extras", None) is not None:
        try:
            await hub.extras.start()
        except Exception as e:
            log.warning("dash extras not started: %s", e)
    hub.qrf = None
    try:
        import qrf as qrfm
        hub.qrf = qrfm.QrfManager()
        try:
            hub.qrf.port = int(getattr(args, "port", 8765) or 8765)
        except Exception:
            hub.qrf.port = 8765
    except Exception as e:
        log.warning("QRF not loaded: %s", type(e).__name__)
    # Read-only Game.log combat / kill feed (gamelog.py)
    hub.gamelog = None
    try:
        import gamelog as glm
        loop = asyncio.get_running_loop()

        def _demo_on():
            d = getattr(hub, "demo", None)
            return bool(d is not None and d.status().get("active"))

        def _combat_snap():
            gl = getattr(hub, "gamelog", None)
            if gl is None:
                return None
            pn = hub.state.get("actor.state.player_name") or hub.state.get("actor.state.playerName")
            if pn:
                gl.set_player_name(pn)
            return gl.snapshot(demo=_demo_on())
        hub._combat_fn = _combat_snap
        hub.combat_snapshot = _combat_snap

        def _combat_changed(_snap):
            def push():
                hub.broadcast({"type": "combat", "combat": _combat_snap()})
                # Betty: "Quantum interdiction detected" on a fresh Game.log interdiction notice (not in Demo mode)
                try:
                    ac = getattr(hub, "apex_ctl", None)
                    if ac is not None:
                        ac.betty.check_interdiction(_combat_snap(), demo=_demo_on())
                except Exception as e:
                    log.debug("betty interdiction check failed: %s", type(e).__name__)
            loop.call_soon_threadsafe(push)
        hub.session_snapshot = lambda: (hub.gamelog.session_snapshot() if getattr(hub, "gamelog", None) is not None else None)
        hub.gamelog = glm.GameLogWatcher(getattr(args, "ptu_dir", None) or DEFAULT_PTU_DIR, on_change=_combat_changed)
        hub.gamelog.demo_events = glm.demo_events()   # shown only while demo telemetry is active
        hub.gamelog.start()

        def _death_location_now():
            """Location snapshot used when the local player dies / loses the ship."""
            st = hub.state
            names = []
            for i in range(8):
                n = st.get("actor.state.location.hierarchy.%d.display_name" % i) or st.get("actor.state.location.hierarchy.%d.id" % i)
                if not n:
                    break
                names.append(str(n))
            out = {"body": names[-1] if names else "", "location": " > ".join(names)}
            try:
                vg = _vg_snap() or {}
            except Exception:
                vg = {}
            spot = vg.get("spot") or {}
            if not out["body"] and spot.get("body_name"):
                out["body"] = str(spot.get("body_name"))
            out["scar"] = spot.get("scar")
            out["lat"] = spot.get("lat_deg")
            out["lon"] = spot.get("lon_deg")
            near = [q for q in (vg.get("nearby") or []) if isinstance(q, dict) and q.get("name")]
            if near:
                q = near[0]
                out["nearest_poi"] = str(q["name"]) + ((" (" + str(q["distance_text"]) + ")") if q.get("distance_text") else "")
            else:
                out["nearest_poi"] = None
            return out
        hub.gamelog.location_fn = _death_location_now
        if getattr(hub, "vg", None) is not None:
            hub.vg.mission_marker_fn = hub.gamelog.get_mission_marker

        async def _telemetry_combat_loop():
            # Live telemetry combat events (missile lock, shield/hull hits, on-foot injury) -> Combat Log + QRF
            while True:
                await asyncio.sleep(0.5)
                gl = getattr(hub, "gamelog", None)
                if gl is None or _demo_on():
                    continue
                try:
                    pn = hub.state.get("actor.state.player_name") or hub.state.get("actor.state.playerName")
                    if pn:
                        gl.set_player_name(pn)
                    st = dict(hub.state)
                    gl.observe_telemetry(st)
                    if hasattr(gl, "observe_uec"):
                        gl.observe_uec(st)
                        _ss = gl.session_snapshot()
                        _sk = (_ss.get("uec_now"), _ss.get("uec_delta"), _ss.get("contracts_done"),
                               len(_ss.get("blueprints") or []), len(_ss.get("rep_events") or []),
                               (_ss.get("blueprints") or [{}])[0].get("ts_unix"),
                               (_ss.get("rep_events") or [{}])[0].get("ts_unix"), _ss.get("since"))
                        if _sk != getattr(hub, "_session_key", None):
                            hub._session_key = _sk
                            hub.broadcast({"type": "session", "session": _ss})
                        _mp = gl.get_mission_marker() if hasattr(gl, "get_mission_marker") else None
                        _mk = (_mp or {}).get("ts_unix")
                        _vg = getattr(hub, "vg", None)
                        if _mk != getattr(hub, "_mission_key", None) and _vg is not None:
                            hub._mission_key = _mk
                            _vg._dirty = True
                    # SC 5.0 LIVE fallback: inject Game.log contract/objective only when telemetry omits details
                    _ct_k_t = "actor.state.tracked_contract.details.title"
                    _ct_k_o = "actor.state.tracked_contract.details.current_objective.text"
                    _real_ct = bool(st.get(_ct_k_t) and st.get("_ct_src") != "gamelog")
                    if not _real_ct:
                        _gc = gl.get_active_contract() if hasattr(gl, "get_active_contract") else None
                        _want_t = (_gc or {}).get("title") or ""
                        _want_o = (_gc or {}).get("objective") or ""
                        if (_want_t != (hub.state.get(_ct_k_t) or "")) or (_want_o != (hub.state.get(_ct_k_o) or "")):
                            hub.apply_state({_ct_k_t: _want_t, _ct_k_o: _want_o, "_ct_src": "gamelog" if _want_t else ""})
                    ex = getattr(hub, "extras", None)
                    aa = getattr(ex, "auto_actions", None) if ex is not None else None
                    if aa is not None:
                        aa.observe(st, demo_active=_demo_on(), combat=gl.snapshot())
                except Exception as e:
                    log.debug("telemetry combat scan failed: %s", type(e).__name__)
        hub._telemetry_combat_task = asyncio.create_task(_telemetry_combat_loop())
    except Exception as e:
        log.warning("Game.log watcher not started: %s", type(e).__name__)
    hub.wingman = None
    try:
        import wingman_bridge
        hub.wingman = wingman_bridge.WingmanBridge()
        hub.wingman.start(on_change=lambda st: hub.broadcast({"type": "wingman", "wingman": st}))

    except Exception:
        hub.wingman = None
    # ---- Active Org Shards presence + shard broadcasts
    hub.org_shards = {"ok": False, "connected": False, "shards": []}
    hub._org_shards_client = None
    try:
        import org_relay as _orgm
        hub._org_shards_client = _orgm.OrgClient()
    except Exception:
        hub._org_shards_client = None
    hub._org_shards_at = 0.0

    async def _org_shards_refresh(force=False):
        cli = getattr(hub, "_org_shards_client", None)
        if cli is None:
            return
        if not force and time.time() - hub._org_shards_at < 30.0:
            return
        hub._org_shards_at = time.time()
        try:
            mode = await asyncio.to_thread(cli.mode)
            if mode != "relay":
                hub.org_shards = {"ok": False, "connected": False, "mode": mode, "shards": []}
                return
            res = await asyncio.to_thread(cli.shards)
            hub.org_shards = {"ok": bool(res.get("ok")), "connected": True, "mode": mode,
                              "shards": res.get("shards") or [], "error": "" if res.get("ok") else "Relay error"}
        except Exception:
            hub.org_shards = {"ok": False, "connected": False, "shards": []}
    hub.org_shards_refresh = _org_shards_refresh

    async def _shard_loop():
        last_ver = -1
        last_beat = 0.0
        last_beat_shard = None
        last_beat_friendly = None
        while True:
            await asyncio.sleep(2.0)
            try:
                fn = getattr(hub, "shards_snapshot", None)
                if fn is None:
                    continue
                st = _shard_tracker_main()
                ver = st.version if st is not None else 0
                cli = getattr(hub, "_org_shards_client", None)
                cur_sid = st.current_id if (st is not None and st.in_pu) else ""
                cur_friendly = ""
                if cur_sid:
                    try:
                        cur_friendly = st.friendly_name_of(cur_sid)
                    except Exception:
                        cur_friendly = ""
                if cli is not None and (cur_sid != last_beat_shard or cur_friendly != last_beat_friendly
                                        or time.time() - last_beat > 60.0):
                    try:
                        if await asyncio.to_thread(cli.mode) == "relay":
                            if cur_sid:
                                import shard_tracker as _stm
                                info = _stm.parse_shard_id(cur_sid)
                                ship = str(hub.state.get("vehicle.name") or "")
                                friendly = ""
                                try:
                                    friendly = st.friendly_name_of(cur_sid)
                                except Exception:
                                    friendly = ""
                                if friendly and hasattr(cli, "call") and hasattr(cli, "_me"):
                                    # friendly_name rides along in the heartbeat payload (relays that do not
                                    # know the field ignore it)
                                    await asyncio.to_thread(cli.call, "POST", "/org/shards/heartbeat", cli._me({
                                        "shard_id": cur_sid, "short": info["short"], "region": info["region"],
                                        "ship": ship, "location": {}, "friendly_name": friendly}))
                                else:
                                    await asyncio.to_thread(cli.shards_heartbeat, cur_sid, info["short"], info["region"], ship, {})
                                last_beat_friendly = friendly
                            elif last_beat_shard:
                                await asyncio.to_thread(cli.shards_heartbeat, "")
                            if not cur_sid:
                                last_beat_friendly = ""
                            hub._org_shards_at = 0.0
                    except Exception:
                        pass
                    last_beat, last_beat_shard = time.time(), cur_sid
                await _org_shards_refresh()
                if ver != last_ver:
                    last_ver = ver
                    hub.broadcast({"type": "shards", "shards": fn()})
            except Exception as e:
                log.debug("shard loop: %s", type(e).__name__)


    async def _queue_shard_loop():
        """Read the friendly shard name from the GAME SERVER QUEUE dialog (queue-box OCR).

        Low cost: only captures while the tracker is in the menu / loading or the live shard has no
        friendly name, every ~3 s, through the headless target_ocr worker subprocess. Never raises."""
        try:
            import shard_tracker as _stm
            mod = _stm.queue_ocr()
            if mod is None:
                return
            reader = mod.QueueShardReader()
        except Exception:
            return
        hub.queue_shard_reader = reader
        last_name = ""
        failures = 0
        try:
            while True:
                await asyncio.sleep(3.0 if failures < 3 else 15.0)
                try:
                    st = _shard_tracker_main()
                    if st is None:
                        continue
                    demo = getattr(hub, "demo", None)
                    if demo is not None and demo.status().get("active"):
                        reader.close_if_idle()
                        continue
                    if not st.needs_friendly_name():
                        reader.close_if_idle()
                        last_name = ""
                        continue
                    res = await asyncio.to_thread(reader.read)
                    if not res.get("ok"):
                        failures += 1
                        continue
                    failures = 0
                    name = res.get("name") or ""
                    if not name:
                        last_name = ""
                        continue
                    out = st.set_friendly_name(name)
                    if name != last_name:
                        last_name = name
                        log.info("queue OCR: friendly shard name %s%s", name,
                                 (" -> " + out["attached"]) if out.get("attached") else " (pending join)")
                    if out.get("changed"):
                        fn = getattr(hub, "shards_snapshot", None)
                        if fn is not None:
                            hub.broadcast({"type": "shards", "shards": fn()})
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    failures += 1
                    log.debug("queue shard OCR: %s", type(e).__name__)
        finally:
            reader.close()

    def _shard_tracker_main():
        gl = getattr(hub, "gamelog", None)
        return getattr(gl, "shard_tracker", None) if gl is not None else None


    # ---- Blue-Force Squadron: heartbeat own telemetry to the Org Relay + poll wingmen (~3 s)
    hub.bfs = None
    hub.qrf_pins = None
    hub._qrf_pins_at = 0.0
    hub._qrf_pins_raw = []

    def _bfs_own_payload():
        import bfs as _bfs
        st = hub.state or {}
        def num(k):
            try:
                v = st.get(k)
                return None if v is None else float(v)
            except (TypeError, ValueError):
                return None
        faces = [num(f"vehicle.state.shields.faces.{i}") for i in range(4)]
        faces = [f for f in faces if f is not None]
        lvl = num("vehicle.state.shields.level")
        shields = lvl * 100.0 if lvl is not None else (sum(faces) / len(faces) * 100.0 if faces else None)
        hull = num("vehicle.state.health")
        vg = getattr(hub, "vg", None)
        spot = {}
        try:
            spot = (vg.snapshot() or {}).get("spot") or {} if vg is not None else {}
        except Exception:
            spot = {}
        hdg = num("vehicle.state.flight.instruments.heading")
        locked = False
        try:
            gl = getattr(hub, "gamelog", None)
            evs = (gl.snapshot() or {}).get("events") or [] if gl is not None and hasattr(gl, "snapshot") else []
            now = time.time()
            locked = any(isinstance(e, dict) and e.get("kind") == "missile_lock"
                         and now - float(e.get("ts_unix") or 0) < 8.0 for e in evs)
        except Exception:
            locked = False
        downed = str(st.get("actor.state.is_dead") or "").lower() in ("true", "1")
        cli = getattr(hub, "_org_shards_client", None)
        callsign = ""
        try:
            callsign = cli.callsign() if cli is not None else ""
        except Exception:
            callsign = ""
        return _bfs.clean_member({
            "callsign": callsign, "ship": str(st.get("vehicle.state.name") or "").replace("_", " "),
            "lat": spot.get("lat_deg"), "lon": spot.get("lon_deg"), "alt_m": spot.get("alt_m"),
            "body": spot.get("body_name") or "", "hdg": hdg,
            "shields_pct": shields, "hull_pct": None if hull is None else hull * 100.0,
            "mode": str(st.get("vehicle.state.master_mode.mode") or ""), "locked": locked, "downed": downed,
        })

    async def _bfs_loop():
        import bfs as _bfs
        while True:
            await asyncio.sleep(3.0)
            try:
                d = getattr(hub, "demo", None)
                if d is not None and d.status().get("active"):
                    snap = _bfs.demo_snapshot()
                else:
                    cli = getattr(hub, "_org_shards_client", None)
                    if cli is None or await asyncio.to_thread(cli.mode) != "relay":
                        snap = {"ok": False, "connected": False, "members": [], "own": None}
                    else:
                        own = _bfs_own_payload()
                        own.pop("uid", None)
                        await asyncio.to_thread(cli.bfs_heartbeat, own)
                        res = await asyncio.to_thread(cli.bfs)
                        snap = {"ok": bool(res.get("ok")), "connected": True,
                                "members": res.get("members") or [], "own": res.get("own") or own,
                                "ttl_s": _bfs.BFS_TTL_S}
                if snap != hub.bfs:
                    hub.bfs = snap
                    hub.broadcast({"type": "bfs", "bfs": snap})
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.debug("bfs loop: %s", type(e).__name__)

    if getattr(hub, "gamelog", None) is not None:
        tasks.append(asyncio.create_task(_shard_loop()))
        tasks.append(asyncio.create_task(_queue_shard_loop()))
    tasks.append(asyncio.create_task(_bfs_loop()))

    def _qrfm_clean(rp):
        import qrf as _qm
        return _qm.clean_pin_params({k: rp.get(k) for k in ("lat", "lon", "body", "poi", "cs", "ship", "ts", "x", "y", "z")
                                     if rp.get(k) is not None})

    async def _qrf_pin_loop():
        """Poll Org Relay beacons (~5 s) for orgmates' QRF / MAYDAY pins; expire them after 15 min."""
        import org_relay as _orgm
        while True:
            await asyncio.sleep(2.0)
            try:
                d = getattr(hub, "demo", None)
                demo = d is not None and d.status().get("active")
                now = time.time()
                if demo:
                    pins = _orgm.demo_qrf_pins(now)
                else:
                    cli = getattr(hub, "_org_shards_client", None)
                    if cli is None or await asyncio.to_thread(cli.mode) not in ("relay", "demo", "test"):
                        hub._qrf_pins_raw = []
                    elif now - hub._qrf_pins_at >= 5.0:
                        hub._qrf_pins_at = now
                        res = await asyncio.to_thread(cli.beacons)
                        if res.get("ok"):
                            hub._qrf_pins_raw = res.get("beacons") or []
                    members = ((hub.bfs or {}).get("members") or []) if isinstance(hub.bfs, dict) else []
                    pins = _orgm.qrf_pins_from_beacons(hub._qrf_pins_raw, now, members)
                # NB-77: pins dropped from MAYDAY links + pins queued for this member on the relay
                try:
                    _q = getattr(hub, "qrf", None)
                    if _q is not None and not demo:
                        if _q.relay_url and _q.cfg.get("relay_token") and now - getattr(hub, "_pin_inbox_at", 0.0) >= 5.0:
                            hub._pin_inbox_at = now
                            for rp in await asyncio.to_thread(_q.fetch_relay_pins):
                                cp, _err = _qrfm_clean(rp)
                                if cp is not None:
                                    _q.add_local_pin(cp, "relay", pid="relay:" + str(rp.get("id") or "")[:40])
                        pins = list(pins) + _q.active_local_pins(now)
                except Exception as e:
                    log.debug("link pins: %s", type(e).__name__)
                snap = {"pins": pins, "demo": bool(demo)}
                if snap != hub.qrf_pins and (pins or (hub.qrf_pins or {}).get("pins")):
                    hub.qrf_pins = snap
                    hub.broadcast({"type": "qrf_pins", "qrf_pins": snap})
                elif hub.qrf_pins is None:
                    hub.qrf_pins = snap
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.debug("qrf pin loop: %s", type(e).__name__)

    tasks.append(asyncio.create_task(_qrf_pin_loop()))
    hub.shutdown_event = asyncio.Event()
    shutdown_waiter = asyncio.create_task(hub.shutdown_event.wait())
    all_tasks = [shutdown_waiter, *tasks]
    try:
        done, pending = await asyncio.wait(all_tasks, return_when=asyncio.FIRST_COMPLETED)
        for t in pending:
            t.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        for t in done:
            if t is not shutdown_waiter and not t.cancelled():
                exc = t.exception()
                if exc is not None:
                    raise exc
    finally:
        for ws in list(hub.clients):
            try:
                await ws.close()
            except Exception:
                pass
        if getattr(hub, "focus_watcher", None) is not None:
            stop = getattr(hub.focus_watcher, "stop", None)
            if callable(stop):
                try:
                    stop()
                except Exception:
                    pass
        await runner.cleanup()


def parse_args(argv=None):
    p = argparse.ArgumentParser(description="Star Citizen telemetry -> tablet dashboard bridge")
    p.add_argument("--demo", action="store_true", help="start in Demo/Simulator mode (fake telemetry; real game telemetry takes over when it connects)")
    p.add_argument("--legacy-mine-keys", action="store_true",
                   help="4.x only: guess mining/scan mode from key presses (5.0 uses telemetry operatorMode)")
    p.add_argument("--no-mine-key", action="store_true",
                   help="don't switch the MINE layout from your mining-mode key (read-only key watching)")
    p.add_argument("--replay", metavar="STATE.json", help="mock feed from a saved /api/state snapshot (no game needed)")
    p.add_argument("--replay-alerts", action="store_true", help="with --replay: blink the HIT light red every 12 s")
    p.add_argument("--https", action="store_true", help="also serve https (self-signed) so the tablet gets a real screen Wake Lock")
    p.add_argument("--https-port", type=int, default=8443, help="https port for --https (default 8443)")
    p.add_argument("--ore-ocr", action="store_true",
                   help="read the mining RESULTS panel and, after each ping (your ping bind), scan signatures from the screen (OCR)")
    p.add_argument("--ore-config", help="ore_config.json path (region, OCR engine, your laser loadout)")
    p.add_argument("--ore-image", metavar="SCREENSHOT", help="test the ore card with a saved screenshot instead of the screen")
    p.add_argument("--proto", help="path to a .proto made by sc_make_proto")
    p.add_argument("--exe", help="read schema from this StarCitizen.exe instead of the running one")
    p.add_argument("--no-exe", action="store_true", default=True,
                   help="don't read the schema from StarCitizen.exe (default: enabled)")
    p.add_argument("--ptu-dir", default=None,
                   help="Star Citizen PTU folder (used to locate attributes.xml for the telemetry passphrase)")
    p.add_argument("--passphrase", help="5.0 Game Telemetry passphrase (or set SC_TELEMETRY_PASSPHRASE)")
    p.add_argument("--passphrase-file", help="path to Star Citizen attributes.xml containing GameTelemetryPassphrase")
    p.add_argument("--no-reflection", action="store_true", help="don't try gRPC server reflection")
    p.add_argument("--host", default="0.0.0.0", help="web server bind address (default 0.0.0.0)")
    p.add_argument("--port", type=int, default=8765, help="web server port (default 8765)")
    p.add_argument("--game-host", default="127.0.0.1")
    p.add_argument("--game-port", type=int, default=2942)
    p.add_argument("--retry", type=float, default=3.0, help="seconds between connection attempts")
    p.add_argument("--rate", type=float, default=20.0, help="requested/demo update rate (Hz)")
    p.add_argument("--push-hz", type=float, default=15.0, help="max websocket update rate (Hz)")
    p.add_argument("--actions-refresh", type=float, default=10.0, help="seconds between action list refreshes")
    p.add_argument("--request-json", help="exact TelemetryStream request as JSON (overrides auto request)")
    p.add_argument("--no-auto-request", action="store_true", help="send an empty TelemetryStream request")
    p.add_argument("--raw-path", help="gRPC path for schemaless raw mode")
    p.add_argument("--keybinds", action="store_true",
                   help="enable the keypress fallback (keys are pressed on THIS PC; see README)")
    p.add_argument("--keybinds-dry-run", action="store_true", help="log keypresses instead of sending them")
    p.add_argument("--keybinds-file", default=str(HERE / "keybinds.json"))
    p.add_argument("--actionmaps", nargs="?", const=r"C:\Program Files\Roberts Space Industries\StarCitizen\PTU"
                   r"\user\client\0\Profiles\default\actionmaps.xml",
                   help="read your Star Citizen binds from actionmaps.xml (default LIVE path if no value) and keep "
                        "the keypress fallback in sync when you rebind")
    p.add_argument("--joytokey", help="JoyToKey profile (.cfg) that turns your stick buttons into keys")
    p.add_argument("--actionmaps-poll", type=float, default=10.0, help="seconds between re-reading those files")
    p.add_argument("--extract-proto", action="store_true",
                   help="write schema/sc_telemetry_<version>.proto from the running game and exit")
    p.add_argument("-v", "--verbose", action="store_true")
    return p.parse_args(argv)


_BRIDGE_LOCK = None


def prepare_start(args, argv_list) -> int | None:
    """Single instance + port choice. Returns an exit code if the bridge should not start, else None."""
    global _BRIDGE_LOCK
    import apex_instance as ai
    explicit = any(a == "--port" or a.startswith("--port=") for a in argv_list)
    lock = ai.InstanceLock(HERE)
    if not lock.acquire():
        # another bridge of this install is starting or running: give it a moment to open its port
        port = None
        for _ in range(20):
            port, _who = ai.find_running_dash(HERE, args.port)
            if port:
                break
            time.sleep(0.25)
        print("Apex Dash is already running" + (f" (port {port})" if port else "") + ". Not starting a second copy.")
        if port:
            ai.request_show(port)
        ai.focus_dash_windows()
        return 0
    _BRIDGE_LOCK = lock
    choice = ai.choose_port(args.port, HERE)
    for line in choice["notes"]:
        print(line, flush=True)
        log.info("%s", line)
    if choice["action"] == "reuse":
        if not choice.get("other_dash"):
            ai.request_show(choice["port"])
        ai.focus_dash_windows()
        lock.release()
        return 0
    if choice["action"] == "none":
        lock.release()
        return 1
    args.port = int(choice["port"])
    args.port_fallback_from = int(choice["wanted"]) if args.port != int(choice["wanted"]) else None
    ai.write_runtime_port(HERE, args.port)
    return None


def _install_exit_watchers():
    """Bridge exits when its parent (launcher or start.bat console) goes away, and on console close."""
    try:
        import apex_lifecycle as lc
    except Exception:
        return
    if os.environ.get("APEX_DASH_JOB") != "1":
        # started from start.bat (no launcher job): own a job so the OCR worker dies with the bridge
        lc.create_kill_on_close_job()

    def stop(reason):
        log.info("stopping: %s", reason)
        try:
            import apex_instance as _ai
            _ai.clear_runtime_port(HERE)
        except Exception:
            pass
        os._exit(0)   # OCR worker sees its stdin close and exits; the job object ends any leftover
    try:
        parent = int(os.environ.get("APEX_DASH_PARENT_PID") or os.getppid())
    except ValueError:
        parent = os.getppid()
    lc.watch_parent(lambda: stop("parent process ended"), parent)
    lc.install_console_close_handler(lambda: stop("console window closed"))


def main(argv=None):
    args = parse_args(argv)
    args.ptu_dir_cli = bool(args.ptu_dir)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S")
    if args.verbose is False:
        logging.getLogger("aiohttp").setLevel(logging.WARNING)
    if args.extract_proto:
        if os.name != "nt" and not args.exe:
            print("--extract-proto needs Windows with Star Citizen running (or --exe PATH)")
            return 2
        mp = _load_make_proto()
        exe = args.exe
        if not exe:
            print("Waiting for StarCitizen.exe to start (load to the main menu)...")
            while (exe := mp.find_exe_path()) is None:
                time.sleep(2)
        s = schema_from_exe(exe, save=True)
        print(s.describe() if s else "no schema found")
        return 0
    argv_list = list(sys.argv[1:] if argv is None else argv)
    code = prepare_start(args, argv_list)
    if code is None:
        _install_exit_watchers()
    if code is not None:
        return code
    try:
        asyncio.run(main_async(args))
    except KeyboardInterrupt:
        print("stopped")
    except OSError as e:
        print(f"Could not start web server on {args.host}:{args.port}: {e}")
        print("Another app may have taken that port. Close it and start Apex Dash again.")
        return 1
    finally:
        try:
            import apex_instance as ai
            ai.clear_runtime_port(HERE)
            if _BRIDGE_LOCK is not None:
                _BRIDGE_LOCK.release()
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
