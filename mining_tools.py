"""Apex Dash - mining additions (pure logic, no Qt).

  * Rock crack calculator + gadget hint (mass, resistance, ship / laser head preset)
  * Blueprint ore targets (tracked ores + optional SCU goals, match highlighting)
  * Refinery job timer (persisted locally in refinery_jobs.json, git-ignored)

Crack model: the same scminer.rocks "Can I Crack It?" model already used by the Ore Advisor in oreocr.py
(4.10.3):  P_need = 0.36 W/kg x mass;  P_deliv = P_raw x (1 - clamp(res x M, 0, 98)/100).
Laser stats are from the Star Citizen Wiki (starcitizen.tools) item pages, 4.10.3-LIVE.
"""
from __future__ import annotations

import json
import os
import re
import time
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
JOBS_FILE = HERE / "refinery_jobs.json"

W_PER_KG = 0.36
MAX_RES = 98.0

# name: (min_power, max_power, resistance modifier)
HEADS = {
    "Helix I": (780, 3900, -0.30),
    "Hofstede-S1": (130, 2600, -0.30),
    "Klein-S1": (468, 3120, -0.45),
    "Lancet MH1": (624, 3120, 0.0),
    "Arbor MH1": (117, 2340, 0.25),
    "Helix II": (1232.5, 4930, -0.30),
    "Hofstede-S2": (406, 4060, -0.30),
    "Arbor MH2": (145, 2900, 0.25),
    "Pitman": (780, 3900, 0.25),
}
HEAD_CHOICES = ("Helix I", "Hofstede-S1", "Klein-S1", "Lancet MH1", "Arbor MH1")

# ship presets: default head, lasers firing together, heads the ship can fit
SHIPS = {
    "Prospector": {"head": "Helix I", "lasers": 1, "heads": HEAD_CHOICES},
    "MOLE": {"head": "Helix II", "lasers": 1, "heads": ("Helix II", "Hofstede-S2", "Arbor MH2")},
    "Golem": {"head": "Pitman", "lasers": 1, "heads": ("Pitman",)},
    # ROC laser stats are not published on the wiki page; modelled on the small Arbor MH1 (estimate).
    "ROC": {"head": "Arbor MH1", "lasers": 1, "heads": ("Arbor MH1",), "estimate": True},
}
SHIP_CHOICES = ("Prospector", "MOLE", "Golem", "ROC")

# gadget resistance modifiers (mining_gear.json values)
GADGETS = {
    "Sabir": -0.50,
    "OptiMax": -0.25,
    "BoreMax": 0.10,
    "Okuni": 0.0,
    "Stalwart": 0.0,
    "Waveshift": 0.0,
}


def setup_power(ship: str = "Prospector", head: str | None = None, lasers: int | None = None):
    """-> (p_raw W, resistance factor M, min/max ratio, label)."""
    sp = SHIPS.get(ship) or SHIPS["Prospector"]
    h = head if head in sp["heads"] else sp["head"]
    mn, mx, res = HEADS[h]
    n = max(1, int(lasers or sp["lasers"]))
    return mx * n, 1.0 + res, (mn / mx if mx else 0.0), f"{ship} · {h}" + (f" ×{n}" if n > 1 else "")


def _assess(mass, res, p_raw, m, gadget_res=0.0):
    r_eff = max(0.0, min(MAX_RES, res * m * (1.0 + gadget_res)))
    deliv = p_raw * (1.0 - r_eff / 100.0)
    need = W_PER_KG * mass
    return deliv, need, deliv / max(1.0, need), r_eff


def crack_calc(mass, resistance, ship: str = "Prospector", head: str | None = None,
               instability=None, lasers: int | None = None) -> dict:
    """-> {"verdict", "ratio", "optimum_pct", "gadget", "reason", "setup", ...}; verdict "" if inputs missing."""
    try:
        mass = float(mass)
        res = float(resistance)
    except (TypeError, ValueError):
        return {"verdict": "", "reason": "Enter rock mass and resistance", "gadget": None, "optimum_pct": None}
    if mass <= 0:
        return {"verdict": "", "reason": "Enter rock mass and resistance", "gadget": None, "optimum_pct": None}
    res = max(0.0, min(100.0, res))
    p_raw, m, min_frac, label = setup_power(ship, head, lasers)
    deliv, need, ratio, r_eff = _assess(mass, res, p_raw, m)
    opts = []
    for g, gr in GADGETS.items():
        d2, _, r2, _ = _assess(mass, res, p_raw, m, gr)
        opts.append({"gadget": g, "ratio": r2, "cracks": d2 >= need, "res": gr})
    works = [o for o in opts if o["cracks"] and o["res"] < 0]

    gadget, reason = None, ""
    if ratio >= 1.6:
        verdict = "OVERPOWERED"
        reason = "Plenty of power — keep the throttle low and stay in the green zone."
        if instability is not None and _f(instability) is not None and _f(instability) >= 3:
            gadget, reason = "Stalwart", "Unstable rock with power to spare — Stalwart calms the charge."
    elif ratio >= 1.15:
        verdict = "CRACKABLE"
        reason = "Your setup cracks this rock solo."
    elif ratio >= 1.0:
        verdict = "TIGHT"
        pick = min(works, key=lambda o: -o["res"]) if works else None
        gadget = pick["gadget"] if pick else "OptiMax"
        reason = f"Barely enough power — full throttle, or add {gadget} for margin."
    elif ratio >= 0.70 or works:
        verdict = "NEEDS GADGET"
        if works:
            pick = max(works, key=lambda o: o["res"])          # the gentlest gadget that does it
            gadget = pick["gadget"]
            reason = f"{gadget} ({pick['res']:+.0%} resistance) brings it within reach ({pick['ratio']:.0%})."
        else:
            gadget = "Sabir"
            reason = "No gadget alone is enough — Sabir plus a Surge module / second laser."
    else:
        verdict = "NEEDS GADGET"
        gadget = "Sabir"
        best = max(opts, key=lambda o: o["ratio"])
        reason = (f"Power deficit even with {best['gadget']} ({best['ratio']:.0%}) — "
                  "needs a second laser / MOLE crew.")

    # optimum throttle: power level that delivers ~the needed power with a small margin, never below the
    # laser's minimum output.
    if deliv > 0:
        opt = 100.0 * (need * 1.05) / deliv
    else:
        opt = 100.0
    opt = max(min_frac * 100.0, min(100.0, opt))
    if ratio < 1.0:
        opt = 100.0
    return {"verdict": verdict, "ratio": round(ratio, 3), "optimum_pct": int(round(opt)),
            "gadget": gadget, "reason": reason, "setup": label, "r_eff": round(r_eff, 1),
            "deliv_w": round(deliv), "need_w": round(need), "max_mass_kg": round(deliv / W_PER_KG),
            "options": opts}


def _f(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def scan_inputs(ore_payload) -> dict:
    """Pull mass / resistance / instability from the dash ore payload (live scan or held last scan)."""
    o = ore_payload if isinstance(ore_payload, dict) else {}
    if o.get("state") not in ("scan", "held"):
        last = o.get("last")
        o = last if isinstance(last, dict) else {}
    s = o.get("scan") if isinstance(o.get("scan"), dict) else {}
    return {"mass": _f(s.get("mass")), "res": _f(s.get("res")), "inst": _f(s.get("inst")),
            "ores": [x.get("name") for x in (s.get("ores") or []) if isinstance(x, dict)]}


# --------------------------------------------------------------------------- blueprint ore targets
COMMON_ORES = ("Quantanium", "Taranite", "Bexalite", "Gold", "Laranite", "Agricium", "Titanium",
               "Tungsten", "Copper", "Iron", "Borase", "Hephaestanite", "Beryl", "Corundum",
               "Quartz", "Aluminium")
_ORE_ALIASES = {"quantainium": "quantanium", "aluminum": "aluminium"}


def norm_ore(name) -> str:
    s = re.sub(r"\s*\((ore|raw)\)\s*$", "", str(name or "").strip().lower())
    s = re.sub(r"\s+", " ", s)
    return _ORE_ALIASES.get(s, s)


def clean_targets(targets) -> dict:
    """{ore: goal_scu or None}"""
    out = {}
    if isinstance(targets, dict):
        items = targets.items()
    elif isinstance(targets, (list, tuple)):
        items = [(t, None) for t in targets]
    else:
        return out
    for name, goal in items:
        n = str(name or "").strip()
        if n:
            g = _f(goal)
            out[n] = g if g and g > 0 else None
    return out


def toggle_target(targets: dict, ore: str) -> dict:
    t = clean_targets(targets)
    key = next((k for k in t if norm_ore(k) == norm_ore(ore)), None)
    if key is not None:
        del t[key]
    elif ore:
        t[ore] = None
    return t


def set_goal(targets: dict, ore: str, goal) -> dict:
    t = clean_targets(targets)
    key = next((k for k in t if norm_ore(k) == norm_ore(ore)), ore)
    g = _f(goal)
    t[key] = g if g and g > 0 else None
    return t


def is_target(name, targets) -> bool:
    n = norm_ore(name)
    return bool(n) and any(norm_ore(k) == n for k in clean_targets(targets))


def matching_ores(ore_names, targets) -> list:
    return [n for n in (ore_names or []) if is_target(n, targets)]


def highlight_ore_html(html: str, targets) -> str:
    """Mark target ore rows (dashmodel ore card table rows) with a gold star + gold text."""
    t = clean_targets(targets)
    if not html or not t:
        return html
    row = re.compile(r'<tr><td style="color:[^"]*">(.*?)</td>'
                     r'<td align="right" style="[^"]*">(.*?)</td></tr>')

    def rep(mo):
        name = mo.group(1)
        plain = name.replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")
        if is_target(plain, t):
            return (f'<tr><td style="color:#ffd24a;font-weight:900">★ {name}</td>'
                    f'<td align="right" style="color:#ffd24a;font-weight:900">{mo.group(2)}</td></tr>')
        return mo.group(0)

    return row.sub(rep, html)


# --------------------------------------------------------------------------- refinery jobs
def load_jobs(path=None) -> list:
    path = JOBS_FILE if path is None else path
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except Exception:
        return []
    jobs = data.get("jobs") if isinstance(data, dict) else data
    out = []
    for j in jobs or []:
        if isinstance(j, dict) and _f(j.get("ends_at")) is not None:
            out.append(dict(j))
    return out


def save_jobs(jobs: list, path=None) -> bool:
    path = Path(JOBS_FILE if path is None else path)
    tmp = path.with_name(path.name + ".tmp")
    try:
        tmp.write_text(json.dumps({"jobs": list(jobs or [])}, indent=1, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
        return True
    except Exception:
        return False


def add_job(jobs: list, label: str, hours=0, minutes=0, note: str = "", now: float | None = None) -> list:
    now = time.time() if now is None else now
    dur = max(0.0, (_f(hours) or 0) * 3600.0 + (_f(minutes) or 0) * 60.0)
    if dur <= 0:
        return list(jobs or [])
    out = list(jobs or [])
    out.append({"id": uuid.uuid4().hex[:8], "label": (str(label or "").strip() or "Refinery")[:40],
                "note": str(note or "").strip()[:60], "started_at": now, "ends_at": now + dur,
                "duration_s": dur, "alerted": False})
    return out


def remove_job(jobs: list, job_id: str) -> list:
    return [j for j in (jobs or []) if j.get("id") != job_id]


def remaining_s(job: dict, now: float | None = None) -> float:
    now = time.time() if now is None else now
    return float(job.get("ends_at", now)) - now


def fmt_countdown(sec: float) -> str:
    if sec <= 0:
        return "DONE"
    sec = int(sec + 0.999)
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def due_jobs(jobs: list, now: float | None = None) -> list:
    """Jobs that finished and have not alerted yet."""
    now = time.time() if now is None else now
    return [j for j in (jobs or []) if not j.get("alerted") and remaining_s(j, now) <= 0]


def mark_alerted(jobs: list, ids) -> list:
    ids = set(ids or [])
    out = []
    for j in jobs or []:
        j = dict(j)
        if j.get("id") in ids:
            j["alerted"] = True
        out.append(j)
    return out

