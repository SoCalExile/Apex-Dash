"""Pure view-model for the native Edge window (nativedash.py): the same read/format rules as web/apex.html,
no Qt here so it is unit-testable anywhere. All game logic stays in the bridge (apex.py / oreocr.py / Betty)."""
import re

V = "vehicle.state."
I = V + "flight.instruments."
ANN = [("pwr", "PWR"), ("wpn", "WPN"), ("thr", "THR"), ("shld", "SHLD"), ("cool", "COOL"), ("qdrv", "QDRV"),
       ("radr", "RADR"), ("prox", "PROX"), ("hit", "HIT"), ("misl", "MISL")]
INST = [("spd", "SPEED"), ("alt", "ALTITUDE"), ("ralt", "RADAR ALT"), ("vsi", "VSI"), ("gm", "G"),
        ("hdg", "HEADING"), ("h2", "H2 FUEL"), ("qt", "QT FUEL"), ("den", "ATMO")]
SYS = [("weapons", "WEAPONS", "weapons"), ("engines", "ENGINES", "engines"), ("shields", "SHIELDS", "shieldGenerators")]
CM = [("decoy_burst_down", "DECOY BURST −", ""), ("decoy_launch", "LAUNCH DECOY", "warn"),
      ("noise_launch", "LAUNCH NOISE", "warn"), ("decoy_burst_up", "DECOY BURST +", "")]
OPMODES = {2: "FLIGHT", 3: "COMBAT", 4: "TURRET", 5: "MISSILE", 6: "SCANNING", 7: "MINING", 8: "QUANTUM",
           9: "REFUEL", 11: "SALVAGE"}
DASH = "—"

MASTER_SHORT = {"NAVIGATION": "NAV", "SCM": "SCM", "STEALTH": "STL"}
OP_SHORT = {"COMBAT": "GUN", "MISSILE": "MSL", "FLIGHT": "FLT", "QUANTUM": "QT",
            "QUANTUM_NAVIGATION": "QT", "MINING": "MIN", "SALVAGE": "SLV", "TURRET": "TUR",
            "REFUEL": "REF"}


def format_mode(master: str, operator: str) -> str:
    mm = MASTER_SHORT.get(str(master or "").upper(), str(master or "").upper())
    if mm in ("", DASH, "UNSPECIFIED"):
        mm = ""
    op = str(operator or "").upper().replace("ACTOR_OPERATOR_MODE_", "")
    if op == "SCANNING":
        return "SCAN"
    short = OP_SHORT.get(op)
    if not mm:
        return short or DASH
    if not short or op in ("INACTIVE", "UNSPECIFIED"):
        return mm
    if mm == "NAV" and op == "FLIGHT":
        return "NAV FLT"
    return f"{mm} {short}"



# Mining operator mode sanity (SC 5.0): entering/exiting the pilot seat can briefly report
# operatorMode MINING on ships that cannot mine, and mining is an SCM operator mode, so a MINING
# reading while the master mode is NAV (or while not seated) is bogus. Used by the MODE readout,
# Auto-View and Betty's mining-mode callout.
MINING_SHIP_KEYS = ('prospector', 'mole', 'golem', 'roc', 'arrastra', 'orion', 'mining')


def is_mining_ship(*names) -> bool:
    blob = ' '.join(str(n or '') for n in names).lower()
    return any(k in blob for k in MINING_SHIP_KEYS)


def _op_name(operator) -> str:
    if isinstance(operator, bool) or operator is None:
        return ''
    if isinstance(operator, (int, float)):
        return OPMODES.get(int(operator), '')
    return str(operator).upper().replace('ACTOR_OPERATOR_MODE_', '')


def _loco_name(locomotion) -> str:
    if isinstance(locomotion, bool) or locomotion is None:
        return ''
    if isinstance(locomotion, (int, float)):
        return {1: 'ON_FOOT', 2: 'EVA', 3: 'SEATED'}.get(int(locomotion), '')
    return str(locomotion).upper().replace('ACTOR_LOCOMOTION_STATE_', '')


def mining_is_real(operator, master='', ship='', locomotion=None) -> bool:
    # True only for a believable MINING operator mode: a real mining ship, not in NAV master mode,
    # and not on foot / EVA. ship may be any mix of vehicle name / class name.
    if _op_name(operator) != 'MINING':
        return False
    if 'NAV' in str(master or '').upper():
        return False
    loco = _loco_name(locomotion)
    if loco and 'SEATED' not in loco and ('ON_FOOT' in loco or 'EVA' in loco):
        return False
    return is_mining_ship(ship)


def sane_operator(operator, master='', ship='', locomotion=None) -> str:
    # Operator mode with a bogus MINING reading replaced by FLIGHT.
    op = _op_name(operator)
    if op == 'MINING' and not mining_is_real(op, master, ship, locomotion):
        return 'FLIGHT'
    return op


def snake(p: str) -> str:
    return re.sub(r"([A-Z])", lambda m: "_" + m.group(1).lower(), p)


class Model:
    """Mirror of the page's S / APEX / ORE / STATUS / hasKeys, fed by the bridge websocket messages."""

    def __init__(self):
        self.S, self.APEX, self.ORE, self.keys = {}, {}, None, {}
        self.SIG, self.meta = None, {}
        self.shield_face_count = 0              # raw number of shield faces reported (1 bubble / 2 halves / 4 quadrants)
        self.ore_last_scan = None              # last ore payload in state scan/held (kept through waiting/miss)
        self.sig_hist: list[dict] = []          # newest first: {t, value, text, label}
        self.sig_table = None
        self.status = {"level": "starting", "text": "connecting…"}

    # ---- websocket messages (same handling as connect() in apex.html)
    def feed(self, m: dict) -> str | None:
        t = m.get("type")
        if t == "hello":
            self.S = dict(m.get("state") or {})
            self.keys = m.get("keybinds") or {}
            if m.get("apex"):
                self.APEX = m["apex"]
            if m.get("ore"):
                self.ore_in(m["ore"])
            if m.get("status"):
                self.status = m["status"]
            self.meta = m.get("meta") or {}
            self.sig_in(m.get("sig"))
        elif t == "sig":
            self.sig_in(m.get("sig"))
        elif t == "meta":
            self.meta = m.get("meta") or self.meta
        elif t == "delta":
            self.S.update(m.get("set") or {})
            for k in m.get("del") or []:
                self.S.pop(k, None)
        elif t == "apex":
            self.APEX = m
        elif t == "ore":
            self.ore_in(m.get("ore"))
        elif t == "status":
            self.status = m.get("status") or self.status
        elif t == "keybinds":
            self.keys = m.get("keybinds") or {}
        elif t == "action_result" and m.get("text"):
            return str(m["text"])
        return None

    def ore_in(self, ore):
        self.ORE = ore
        if isinstance(ore, dict):
            if ore.get("state") in ("scan", "held"):
                self.ore_last_scan = ore
            elif isinstance(ore.get("last"), dict) and ore["last"].get("state") in ("scan", "held"):
                self.ore_last_scan = {k: v for k, v in ore["last"].items() if k != "stale"}

    # ---- automatic ping-signature detection (the bridge's SigReader publishes these; read-only screen capture)
    def sig_in(self, sig, now=None):
        self.SIG = sig
        if not sig or not sig.get("found"):
            return
        x = sig["found"][0]
        now = now if now is not None else __import__("time").time()
        if x.get("kind") == "label":
            key, text, val = ("L:" + str(x.get("text")), str(x.get("text")), None)
        elif x.get("value"):
            val = int(x["value"])
            ex = x.get("exact") or []
            text = " · ".join(sig_label(m) for m in ex) if ex else "UNKNOWN"
            key = "V:%d" % val
        else:
            return
        if self.sig_hist and self.sig_hist[0]["key"] == key:
            if sig.get("state") == "live":
                self.sig_hist[0]["t"] = now
            return
        self.sig_hist.insert(0, {"key": key, "t": now, "value": val, "text": text})
        del self.sig_hist[6:]

    def sig_card(self, now=None) -> dict:
        return sig_card(self.SIG, self.meta, self.sig_hist, now)

    # ---- readers
    def g(self, p):
        if p in self.S:
            return self.S[p]
        return self.S.get(snake(p))

    def num(self, p):
        v = self.g(p)
        if not (isinstance(v, (int, float)) and not isinstance(v, bool)):
            v = self.g(p + ".current")
        if not (isinstance(v, (int, float)) and not isinstance(v, bool)):
            return None
        return None if abs(v) > 1e15 else v       # FLT_MAX = "no value" sentinel (e.g. altitude in space)

    def frac(self, p):
        c, m = self.g(p + ".current"), self.g(p + ".max")
        if isinstance(c, (int, float)) and m:
            return c / m
        v = self.g(p)
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            return v / 100 if v > 1.5 else v
        return None

    def en(self, p) -> str:
        v = self.g(p)
        return "" if v is None else str(v).upper()

    def avail_state(self, p):
        """Tri-state IFCS setting: True/False from Availability.active, None when telemetry has no value."""
        a = self.g(p + ".active")
        if a is None:
            a = self.g(p)
        return a if isinstance(a, bool) else None

    def flight_env(self) -> dict:
        """Atmospheric density (vehicle.flight.instruments.atmospheric_density) + IFCS gravity/wind compensation."""
        F = V + "flight.settings."
        return {"density": self.num(I + "atmosphericDensity"),
                "grav_comp": self.avail_state(F + "ifcsGravityCompensation"),
                "wind_comp": self.avail_state(F + "ifcsWindCompensation")}

    def avail(self, p) -> bool:
        a = self.g(p + ".active")
        if a is None:
            a = self.g(p)
        return bool(a)

    # ---- derived
    def tel_op(self) -> str:
        v = self.g("actor.state.operatorMode")
        if v is None:
            return ""
        if isinstance(v, (int, float)):
            return OPMODES.get(int(v), "")
        return str(v).replace("ACTOR_OPERATOR_MODE_", "")

    def op(self) -> str:
        return self.tel_op() or (self.APEX.get("manual_mode") or "")

    def mining(self) -> bool:
        return self.op() == "MINING"

    def live(self) -> bool:
        return self.status.get("level") == "live"

    def ann(self, key) -> str:
        st, c = self.en(V + "annunciators." + key), ""
        if "MAJOR" in st:
            c = "major"
        elif "MINOR" in st:
            c = "minor"
        elif "NOMINAL" in st:
            c = "nom"
        return c + (" flash" if "FLASHING" in st else "")

    def inst(self) -> dict:
        """id -> (value text, unit)"""
        def f(v, d):
            return DASH if v is None else f"{round(v, d):.{d}f}"
        def pct(v):
            return DASH if v is None else str(round(v * 100))
        n = self.num
        h2, qt = self.frac(I + "hydrogenFuel"), self.frac(I + "quantumFuel")
        return {"spd": (f(n(I + "speed"), 0), "m/s"), "alt": (f(n(I + "altitude"), 0), "m"),
                "ralt": (f(n(I + "radarAltitude"), 0), "m"), "vsi": (f(n(I + "verticalSpeedIndicator"), 1), "m/s"),
                "gm": (f(n(I + "gMeter"), 1), "G"), "hdg": (f(n(I + "heading"), 0), "°"),
                "h2": (pct(h2), "%" if h2 is not None else ""), "qt": (pct(qt), "%" if qt is not None else ""),
                "den": (f(n(I + "atmosphericDensity"), 2), "")}

    def boost(self):
        br = self.frac(I + "boost.reserves")
        col = "#ff4040" if self.g(I + "boost.critical") is True else ("#ffcc33" if self.g(I + "boost.engaged") else "#2f9be0")
        return (0 if br is None else max(0, min(100, round(br * 100)))), col

    def wall(self) -> dict:
        w = self.APEX.get("wall") or {}
        src = w.get("source") or ("manual" if w.get("manual") else "learned")
        txt = (f"max {round(w['max'])} m/s" + (" (manual)" if src == "manual" else
                                            (" (auto)" if src == "auto" else " (learned)"))) if w.get("max") \
            else "(boost to learn)"
        return {"pct": min(100, round((w.get("frac") or 0) * 100)), "warn": bool(w.get("warn")),
                "thr": round((w.get("threshold") or 0.9) * 100), "text": txt, "armed": bool(w.get("armed")),
                "source": w.get("source") or "", "auto": bool(w.get("auto"))}

    def is_ground_vehicle(self) -> bool:
        """True when seated in a ground vehicle (SC 5.0 omits vehicle.state.power.powerplants for ground vehicles)."""
        seat = str(self.g("actor.state.seatName") or self.g("actor.state.seat_name") or "").lower()
        vname = " ".join(self.ship_names()).lower() if hasattr(self, "ship_names") else ""
        blob = f"{seat} {vname}"
        if not blob.strip():
            return False
        if "seat_driver" in seat or "_driver_" in seat or seat.endswith("_driver"):
            return True
        return any(k in blob for k in (
            "spartan", "ballista", "centurion", "ursa", "nursa", "lynx",
            "cyclone", "nova", "storm", "mule", "ptv", "stv", "mtc",
            "tmbl_", "grin_", "greycat", "hoverquad", "dragonfly", "mrai_pulse", "aopoa_nox", "orig_x1",
        ))

    def power(self, sys_field) -> bool | None:
        v = self.g(V + "power." + sys_field)
        return v if isinstance(v, bool) else None

    def power_bind(self, base: str, state: bool | None) -> str:
        """per-system ON/OFF: use the explicit set-on/off bind when mapped, else the toggle (same as the page)."""
        on_b, off_b = base + "_on", base + "_off"
        if state is not None:
            alt = off_b if state else on_b
            return alt if alt in self.keys else base
        if base not in self.keys and on_b in self.keys:
            return on_b
        return base

    def chips(self):
        F = V + "flight.settings."
        return [("COUPLED", self.avail(F + "ifcsCoupled")), ("ESP", self.avail(F + "ifcsEsp")),
                ("G-SAFE", self.avail(F + "ifcsGSafe")), ("GRAV COMP", self.avail(F + "ifcsGravityCompensation")),
                ("CRUISE", self.avail(F + "ifcsCruiseMode")), ("SPD LIMIT", self.avail(F + "ifcsSpeedLimiter")),
                ("PROX ASSIST", self.avail(F + "ifcsProximityAssist")), ("STABILITY", self.avail(F + "ifcsStability")),
                ("LIGHTS", bool(self.g(V + "lightsEnabled")))]

    def shield_faces(self) -> tuple[float | None, list[float]]:
        """Return (overall_level 0..1 or None, list of up to 4 face values 0..1)."""
        lvl = self.frac(V + "shields.level")
        faces = []
        for idx in range(4):
            v = self.num(f"{V}shields.faces.{idx}")
            if v is None:
                break
            faces.append(max(0.0, min(1.0, v / 100.0 if v > 1.5 else v)))
        self.shield_face_count = len(faces)
        if not faces and lvl is not None:
            faces = [lvl, lvl, lvl, lvl]
        elif len(faces) == 1:
            faces = [faces[0]] * 4
        elif len(faces) == 2:
            faces = [faces[0], faces[1], faces[0], faces[1]]
        return lvl, faces[:4]

    def armor(self) -> float | None:
        """Optional armor integrity 0..1, or None when telemetry has no armor field (SC 5.0 has none)."""
        for key in ("vehicle.armor", "vehicle.hull_armor", V + "armor", V + "hull_armor", V + "armor.integrity"):
            v = self.frac(key)
            if v is not None:
                return max(0.0, min(1.0, v))
        return None

    def countermeasures(self) -> dict:
        """Return {'decoy': int|None, 'noise': int|None} from weapons.countermeasures."""
        out = {"decoy": None, "noise": None}
        for idx in range(6):
            t = self.en(f"weapons.countermeasures.{idx}.type")
            a = self.num(f"weapons.countermeasures.{idx}.amount")
            if not t and a is None:
                break
            if "DECOY" in t and a is not None:
                out["decoy"] = int(a)
            elif "NOISE" in t and a is not None:
                out["noise"] = int(a)
        return out

    def master_mode(self) -> str:
        mm = self.en(V + "masterMode.mode").replace("VEHICLE_MASTER_MODE_", "")
        if mm == "NAVIGATION":
            return "NAV"
        if mm == "UNSPECIFIED":
            return DASH
        return mm or DASH

    def ship_names(self) -> str:
        return " ".join(str(self.g(V + k) or "") for k in ("name", "className", "class_name"))

    def mode_label(self) -> str:
        """Short MODE readout: master mode + operator mode, e.g. SCM GUN, SCM MSL, SCAN, NAV QT, NAV FLT.
        A bogus MINING operator mode (non-mining ship, NAV master mode, on foot) reads as FLIGHT."""
        op = sane_operator(self.tel_op(), self.en(V + 'masterMode.mode'), self.ship_names(),
                           self.locomotion() if hasattr(self, 'locomotion') else '')
        return format_mode(self.master_mode(), op)

    def kvs(self):
        gear = self.en(V + "flight.state.gear").replace("VEHICLE_COMPONENT_DEPLOYMENT_STATE_", "")
        door = self.en(V + "doors.openState").replace("DOOR_OPEN_STATE_", "")
        lock = self.en(V + "doors.lockState").replace("DOOR_LOCK_STATE_", "")
        sh, hull = self.frac(V + "shields.level"), self.frac(V + "health")
        qt = self.quantum()
        cs = self.g("actor.state.crimeStat")
        ra = self.num(I + "radarAltitude")
        alerts = self.APEX.get("alerts") or []
        qtxt = qt["summary"]
        return [("GEAR", gear or DASH, "DEPLOY" not in gear and ra is not None and ra < 40),
                ("LANDED", "YES" if self.g(V + "flight.state.isLanded") else "NO", False),
                ("DOORS", (door or DASH) + (" · " + lock if lock else ""), door == "OPENED"),
                ("SHIELDS", DASH if sh is None else f"{round(sh * 100)}%", sh is not None and sh < 0.05),
                ("HULL", DASH if hull is None else f"{round(hull * 100)}%", hull is not None and hull < 0.5),
                ("QUANTUM", qtxt, False),
                ("CRIMESTAT", DASH if cs is None else str(cs), bool(isinstance(cs, (int, float)) and cs > 0)),
                ("MASTER MODE", self.master_mode(), False),
                ("ALERTS", ", ".join(alerts).replace("_", " ") or "none", len(alerts) > 0)]

    # ---- 5.0 telemetry helpers (location, quantum, tracked contract, game/debug)
    def location(self) -> dict:
        parts = []
        for idx in range(8):
            name = self.g(f"actor.state.location.hierarchy.{idx}.displayName")
            if not name:
                name = self.g(f"actor.state.location.hierarchy.{idx}.id")
            if not name:
                break
            parts.append(str(name))
        jur = self.g("actor.state.location.jurisdiction.displayName") or self.g("actor.state.location.jurisdiction.id")
        arm = bool(self.g("actor.state.location.armisticeZone"))
        return {
            "hierarchy": parts,
            "breadcrumb": " › ".join(parts),
            "jurisdiction": str(jur) if jur else "",
            "armistice": arm,
        }

    def quantum(self) -> dict:
        Q = V + "quantumTravel."
        raw_st = self.en(Q + "state")
        st = re.sub(r"^.*_STATE_", "", raw_st) or ""
        spool = self.num(Q + "spoolRatio")
        calib = self.num(Q + "calibrationRatio")
        dest = self.g(Q + "destination.displayName") or self.g(Q + "destination.id") or ""
        eta = self.num(Q + "etaSeconds")
        dist = self.num(Q + "remainingDistanceM")
        eta_txt = ""
        if eta is not None and eta >= 0:
            sec = int(round(eta))
            eta_txt = f"{sec // 60:02d}:{sec % 60:02d}" if sec >= 60 else f"{sec}s"
        dist_txt = ""
        if dist is not None and dist >= 0:
            if dist >= 1e9:
                dist_txt = f"{dist / 1e9:.1f} Gm"
            elif dist >= 1e6:
                dist_txt = f"{dist / 1e6:.1f} Mm"
            elif dist >= 1e3:
                dist_txt = f"{dist / 1e3:.0f} km"
            else:
                dist_txt = f"{dist:.0f} m"
        bits = [st or DASH]
        if spool and st not in ("OFF", "TRAVELING"):
            bits.append(f"{round(spool * 100)}%")
        if calib and st in ("ALIGNING", "IDLE"):
            bits.append(f"CAL {round(calib * 100)}%")
        if dest and st not in ("", "OFF"):
            bits.append(f"→ {dest}")
        if eta_txt and st in ("TRAVELING", "ALIGNING"):
            bits.append(eta_txt)
        return {
            "state": st or DASH,
            "spool": spool,
            "calibration": calib,
            "destination": str(dest),
            "eta_seconds": eta,
            "eta_text": eta_txt,
            "remaining_distance_m": dist,
            "distance_text": dist_txt,
            "summary": " ".join(bits),
        }

    def contract(self) -> dict:
        Cs, Cc = "actor.state.tracked_contract.details.", "actor.state.trackedContract.details."
        title = self.g(Cs + "title") or self.g(Cc + "title") or ""
        obj = self.g(Cs + "current_objective.text") or self.g(Cc + "currentObjective.text") or ""
        done = self.num(Cs + "objectives_completed")
        if done is None:
            done = self.num(Cc + "objectivesCompleted")
        total = self.num(Cs + "objectives_total")
        if total is None:
            total = self.num(Cc + "objectivesTotal")
        giver = self.g(Cs + "giver_name") or self.g(Cc + "giverName") or ""
        prog = f"{int(done)}/{int(total)}" if (done is not None and total) else ""
        return {
            "title": str(title),
            "giver": str(giver),
            "objective": str(obj),
            "done": int(done) if done is not None else None,
            "total": int(total) if total is not None else None,
            "progress": prog,
        }

    def game_info(self) -> dict:
        st = self.en("game.state").replace("GAME_STATE_", "")
        menu = bool(self.g("game.menuOpen"))
        mode = self.g("game.gameMode") or ""
        fps = self.num("game.debug.fps")
        ping = self.num("game.debug.network.pingMs")
        srv_fps = self.num("game.debug.server.fps")
        vram_u = self.num("game.debug.vram.usedMb")
        vram_b = self.num("game.debug.vram.budgetMb")
        shard = self.g("game.debug.shardName") or self.g("game.debug.shardId") or ""
        return {
            "state": st,
            "menu_open": menu,
            "game_mode": str(mode),
            "fps": fps,
            "ping_ms": ping,
            "server_fps": srv_fps,
            "vram_used_mb": vram_u,
            "vram_budget_mb": vram_b,
            "shard": str(shard),
        }

    def status_strip(self) -> str:
        """Compact single-line 5.0 telemetry bar: Location/Armistice, QT, Contract, FPS/SRV/Ping."""
        segs = []
        loc = self.location()
        if loc["breadcrumb"]:
            s = loc["breadcrumb"]
            if loc["armistice"]:
                s += " [ARMISTICE]"
            elif loc["jurisdiction"]:
                s += f" ({loc['jurisdiction']})"
            segs.append(s)
        qt = self.quantum()
        if qt["state"] not in (DASH, "OFF", "UNSPECIFIED") and (qt["destination"] or qt["eta_text"]):
            q = f"QT {qt['state']}"
            if qt["destination"]:
                q += f" → {qt['destination']}"
            if qt["eta_text"]:
                q += f" {qt['eta_text']}"
            if qt["distance_text"]:
                q += f" ({qt['distance_text']})"
            segs.append(q)
        ct = self.contract()
        if ct["title"]:
            c = ct["title"]
            if ct["progress"]:
                c += f" [{ct['progress']}]"
            if ct["objective"]:
                c += f": {ct['objective']}"
            segs.append(c)
        gi = self.game_info()
        dbg = []
        if gi["fps"] is not None:
            dbg.append(f"FPS {round(gi['fps'])}")
        if gi["server_fps"] is not None:
            dbg.append(f"SRV {gi['server_fps']:.1f}")
        if gi["ping_ms"] is not None:
            dbg.append(f"{round(gi['ping_ms'])} ms")
        if gi["vram_used_mb"] is not None and gi["vram_budget_mb"]:
            dbg.append(f"VRAM {gi['vram_used_mb'] / 1024:.1f}/{gi['vram_budget_mb'] / 1024:.1f}G")
        if gi["state"] and gi["state"] != "IN_GAME":
            dbg.insert(0, gi["state"].replace("_", " "))
        elif gi["menu_open"]:
            dbg.insert(0, "MENU")
        if dbg:
            segs.append(" · ".join(dbg))
        return "   │   ".join(segs)

    def mining_power(self):
        mp = self.APEX.get("mining_power") or {}
        src = "(synced to game)" if mp.get("source") == "telemetry" else \
            ("(estimated)" if mp.get("synced") else "(estimated · press RE-SYNC once)")
        return mp.get("pct"), src

    def ore_status(self, o) -> str:
        """One-line status for the ore card when the reader is not showing a fresh scan."""
        st = o.get("state")
        if st == "off":
            return "MINING MODE OFF"
        if st == "miss":
            return "COULDN'T READ THIS PING"
        if st == "waiting":
            return "READING THIS PING…" if o.get("why") == "ping" else "PING TO READ THE HUD"
        return str(o.get("text") or o.get("why") or st or "")

    def ore_html(self, px) -> str:
        """Ore card as Qt rich text (px: callable vh -> pixels). While the reader waits for / reads a ping, or
        couldn't read it, the last scan stays on screen (dimmed) with a one-line status above it, instead of the
        card flipping to status text and back on every ping."""
        o = self.ORE
        if not o:
            return f'<span style="color:#6d8aa5">ping a rock in mining mode</span>'
        if o.get("state") in ("scan", "held"):
            return self._ore_card(o, px, dim=False)
        last = o.get("last") if isinstance(o.get("last"), dict) and o["last"].get("state") in ("scan", "held") else None
        last = last or self.ore_last_scan
        status = self.ore_status(o)
        col = "#ff9aa1" if o.get("state") in ("miss", "unreadable") else "#ffcc33" if o.get("state") == "off" else "#8aa6c0"
        head = f'<div style="font-size:{px(2.4)}px;font-weight:800;color:{col}">{esc(status)}</div>'
        if last and o.get("state") in ("off", "waiting", "miss"):
            return head + f'<div style="color:#6d8aa5;font-size:{px(2)}px">last scan (stale)</div>' + self._ore_card(last, px, dim=True)
        if o.get("state") in ("off", "waiting", "miss"):
            return head
        return f'<span style="color:#6d8aa5">{esc(status)}</span>'

    def _ore_card(self, o, px, dim=False) -> str:
        s, c, v = o.get("scan") or {}, o.get("crack") or {}, o.get("value") or {}
        rows = [("MASS", s.get("mass") or DASH), ("RES", DASH if s.get("res") is None else f"{s['res']}%"),
                ("INST", s.get("inst") or DASH), ("COMP", f"{s.get('comp_scu') or DASH} SCU")]
        rows += [(x.get("name") or "?", f"{x.get('pct')}%") for x in (s.get("ores") or [])]
        kc, vc, hc = ("#5f7387", "#7a8fa3", "#8aa6c0") if dim else ("#cfe7ff", "#e8f4ff", "#e8f4ff")
        h = f'<div style="font-size:{px(3.4)}px;font-weight:800;color:{hc}">{esc(s.get("rock") or "ROCK")}</div>'
        h += '<table width="100%" cellspacing="0" cellpadding="1">' + "".join(
            f'<tr><td style="color:{kc}">{esc(k)}</td><td align="right" style="color:{vc};font-weight:700">'
            f'{esc(str(val))}</td></tr>' for k, val in rows) + "</table>"
        if c.get("verdict"):
            vd = c["verdict"]
            col = "#7dffbe" if re.match(r"^(CAN|EASY|OK)", vd) else ("#ffcc33" if "NEED" in vd else "#ff6b6b")
            if dim:
                col = "#6d8aa5"
            h += (f'<div style="font-size:{px(3)}px;font-weight:800;color:{col}">{esc(vd.replace("_", " "))}</div>'
                  f'<div style="color:#8aa6c0;font-size:{px(2.2)}px">{esc(c.get("why") or "")}</div>')
        if v.get("total"):
            h += (f'<table width="100%"><tr><td>EST. VALUE</td><td align="right" style="font-weight:700;color:{vc}">'
                  f'{v["total"]:,} aUEC</td></tr></table>')
        return h


def esc(t) -> str:
    return str(t).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


# --------------------------------------------------------------------------- radar scan signature (ping) lookup
# Port of sigLookup / sigText in web/index.html. signatures.json (served by the bridge at /signatures.json) is the
# editable table; SIG_DEFAULT is the same built-in copy the web page falls back to.
SIG_DEFAULT = {"types": [["Quantainium", 3170, 2], ["Stileron", 3185, 2], ["Savrilium", 3200, 2], ["Ouratite", 3370, 3],
    ["Riccite", 3385, 3], ["Lindinium", 3400, 3], ["Beryl", 3540, 4], ["Taranite", 3555, 4], ["Borase", 3570, 4],
    ["Gold", 3585, 4], ["Bexalite", 3600, 4], ["Laranite", 3825, 5], ["Aslarite", 3840, 5], ["Titanium", 3855, 5],
    ["Tungsten", 3870, 5], ["Agricium", 3885, 5], ["Torite", 3900, 5], ["Hephaestanite", 4180, 6], ["Tin", 4195, 6],
    ["Quartz", 4210, 6], ["Corundum", 4225, 6], ["Copper", 4240, 6], ["Silicon", 4255, 6], ["Iron", 4270, 6],
    ["Aluminium", 4285, 6], ["Ice", 4300, 6], ["Gems (ROC)", 4000, 25, "ROC"], ["Gems (FPS)", 3000, 25, "FPS"],
    ["Salvage", 2000, 15, "SALVAGE"], ["Salvage", 1700, 1, "SALVAGE"], ["Salvage", 1850, 1, "SALVAGE"],
    ["Salvage", 2400, 1, "SALVAGE"], ["Salvage", 3000, 1, "SALVAGE"]], "near_tolerance": 0.10}
SIG_PROMPT = "Type the signature number from your scan ping."


def default_sig_table() -> dict:
    return {"types": [{"name": t[0], "base": t[1], "max": t[2], "category": t[3] if len(t) > 3 else "SHIP"}
                      for t in SIG_DEFAULT["types"]], "near_tolerance": SIG_DEFAULT["near_tolerance"]}


def load_sig_table(path=None) -> tuple[dict, bool]:
    """-> (table, from_file)."""
    import json
    from pathlib import Path
    p = Path(path) if path else Path(__file__).resolve().parent / "signatures.json"
    try:
        t = json.loads(p.read_text(encoding="utf-8-sig"))
        if t.get("types"):
            return t, True
    except Exception:
        pass
    return default_sig_table(), False


def fmt_sig(v) -> str:
    return f"{int(v):,}"


def sig_label(m: dict) -> str:
    """ship rocks: '2× Gold'; ROC / FPS gems and salvage: 'Gems (ROC) ×4'."""
    ship = not m.get("category") or m.get("category") == "SHIP"
    return f"{m['n']}× {m['name']}" if ship else f"{m['name']} ×{m['n']}"


def sig_lookup(v: int, table: dict | None = None) -> dict:
    t = table or default_sig_table()
    tol = float(t.get("near_tolerance") or 0.10)
    exact, near = [], []
    for ty in t.get("types") or []:
        for n in range(1, int(ty.get("max", 1)) + 1):
            x = ty["base"] * n
            m = {"name": ty["name"], "n": n, "value": x, "category": ty.get("category") or "SHIP"}
            if x == v:
                exact.append(m)
            elif abs(x - v) <= tol * v:
                near.append({**m, "diff": x - v})
    near.sort(key=lambda m: (abs(m["diff"]), m["n"]))
    seen, uniq = set(), []
    for m in exact:                      # a wreck and one panel both read 2,000: show "Salvage ×1" once
        k = sig_label(m)
        if k not in seen:
            seen.add(k)
            uniq.append(m)
    return {"exact": uniq, "near": near[:3]}


def sig_text(v: int, table: dict | None = None) -> tuple[bool, str, list[str]]:
    """-> (exact match?, headline, detail lines)"""
    r = sig_lookup(v, table)
    if r["exact"]:
        return True, f"{fmt_sig(v)} = " + " · ".join(sig_label(m) for m in r["exact"]), []
    if r["near"]:
        lines = [f"{fmt_sig(m['value'])} = {sig_label(m)} ({'+' if m['diff'] > 0 else '−'}{fmt_sig(abs(m['diff']))})"
                 for m in r["near"]]
        return False, f"{fmt_sig(v)}: no exact match", lines
    return False, f"{fmt_sig(v)}: no match in signatures.json", []


class SigPad:
    """Digits typed on the ping number pad (same rules as the web pad)."""

    def __init__(self, table: dict | None = None, max_len: int = 7):
        self.table = table
        self.val = ""
        self.max_len = max_len

    def key(self, k: str):
        if k == "C":
            self.val = ""
        elif k == "B":
            self.val = self.val[:-1]
        elif k.isdigit() and len(self.val) < self.max_len:
            self.val = (self.val + k).lstrip("0")

    @property
    def display(self) -> str:
        return fmt_sig(int(self.val)) if self.val else DASH

    def result(self) -> tuple[str, str, list[str]]:
        """-> (state 'prompt'|'exact'|'none', headline, details)"""
        if not self.val or int(self.val) < 1000:
            return "prompt", SIG_PROMPT, []
        ok, head, lines = sig_text(int(self.val), self.table)
        return ("exact" if ok else "none"), head, lines


# --------------------------------------------------------------------------- Betty config panel
# (callout id, label) in panel order; the ids are apex.ALERTS (a test keeps the two in step).
BETTY_ROWS = [
    [("pull_up", "Pull up"), ("terrain", "Terrain"), ("sink_rate", "Sink rate"), ("gear_up", "Landing gear"),
     ("over_g", "Over G"), ("boost_critical", "Boost critical"), ("speed_wall", "Speed wall")],
    [("interdiction", "Quantum interdiction"), ("missile", "Missile"), ("hit", "Taking damage"), ("proximity", "Proximity"), ("radar", "Radar warning"),
     ("shields_down", "Shields down"), ("hull_50", "Hull 50%"), ("hull_25", "Hull 25%")],
    [("power", "Power failure"), ("weapons", "Weapons fault"), ("thrusters", "Thruster fault"),
     ("shield_fault", "Shield fault"), ("coolers", "Overheat"), ("quantum", "Quantum fault"), ("crimestat", "Crime stat")],
    [("bingo_fuel", "Bingo fuel"), ("qt_fuel_low", "QT fuel low"), ("health_low", "Health low"),
     ("body_temp", "Body temp"), ("door_open", "Door open"), ("mining_mode", "Mining mode"), ("calibrated", "Calibrated"),
     ("check_helmet", "Check helmet")],
]
BETTY_PRESETS = [("all", "ALL ON"), ("combat", "COMBAT"), ("mining_quiet", "MINING QUIET"), ("essentials", "ESSENTIALS ONLY")]


BETTY_PACKS = [("standard", "STANDARD")]
BETTY_VOICES = [("hornet", "HORNET (F/A-18)"), ("aegis", "AEGIS (DEEP AI)"), ("viper", "VIPER (F-16)"), ("rita", "RITA (SU-27)"),
                ("typhoon", "TYPHOON (RAF)"), ("gpws", "GPWS (HEAVY)"), ("warthog", "WARTHOG (A-10)"),
                ("dry_ai", "DRY AI"), ("wso", "WSO")]
BETTY_FX = [("deep", "DEEP"), ("bass", "BASS"), ("robot", "ROBOT"), ("comms", "COMMS"), ("shimmer", "AI SHIMMER"), ("reverb", "REVERB")]   # stackable layers
_FX_LEGACY = {"holo": ["shimmer", "reverb"]}


def betty_fx_layers(fx) -> list:
    """Betty VOICE FX from the bridge (a layer list, or a legacy string) -> ordered list of active layers."""
    order = [n for n, _ in [("deep", 0), ("bass", 0), ("robot", 0), ("shimmer", 0), ("comms", 0), ("reverb", 0)]]
    if isinstance(fx, str):
        import re
        items = []
        for tok in re.split(r"[+,;|\s]+", fx.strip().lower()):
            items.extend(_FX_LEGACY.get(tok, [tok]))
    elif isinstance(fx, (list, tuple, set)):
        items = [str(v).strip().lower() for v in fx]
        items = [y for v in items for y in _FX_LEGACY.get(v, [v])]
    else:
        items = []
    return [l for l in order if l in items]


def _betty_pitch(v) -> int:
    """Betty TIMBRE semitones from the bridge -> int clamped to -12..+4 (invalid -> 0)."""
    if isinstance(v, bool) or v is None:
        return 0
    try:
        return max(-12, min(4, int(round(float(v)))))
    except (TypeError, ValueError, OverflowError):
        return 0


def betty_state(apex: dict | None) -> dict:
    """What the Betty section shows, from the bridge's apex message (defaults until the first one arrives)."""
    a = apex or {}
    b = a.get("betty") or {}
    return {"radr_chime": b.get("radr_chime", True) is not False,
            "radr_chime_style": b.get("radr_chime_style") if b.get("radr_chime_style") in ("f18_rwr", "whoop_rwr") else "f18_rwr",
            "muted": bool(a.get("muted")), "disabled": set(b.get("disabled") or []),
            "volume": int(b.get("volume", 100)), "preset": b.get("preset") or "all", "known": bool(b),
            "pack": "standard", "voice": b.get("voice") or "hornet",
            "fx": betty_fx_layers(b.get("fx")),
            "pitch_st": _betty_pitch(b.get("pitch_st", 0))}


# --------------------------------------------------------------------------- auto ping detection: what the card shows
def _conf(x: dict) -> tuple[str, str]:
    """(level HIGH|MEDIUM|LOW|UNKNOWN, text) from the OCR vote counts the bridge reports."""
    votes, reads = int(x.get("votes") or 0), int(x.get("reads") or 0)
    frames = int(x.get("frames") or 1)
    if x.get("unknown"):
        return "UNKNOWN", f"read clearly ({votes}/{reads} reads agree) but the number is not in signatures.json"
    if not reads:
        return "MEDIUM", "confidence unknown"
    r = votes / reads if frames == 1 else min(1.0, votes / max(1, reads))
    lvl = "HIGH" if r >= 0.8 else ("MEDIUM" if r >= 0.5 else "LOW")
    extra = " · 2 frames agree" if frames == 2 else ""
    return lvl, f"{lvl} confidence · {votes}/{reads} OCR reads agree{extra}"


def sig_card(sig, meta=None, hist=None, now=None) -> dict:
    """View-model of the ping panel. status: live | held | label | waiting | off.
    lines: ore type(s) and rock count(s), e.g. ['2× Gold']."""
    import time
    meta = meta or {}
    hist = hist or []
    now = now if now is not None else time.time()
    last = None
    if hist:
        h = hist[0]
        last = {"value": h["value"], "text": h["text"], "ago_s": max(0, round(now - h["t"]))}
    card = {"status": "waiting", "status_text": "WAITING FOR A PING", "value": None, "lines": [], "rarity": "",
            "conf_level": "", "conf_text": "", "note": "", "last": last,
            "history": [{"value": h["value"], "text": h["text"], "ago_s": max(0, round(now - h["t"]))} for h in hist[:4]],
            "trigger": str(meta.get("sig_trigger") or ""), "region": str(meta.get("sig_region") or "")}
    ocr = meta.get("ore_ocr")
    f = (sig or {}).get("found") or []
    if f:
        x = f[0]
        held = (sig or {}).get("state") == "held"
        card["status"] = "label" if x.get("kind") == "label" else ("held" if held else "live")
        age = round((sig or {}).get("age") or 0)
        card["status_text"] = f"HELD · seen {age} s ago" if held else "● LIVE FROM HUD"
        if x.get("kind") == "label":
            card["lines"] = [str(y.get("text")) for y in f]
            card["note"] = "planet ping marker: deposit name and distance (no signature number)"
            return card
        card["value"] = int(x["value"])
        ex = x.get("exact") or []
        card["lines"] = [sig_label(m) for m in ex] if ex else ["UNKNOWN"]
        r = {m.get("rarity") for m in ex if m.get("rarity") and (m.get("category") or "SHIP") == "SHIP"}
        card["rarity"] = ", ".join(sorted(r))
        card["conf_level"], card["conf_text"] = _conf(x)
        notes = []
        if len(ex) > 1:
            notes.append("same signature, either is possible")
        if x.get("alts"):
            notes.append("also read as " + ", ".join(fmt_sig(a["value"]) for a in x["alts"]) + " (fewer reads)")
        card["note"] = " · ".join(notes)
        return card
    if (sig or {}).get("state") == "error":
        card.update(status="off", status_text="AUTO-DETECT ERROR", note=str((sig or {}).get("text") or ""))
    elif not ocr:
        card.update(status="off", status_text="AUTO-DETECT OFF",
                    note="the bridge was not started with --ore-ocr (the Dash launcher does this when ore_ocr is on)")
    return card


# ---------------------------------------------------------------------------
# 5.0 debug / weapons / actor helpers (GameFrame.debug, WeaponsFrame, ActorFrame)
# ---------------------------------------------------------------------------
def _Model_debug_stats(self) -> dict:
    """PC + server stats from GameFrame.debug (all optional -> None when absent)."""
    n = self.num
    return {
        "fps": n("game.debug.fps"),
        "frame_time_ms": n("game.debug.frame_time_ms"),
        "gpu_ms": n("game.debug.gpu_ms"),
        "vram_used_mb": n("game.debug.vram.used_mb"),
        "vram_budget_mb": n("game.debug.vram.budget_mb"),
        "ping_ms": n("game.debug.network.ping_ms"),
        "loss_pct": n("game.debug.network.packet_loss_percent"),
        "server_fps": n("game.debug.server.fps"),
        "hitch_count": n("game.debug.server.hitch_count"),
        "shard_name": str(self.g("game.debug.shard_name") or ""),
        "shard_id": str(self.g("game.debug.shard_id") or ""),
    }


def _Model_weapons(self) -> dict:
    """WeaponsFrame: preset + settings + weapon rack."""
    W = "weapons."
    idx = self.num(W + "preset_index")
    name = self.g(W + "preset_name") or ""
    rack = []
    for i in range(24):
        nm = self.g(f"{W}weapons.{i}.name")
        pw = self.g(f"{W}weapons.{i}.is_powered")
        rd = self.g(f"{W}weapons.{i}.ready_to_fire")
        cp = self.g(f"{W}weapons.{i}.contained_in_preset")
        if nm is None and pw is None and rd is None and cp is None:
            break
        rack.append({"name": str(nm or f"WEAPON {i + 1}"), "powered": pw is True,
                     "ready": rd is True, "in_preset": cp is True})
    st = {}
    for k in ("gimbals_locked", "staggered_fire", "use_lag_pips", "precision_lines",
              "use_single_pips", "magnified_ui"):
        v = self.g(W + "settings." + k)
        st[k] = v if isinstance(v, bool) else None
    present = bool(rack) or idx is not None or bool(name) or any(v is not None for v in st.values())
    return {"preset_index": int(idx) if idx is not None else None, "preset_name": str(name),
            "weapons": rack, "settings": st, "present": present}


def _gauge_pair(self, p):
    c, m = self.num(p + ".current"), self.num(p + ".max")
    frac = None
    if c is not None and m:
        frac = max(0.0, min(1.0, c / m))
    elif c is None:
        v = self.num(p)
        if v is not None:
            frac = max(0.0, min(1.0, v / 100.0 if v > 1.5 else v))
    return frac, c, m


def _Model_vitals(self) -> dict:
    out = {}
    for k in ("health", "oxygen", "hunger", "thirst", "body_temperature"):
        f, c, m = _gauge_pair(self, "actor.vitals." + k)
        out[k] = {"frac": f, "current": c, "max": m}
    out["heart_rate"] = self.num("actor.vitals.heart_rate")
    out["intoxication"] = self.num("actor.vitals.intoxication_level")
    out["gravity"] = self.num("actor.vitals.gravity")
    out["pressure"] = self.num("actor.vitals.pressure")
    return out


def _Model_environment(self) -> dict:
    b = self.g("actor.environment.breathable_atmosphere")
    return {
        "external_temperature": self.num("actor.environment.external_temperature"),
        "ambient_radiation_rate": self.num("actor.environment.ambient_radiation_rate"),
        "breathable": b if isinstance(b, bool) else None,
    }


def _Model_locomotion(self) -> str:
    v = self.g("actor.state.locomotion")
    if v is None:
        return ""
    if isinstance(v, (int, float)):
        return {1: "ON_FOOT", 2: "EVA", 3: "SEATED"}.get(int(v), "")
    return str(v).replace("ACTOR_LOCOMOTION_STATE_", "").replace("UNSPECIFIED", "")


def _Model_actor_info(self) -> dict:
    cs = self.g("actor.state.crime_stat")
    return {
        "uec": self.num("actor.state.uec_balance"),
        "crime_stat": cs if isinstance(cs, (int, float)) and not isinstance(cs, bool) else None,
        "player_name": str(self.g("actor.state.player_name") or ""),
        "crew_role": self.en("actor.state.crew_role").replace("ACTOR_CREW_ROLE_", ""),
        "seat_name": str(self.g("actor.state.seat_name") or ""),
        "locomotion": self.locomotion(),
    }


Model.debug_stats = _Model_debug_stats
Model.weapons = _Model_weapons
Model.vitals = _Model_vitals
Model.environment = _Model_environment
Model.locomotion = _Model_locomotion
Model.actor_info = _Model_actor_info


# --------------------------------------------------------------------------- emotes: Star Citizen chat slash commands
# (group title, [(slash command without '/', button label), ...]). One source of truth for the native Dash,
# the tablet web UI, the bridge allowlist and tests.
EMOTE_GROUPS = [
    ("SOCIAL", [("wave", "WAVE"), ("salute", "SALUTE"), ("greet", "GREET"), ("bow", "BOW"), ("cheer", "CHEER"),
                ("clap", "CLAP"), ("laugh", "LAUGH"), ("agree", "AGREE"), ("disagree", "DISAGREE"),
                ("point", "POINT"), ("whistle", "WHISTLE")]),
    ("COMBAT SIGNALS", [("forward", "MOVE UP"), ("stop", "HOLD / STOP"), ("left", "LEFT"), ("right", "RIGHT"),
                        ("yes", "AFFIRMATIVE"), ("no", "NEGATIVE"), ("threaten", "THREATEN"), ("wait", "WAIT"),
                        ("inspect", "INSPECT")]),
    ("STANCE & FUN", [("dance", "DANCE"), ("sit", "SIT"), ("kneel", "KNEEL"), ("sleep", "SLEEP"), ("stand", "STAND"),
                      ("atease", "AT EASE"), ("attention", "ATTENTION"), ("flex", "FLEX"), ("bored", "BORED"),
                      ("cry", "CRY"), ("gasp", "GASP"), ("gloat", "GLOAT"), ("mad", "MAD"), ("rude", "RUDE"),
                      ("chicken", "CHICKEN"), ("burp", "BURP"), ("smell", "SMELL"), ("failure", "FAILURE")]),
]
EMOTE_COMMANDS = frozenset(cmd for _, items in EMOTE_GROUPS for cmd, _ in items)


# ---------------------------------------------------------------------------
# Remaining 5.0 telemetry extras (tracked contract, armistice, transformation, light amp,
# force feedback, verse clock, perf/net, extra IFCS flags). Pure readers over the flat state.
# ---------------------------------------------------------------------------
import math


def _tx_num(v):
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, str):
        try:
            v = float(v)
        except ValueError:
            return None
    if not isinstance(v, (int, float)) or not math.isfinite(v) or abs(v) > 1e17:
        return None
    return v


def _Model_tx_contract(self):
    """Tracked contract -> {id,title,giver,objective,done,total,ends_at_ms} or None when nothing is tracked."""
    C = "actor.state.tracked_contract.details."
    vals = {k: self.g(C + k) for k in ("contract_id", "title", "giver_name", "current_objective.text",
                                       "objectives_completed", "objectives_total", "ends_at_unix_ms")}
    if all(v in (None, "", 0, False) for v in vals.values()):
        return None
    done, total = _tx_num(vals["objectives_completed"]), _tx_num(vals["objectives_total"])
    ends = _tx_num(vals["ends_at_unix_ms"]) or 0
    return {"id": str(vals["contract_id"] or ""), "title": str(vals["title"] or ""),
            "giver": str(vals["giver_name"] or ""), "objective": str(vals["current_objective.text"] or ""),
            "done": int(done) if done is not None else 0, "total": int(total) if total is not None else 0,
            "ends_at_ms": int(ends) if ends > 0 else 0}


def _Model_tx_transformation(self) -> str:
    v = self.g(V + "flight.state.transformation")
    if v is None:
        return ""
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return {1: "RETRACTED", 2: "DEPLOYING", 3: "DEPLOYED", 4: "RETRACTING"}.get(int(v), "")
    s = str(v).upper().replace("VEHICLE_COMPONENT_DEPLOYMENT_STATE_", "")
    return s if s in ("RETRACTED", "DEPLOYING", "DEPLOYED", "RETRACTING") else ""


def _Model_tx_ffb(self) -> dict:
    def f(p):
        v = _tx_num(self.g(p))
        return 0.0 if v is None else max(0.0, min(1.0, float(v)))
    mags = []
    for ax in "xyz":
        rr = _tx_num(self.g("force_feedback.angular." + ax + ".resistance")) or 0.0
        dd = _tx_num(self.g("force_feedback.angular." + ax + ".damping")) or 0.0
        mags.append(math.hypot(rr, dd))
    ang = math.sqrt(sum(m * m for m in mags) / 3.0)
    return {"stick_shaker": f("force_feedback.stick_shaker"), "gunfire": f("force_feedback.gunfire"),
            "angular_mag": round(max(0.0, min(1.0, ang)), 4)}


def _Model_tx_verse_time(self) -> int:
    for p in ("game.debug.universe_time_unix_ms", "header.game_time_unix_ms"):
        v = _tx_num(self.g(p))
        if v and v > 0:
            return int(v)
    return 0


def _Model_tx_perf(self) -> dict:
    n = lambda p: _tx_num(self.g(p))  # noqa: E731
    main, rend, gpu = n("game.debug.main_thread_ms"), n("game.debug.render_thread_ms"), n("game.debug.gpu_ms")
    gside = gpu if gpu is not None else rend
    bottleneck = ""
    if main is not None and gside is not None and (main > 0 or gside > 0):
        bottleneck = "CPU" if main >= gside else "GPU"
    nin, nout = n("game.debug.network.bits_per_second_in"), n("game.debug.network.bits_per_second_out")
    r = lambda v: None if v is None else round(float(v), 1)  # noqa: E731
    return {"main_ms": r(main), "render_ms": r(rend), "gpu_ms": r(gpu), "bottleneck": bottleneck,
            "srv_min_ms": r(n("game.debug.server.min_frame_time_ms")),
            "srv_max_ms": r(n("game.debug.server.max_frame_time_ms")),
            "net_in_kbps": None if nin is None else round(nin / 1000.0, 1),
            "net_out_kbps": None if nout is None else round(nout / 1000.0, 1)}


def _Model_tx_ifcs_extra(self) -> dict:
    F = V + "flight.settings."
    b = lambda p: self.g(p) is True  # noqa: E731
    return {"wind_comp": self.avail_state(F + "ifcs_wind_compensation") is True,
            "prox_assist": self.avail_state(F + "ifcs_proximity_assist_landing") is True,
            "gsafe_boost_off": b(F + "ifcs_g_safe_disabled_by_boost"),
            "spacebrake_boost": b(F + "ifcs_spacebreak_enables_boost"),
            "course_pred": b(F + "course_prediction"),
            "adv_hud_scm": b(F + "advanced_hud_enabled_scm"),
            "adv_hud_nav": b(F + "advanced_hud_enabled_nav"),
            "adv_hud_labels": b(F + "advanced_hud_labels")}


def _Model_telemetry_extras(self) -> dict:
    """All remaining-5.0 extras in one normalized dict (safe defaults when telemetry lacks them)."""
    return {
        "contract": self.tx_contract(),
        "armistice": self.g("actor.state.location.armistice_zone") is True,
        "transformation": self.tx_transformation(),
        "light_amp": self.g(V + "flight.settings.flight_light_amplification") is True
                     or self.g("turret.light_amplification") is True,
        "ffb": self.tx_ffb(),
        "verse_time_ms": self.tx_verse_time(),
        "perf": self.tx_perf(),
        "ifcs_extra": self.tx_ifcs_extra(),
    }


Model.tx_contract = _Model_tx_contract
Model.tx_transformation = _Model_tx_transformation
Model.tx_ffb = _Model_tx_ffb
Model.tx_verse_time = _Model_tx_verse_time
Model.tx_perf = _Model_tx_perf
Model.tx_ifcs_extra = _Model_tx_ifcs_extra
Model.telemetry_extras = _Model_telemetry_extras


def tx_countdown(ends_at_ms, now_ms=None) -> str:
    """Live MM:SS (or H:MM:SS) until ends_at_ms; '' when no timer."""
    import time
    if not ends_at_ms or ends_at_ms <= 0:
        return ""
    now_ms = time.time() * 1000.0 if now_ms is None else now_ms
    sec = max(0, int((ends_at_ms - now_ms) / 1000.0))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return "%d:%02d:%02d" % (h, m, s) if h else "%02d:%02d" % (m, s)


def tx_verse_clock(verse_ms) -> str:
    if not verse_ms or verse_ms <= 0:
        return ""
    import datetime
    try:
        d = datetime.datetime.fromtimestamp(verse_ms / 1000.0, datetime.timezone.utc)
    except (OverflowError, OSError, ValueError):
        return ""
    return "%02d:%02d UTC" % (d.hour, d.minute)


def tx_perf_text(pf: dict) -> str:
    """'CPU 6.1ms · GPU 4.8ms · SRV 28-41ms · in/out kbps' (only the parts that exist)."""
    pf = pf or {}
    bits = []
    if pf.get("main_ms") is not None:
        bits.append("CPU %.1fms" % pf["main_ms"])
    g = pf.get("gpu_ms") if pf.get("gpu_ms") is not None else pf.get("render_ms")
    if g is not None:
        bits.append("GPU %.1fms" % g)
    if pf.get("srv_min_ms") is not None or pf.get("srv_max_ms") is not None:
        a = "-" if pf.get("srv_min_ms") is None else "%.0f" % pf["srv_min_ms"]
        b = "-" if pf.get("srv_max_ms") is None else "%.0f" % pf["srv_max_ms"]
        bits.append("SRV %s-%sms" % (a, b))
    if pf.get("net_in_kbps") is not None or pf.get("net_out_kbps") is not None:
        a = "-" if pf.get("net_in_kbps") is None else "%.0f" % pf["net_in_kbps"]
        b = "-" if pf.get("net_out_kbps") is None else "%.0f" % pf["net_out_kbps"]
        bits.append("NET %s/%s kbps" % (a, b))
    return " · ".join(bits)


TX_IFCS_LABELS = [("wind_comp", "WIND"), ("prox_assist", "PROX"), ("gsafe_boost_off", "G-BST"),
                  ("spacebrake_boost", "SB-BST"), ("course_pred", "PRED"), ("adv_hud_scm", "ADV")]
