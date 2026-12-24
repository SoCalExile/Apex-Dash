"""Apex Dash UI language packs (i18n). Zero external dependencies.

Packs live in ``locales/<code>.json`` next to this file. Any community-added
``<code>.json`` is discovered automatically. Missing keys fall back to
``en.json`` and then to the caller's default.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
LOCALES_DIR = HERE / "locales"
FALLBACK = "en"

_packs: dict | None = None
_current_pref = "auto"
_current_lang = FALLBACK


def _read(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def load_all(force: bool = False) -> dict:
    """{code: pack} for every readable locales/*.json (cached)."""
    global _packs
    if _packs is not None and not force:
        return _packs
    packs = {}
    try:
        files = sorted(LOCALES_DIR.glob("*.json"))
    except Exception:
        files = []
    for f in files:
        code = f.stem.lower()
        if not code or code.startswith("_"):
            continue
        data = _read(f)
        if data:
            packs[code] = data
    _packs = packs
    return packs


def available_locales() -> list:
    """[{"code", "name", "native"}], English first, then alphabetical."""
    out = []
    for code, pack in load_all().items():
        meta = pack.get("_meta") if isinstance(pack.get("_meta"), dict) else {}
        out.append({"code": code, "name": str(meta.get("name") or code), "native": str(meta.get("native") or code)})
    out.sort(key=lambda m: (m["code"] != FALLBACK, m["code"]))
    return out


def _norm(code) -> str:
    return str(code or "").strip().replace("_", "-").split(".")[0].split("-")[0].lower()


def detect_os_lang() -> str:
    """Best-effort OS UI language code (e.g. 'de'), '' if unknown."""
    cands = []
    if sys.platform.startswith("win"):
        try:
            import ctypes
            lid = ctypes.windll.kernel32.GetUserDefaultUILanguage()
            import locale as _loc
            name = _loc.windows_locale.get(lid)
            if name:
                cands.append(name)
        except Exception:
            pass
    for env in ("LC_ALL", "LC_MESSAGES", "LANG", "LANGUAGE"):
        v = os.environ.get(env)
        if v:
            cands.append(v.split(":")[0])
    try:
        import locale as _loc
        v = _loc.getlocale()[0]
        if v:
            cands.append(v)
    except Exception:
        pass
    for c in cands:
        n = _norm(c)
        if n and n not in ("c", "posix"):
            return n
    return ""


def resolve_lang(pref) -> str:
    """Turn a preference ('auto', 'de', 'de-DE', ...) into an available pack code."""
    packs = load_all()
    p = str(pref or "auto").strip().lower()
    if p in ("", "auto", "system", "default"):
        n = detect_os_lang()
    else:
        n = _norm(p)
    if n in packs:
        return n
    return FALLBACK


def load_pack(lang) -> dict:
    """Pack for lang (resolved), merged over English so every key exists."""
    packs = load_all()
    code = resolve_lang(lang)
    base = {k: v for k, v in (packs.get(FALLBACK) or {}).items()}
    if code != FALLBACK:
        base.update({k: v for k, v in (packs.get(code) or {}).items() if isinstance(v, str) and v})
    return base


def set_language(pref) -> str:
    """Set the process-wide preference; returns the resolved code."""
    global _current_pref, _current_lang
    _current_pref = str(pref or "auto").strip().lower() or "auto"
    _current_lang = resolve_lang(_current_pref)
    return _current_lang


def current_pref() -> str:
    return _current_pref


def current_lang() -> str:
    return _current_lang


def tr(key: str, default=None, lang=None) -> str:
    packs = load_all()
    code = resolve_lang(lang) if lang is not None else _current_lang
    for c in (code, FALLBACK):
        v = (packs.get(c) or {}).get(key)
        if isinstance(v, str) and v:
            return v
    return default if default is not None else key


def en_index() -> dict:
    """{english text: key} built from en.json (for re-labelling existing widgets)."""
    en = load_all().get(FALLBACK) or {}
    idx = {}
    for k, v in en.items():
        if k != "_meta" and isinstance(v, str) and v and v not in idx:
            idx[v] = k
    return idx


def api_payload(pref=None) -> dict:
    """Payload for GET /api/locales."""
    p = str(pref if pref is not None else _current_pref or "auto")
    packs = load_all()
    return {"language": p, "resolved": resolve_lang(p), "available": available_locales(),
            "packs": {c: packs[c] for c in packs}}
