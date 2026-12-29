"""UEX Corp v2 live profit scanner for Apex Dash (stdlib only).

Endpoints (public, https://api.uexcorp.space/2.0/): commodities, commodities_prices_all, terminals,
commodities_routes (needs id_commodity). Responses are {status, http_code, data: [...]}.
Routes are ranked locally from commodities_prices_all + terminals, so one cached download covers every
filter. Disk cache: uex_cache.json (gitignored, 15 min TTL). Offline: built-in sample data.
An optional UEX API key is read from tactical_config.json (gitignored) and sent only as a Bearer header;
it is never logged or written to the cache.
"""
from __future__ import annotations

import json
import os
import re
import time
import urllib.parse
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
CACHE_FILE = HERE / "uex_cache.json"
BASE = "https://api.uexcorp.space/2.0/"
TTL_S = 15 * 60
SYSTEMS = ("All", "Stanton", "Pyro", "Nyx")
SCU_PRESETS = (32, 96, 174, 576, 696)
SORTS = (("profit", "TOTAL PROFIT"), ("profit_scu", "PROFIT / SCU"), ("roi", "ROI %"))


def _f(v, default=0.0):
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def parse_v2(payload) -> list:
    """UEX v2 envelope -> list of rows ([] on any error shape)."""
    if isinstance(payload, (str, bytes)):
        try:
            payload = json.loads(payload)
        except Exception:
            return []
    if isinstance(payload, list):
        return [r for r in payload if isinstance(r, dict)]
    if not isinstance(payload, dict):
        return []
    data = payload.get("data")
    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list):
        return []
    return [r for r in data if isinstance(r, dict)]


# --------------------------------------------------------------------------- sample / offline data
SAMPLE = {
    "terminals": [
        {"id": 1, "name": "TDD Area 18", "star_system_name": "Stanton"},
        {"id": 2, "name": "Shubin SMCa-8", "star_system_name": "Stanton"},
        {"id": 3, "name": "TDD New Babbage", "star_system_name": "Stanton"},
        {"id": 4, "name": "Ruin Station", "star_system_name": "Pyro"},
        {"id": 5, "name": "Pyro Gateway", "star_system_name": "Pyro"},
        {"id": 6, "name": "Levski", "star_system_name": "Nyx"},
    ],
    "commodities": [
        {"id": 1, "name": "Agricium", "code": "AGRI"}, {"id": 2, "name": "Laranite", "code": "LARA"},
        {"id": 3, "name": "Titanium", "code": "TITA"}, {"id": 4, "name": "Medical Supplies", "code": "MEDI"},
        {"id": 5, "name": "Gold", "code": "GOLD"}, {"id": 6, "name": "Quantainium", "code": "QUAN"},
        {"id": 7, "name": "Hydrogen Fuel", "code": "HYDR"}, {"id": 8, "name": "Diamond", "code": "DIAM"},
    ],
    "prices": [
        {"id_commodity": 1, "id_terminal": 2, "commodity_name": "Agricium", "terminal_name": "Shubin SMCa-8",
         "price_buy": 8721, "price_sell": 0, "scu_buy": 58, "scu_sell_stock": 0},
        {"id_commodity": 1, "id_terminal": 1, "commodity_name": "Agricium", "terminal_name": "TDD Area 18",
         "price_buy": 0, "price_sell": 10000, "scu_buy": 0, "scu_sell_stock": 85},
        {"id_commodity": 1, "id_terminal": 3, "commodity_name": "Agricium", "terminal_name": "TDD New Babbage",
         "price_buy": 0, "price_sell": 9800, "scu_buy": 0, "scu_sell_stock": 40},
        {"id_commodity": 2, "id_terminal": 2, "commodity_name": "Laranite", "terminal_name": "Shubin SMCa-8",
         "price_buy": 31000, "price_sell": 0, "scu_buy": 120, "scu_sell_stock": 0},
        {"id_commodity": 2, "id_terminal": 6, "commodity_name": "Laranite", "terminal_name": "Levski",
         "price_buy": 0, "price_sell": 34500, "scu_buy": 0, "scu_sell_stock": 200},
        {"id_commodity": 3, "id_terminal": 4, "commodity_name": "Titanium", "terminal_name": "Ruin Station",
         "price_buy": 7600, "price_sell": 0, "scu_buy": 600, "scu_sell_stock": 0},
        {"id_commodity": 3, "id_terminal": 3, "commodity_name": "Titanium", "terminal_name": "TDD New Babbage",
         "price_buy": 0, "price_sell": 8400, "scu_buy": 0, "scu_sell_stock": 700},
        {"id_commodity": 4, "id_terminal": 5, "commodity_name": "Medical Supplies", "terminal_name": "Pyro Gateway",
         "price_buy": 19000, "price_sell": 0, "scu_buy": 90, "scu_sell_stock": 0},
        {"id_commodity": 4, "id_terminal": 1, "commodity_name": "Medical Supplies", "terminal_name": "TDD Area 18",
         "price_buy": 0, "price_sell": 22800, "scu_buy": 0, "scu_sell_stock": 60},
        {"id_commodity": 5, "id_terminal": 6, "commodity_name": "Gold", "terminal_name": "Levski",
         "price_buy": 62000, "price_sell": 0, "scu_buy": 30, "scu_sell_stock": 0},
        {"id_commodity": 5, "id_terminal": 1, "commodity_name": "Gold", "terminal_name": "TDD Area 18",
         "price_buy": 0, "price_sell": 67000, "scu_buy": 0, "scu_sell_stock": 25},
        {"id_commodity": 6, "id_terminal": 2, "commodity_name": "Quantainium", "terminal_name": "Shubin SMCa-8",
         "price_buy": 88000, "price_sell": 0, "scu_buy": 20, "scu_sell_stock": 0},
        {"id_commodity": 6, "id_terminal": 3, "commodity_name": "Quantainium", "terminal_name": "TDD New Babbage",
         "price_buy": 0, "price_sell": 101000, "scu_buy": 0, "scu_sell_stock": 30},
        {"id_commodity": 8, "id_terminal": 4, "commodity_name": "Diamond", "terminal_name": "Ruin Station",
         "price_buy": 6800, "price_sell": 0, "scu_buy": 300, "scu_sell_stock": 0},
        {"id_commodity": 8, "id_terminal": 6, "commodity_name": "Diamond", "terminal_name": "Levski",
         "price_buy": 0, "price_sell": 7500, "scu_buy": 0, "scu_sell_stock": 300},
    ],
}


class UexClient:
    def __init__(self, cache_path: Path | str = CACHE_FILE, ttl_s: float = TTL_S, api_key: str = "",
                 fetch=None, clock=time.time):
        self.cache_path = Path(cache_path)
        self.ttl_s = float(ttl_s)
        self._api_key = str(api_key or "")
        self._fetch = fetch or self._http_get
        self.clock = clock
        self.source = "none"          # live | cache | stale cache | sample
        self.data: dict | None = None

    def _http_get(self, endpoint: str, params: dict | None = None):
        url = BASE + endpoint
        if params:
            url += "?" + urllib.parse.urlencode(params)
        headers = {"User-Agent": "ApexDash/1.0", "Accept": "application/json"}
        if self._api_key:
            headers["Authorization"] = "Bearer " + self._api_key
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.loads(r.read().decode("utf-8"))

    def _read_cache(self):
        try:
            d = json.loads(self.cache_path.read_text(encoding="utf-8"))
            if isinstance(d, dict) and isinstance(d.get("prices"), list):
                return d
        except Exception:
            pass
        return None

    def _write_cache(self, d: dict):
        try:
            safe = {k: d[k] for k in ("fetched_at", "terminals", "commodities", "prices") if k in d}
            tmp = self.cache_path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(safe), encoding="utf-8")
            os.replace(tmp, self.cache_path)
        except Exception:
            pass

    def load(self, force: bool = False, allow_network: bool = True) -> dict:
        cached = self._read_cache()
        now = self.clock()
        if cached and not force and now - _f(cached.get("fetched_at")) < self.ttl_s:
            self.data, self.source = cached, "cache"
            return cached
        if allow_network:
            try:
                prices = parse_v2(self._fetch("commodities_prices_all"))
                terminals = parse_v2(self._fetch("terminals"))
                commodities = parse_v2(self._fetch("commodities"))
                if prices and terminals:
                    d = {"fetched_at": now, "prices": prices, "terminals": terminals, "commodities": commodities}
                    self._write_cache(d)
                    self.data, self.source = d, "live"
                    return d
            except Exception:
                pass
        if cached:
            self.data, self.source = cached, "stale cache"
            return cached
        d = dict(SAMPLE, fetched_at=0)
        self.data, self.source = d, "sample"
        return d


# --------------------------------------------------------------------------- ranking
def _terminal_index(data: dict) -> dict:
    return {t.get("id"): t for t in data.get("terminals") or [] if isinstance(t, dict)}


def _sys_of(term: dict | None) -> str:
    return str((term or {}).get("star_system_name") or "")


def build_routes(data: dict) -> list[dict]:
    """All buy->sell pairs per commodity. price_buy = what you pay at origin; price_sell = what you get at destination."""
    tidx = _terminal_index(data)
    buys: dict = {}
    sells: dict = {}
    for p in data.get("prices") or []:
        cid = p.get("id_commodity")
        if _f(p.get("price_buy")) > 0:
            buys.setdefault(cid, []).append(p)
        if _f(p.get("price_sell")) > 0:
            sells.setdefault(cid, []).append(p)
    routes = []
    for cid, bl in buys.items():
        for b in bl:
            for s in sells.get(cid, []):
                if s.get("id_terminal") == b.get("id_terminal"):
                    continue
                margin = _f(s.get("price_sell")) - _f(b.get("price_buy"))
                if margin <= 0:
                    continue
                bt, st = tidx.get(b.get("id_terminal")), tidx.get(s.get("id_terminal"))
                routes.append({
                    "commodity": b.get("commodity_name") or s.get("commodity_name") or "?",
                    "id_commodity": cid,
                    "from": b.get("terminal_name") or (bt or {}).get("name") or "?",
                    "to": s.get("terminal_name") or (st or {}).get("name") or "?",
                    "from_system": _sys_of(bt), "to_system": _sys_of(st),
                    "buy": _f(b.get("price_buy")), "sell": _f(s.get("price_sell")), "margin": margin,
                    "stock": _f(b.get("scu_buy")), "demand": _f(s.get("scu_sell_stock")),
                })
    return routes


def rank_routes(data: dict, scu: float = 96, budget: float | None = None, system: str = "All",
                origin: str = "", sort: str = "profit", limit: int = 25, routes: list | None = None) -> list[dict]:
    scu = max(1.0, _f(scu, 96))
    budget = _f(budget, 0) if budget not in (None, "") else 0
    sysf = (system or "All").strip().lower()
    org = (origin or "").strip().lower()
    out = []
    for r in (routes if routes is not None else build_routes(data)):
        if sysf not in ("", "all"):
            if sysf not in (r["from_system"].lower(), r["to_system"].lower()):
                continue
        if org and org not in r["from"].lower():
            continue
        qty = scu
        if r["stock"] > 0:
            qty = min(qty, r["stock"])
        if budget > 0:
            qty = min(qty, budget / r["buy"] if r["buy"] > 0 else qty)
        qty = int(qty)
        if qty <= 0:
            continue
        profit = qty * r["margin"]
        invest = qty * r["buy"]
        out.append({**r, "scu": qty, "profit": profit, "investment": invest,
                    "profit_scu": r["margin"], "roi": (profit / invest * 100.0) if invest > 0 else 0.0})
    key = sort if sort in ("profit", "profit_scu", "roi") else "profit"
    out.sort(key=lambda x: (-x[key], -x["profit"]))
    return out[:limit]


def commodity_prices(data: dict, name: str) -> dict:
    """Best buy (cheapest price_buy) and best sell (highest price_sell) for a commodity name."""
    q = (name or "").strip().lower()
    rows = [p for p in data.get("prices") or [] if q and q in str(p.get("commodity_name") or "").lower()]
    buys = [p for p in rows if _f(p.get("price_buy")) > 0]
    sells = [p for p in rows if _f(p.get("price_sell")) > 0]
    bb = min(buys, key=lambda p: _f(p.get("price_buy"))) if buys else None
    bs = max(sells, key=lambda p: _f(p.get("price_sell"))) if sells else None
    cname = (rows[0].get("commodity_name") if rows else name)
    return {"commodity": cname, "found": bool(rows),
            "best_buy": _f(bb.get("price_buy")) if bb else None,
            "best_buy_at": bb.get("terminal_name") if bb else "",
            "best_sell": _f(bs.get("price_sell")) if bs else None,
            "best_sell_at": bs.get("terminal_name") if bs else ""}


# --------------------------------------------------------------------------- terminal / contract text helper
_NUM = r"(\d[\d,. ]*\d|\d)"


def _parse_amount(s: str) -> float | None:
    s = s.strip().replace(" ", "")
    if "," in s and "." in s:
        s = s.replace(",", "")
    elif "," in s:
        parts = s.split(",")
        s = "".join(parts) if all(len(p) == 3 for p in parts[1:]) else s.replace(",", ".")
    try:
        return float(s)
    except ValueError:
        return None


def scan_terminal_text(text: str, commodity_names: list[str] | None = None) -> dict:
    """Find commodity names, SCU amounts and aUEC values in pasted / OCR terminal or contract text."""
    text = str(text or "")
    low = text.lower()
    names = commodity_names or [c["name"] for c in SAMPLE["commodities"]]
    found = []
    for n in sorted(set(names), key=len, reverse=True):
        if n and re.search(r"\b" + re.escape(n.lower()) + r"\b", low):
            if not any(n.lower() in f.lower() for f in found):
                found.append(n)
    scu = []
    for m in re.finditer(_NUM + r"\s*(?:scu|c?scu)\b", low):
        v = _parse_amount(m.group(1))
        if v is not None:
            scu.append(v)
    auec = []
    for m in re.finditer(r"(?:auec|uec|¢)\s*" + _NUM + r"|" + _NUM + r"\s*(?:auec|uec|¢)", low):
        v = _parse_amount(m.group(1) or m.group(2))
        if v is not None:
            auec.append(v)
    if not auec:
        for m in re.finditer(r"(?:reward|payout|pay)\D{0,12}" + _NUM, low):
            v = _parse_amount(m.group(1))
            if v is not None:
                auec.append(v)
    return {"commodities": found, "scu": scu, "auec": auec}


def commodity_names(data: dict) -> list[str]:
    names = [str(c.get("name")) for c in data.get("commodities") or [] if c.get("name")]
    if not names:
        names = sorted({str(p.get("commodity_name")) for p in data.get("prices") or [] if p.get("commodity_name")})
    return names
