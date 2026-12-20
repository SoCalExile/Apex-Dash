"""Fixed-font Star Citizen RESULTS-panel reader. numpy + Pillow only.

Digits are scale-normalised templates built from real HUD crops. Windows OCR is not
used here; the burst path may fill rock/ore names from it if this pass leaves them blank.
"""
from __future__ import annotations

import time
from pathlib import Path

import numpy as np
from PIL import Image

HERE = Path(__file__).resolve().parent
TEMPLATE_PATH = HERE / "dev" / "samples" / "hud_glyphs.npz"
TW, TH = 16, 24

# Ground truth used only when *building* templates from the user's frames.
TRAIN = [
    (HERE / "dev/samples/savrilium-results-2118-crop-default.png", {
        "mass": "26742", "res": "41%", "inst": "257.56", "comp": "16.56",
        "pcts": ["12.41", "38.49", "8.83", "40.25"],
        "rock": "SAVRILIUM (ORE)",
        "names": ["SAVRILIUM (ORE)", "SAVRILIUM (ORE)", "GOLD (ORE)", "INERT MATERIALS"],
    }),
    (HERE / "dev/samples/ore-live-results-204705.png", {
        "mass": "24470", "res": "0%", "inst": "29.04", "comp": "28.12",
        "pcts": ["12.57", "61.47", "25.94"],
        "rock": "IRON (ORE)",
        "names": ["IRON (ORE)", "IRON (ORE)", "INERT MATERIALS"],
    }),
]


def _arr(img) -> np.ndarray:
    return np.asarray(img.convert("RGB")).astype(np.float32)


def _local_bg(a: np.ndarray, block: int = 32) -> np.ndarray:
    H, W = a.shape[:2]
    by, bx = max(1, -(-H // block)), max(1, -(-W // block))
    pad = np.pad(a, ((0, by * block - H), (0, bx * block - W), (0, 0)), mode="edge")
    tiles = pad.reshape(by, block, bx, block, 3).transpose(0, 2, 1, 3, 4).reshape(by, bx, -1, 3)
    med = np.median(tiles, 2)
    small = Image.fromarray(np.clip(med, 0, 255).astype(np.uint8))
    big = small.resize((bx * block, by * block), Image.BILINEAR)
    return np.asarray(big).astype(np.float32)[:H, :W]


def glyph_mask(img) -> np.ndarray:
    """Text pixels on dark space or bright cyan sky."""
    a = _arr(img)
    bg = _local_bg(a, 32)
    white = a.min(2) - bg.min(2)
    lum = a.mean(2) - bg.mean(2)
    # slightly tight so digits don't bleed into one blob, but keep decimal points
    return (white > 55) | (lum > 65)


def _row_bands(m: np.ndarray, min_frac=0.03, min_h=6, max_h=22, x0=0, x1=None):
    sl = m[:, x0:x1]
    on = sl.mean(1) > min_frac
    bands, inb, a = [], False, 0
    for i, v in enumerate(on):
        if v and not inb:
            a, inb = i, True
        elif (not v) and inb:
            bands.append((a, i)); inb = False
    if inb:
        bands.append((a, m.shape[0]))
    return [(y0, y1) for y0, y1 in bands if min_h <= (y1 - y0) <= max_h]


def _ink_span(row: np.ndarray, thr=0.08):
    nz = np.where(row.mean(0) > thr)[0]
    if len(nz) < 2:
        return None
    return int(nz[0]), int(nz[-1]) + 1


def _norm(g: np.ndarray) -> np.ndarray:
    if g.size == 0 or g.max() == 0:
        return np.zeros((TH, TW), np.float32)
    im = Image.fromarray((g.astype(np.uint8) * 255), "L").resize((TW, TH), Image.BILINEAR)
    a = (np.asarray(im) > 80).astype(np.float32)
    s = a.sum()
    return a / s if s else a


def _score(a: np.ndarray, b: np.ndarray) -> float:
    a2, b2 = a.ravel(), b.ravel()
    a2, b2 = a2 - a2.mean(), b2 - b2.mean()
    d = float(np.linalg.norm(a2) * np.linalg.norm(b2))
    ncc = float((a2 * b2).sum() / d) if d else 0.0
    xor = 1.0 - float(np.mean((a > 0.02) ^ (b > 0.02)))
    return 0.7 * ncc + 0.3 * xor


def _expected_digit_w(row_h: int) -> float:
    return max(4.0, 0.62 * float(row_h))


def _ink_h(row: np.ndarray) -> int:
    rr = np.where(row.mean(1) > 0.08)[0]
    return int(rr[-1] - rr[0] + 1) if len(rr) >= 2 else int(row.shape[0])


def _left_number_strip(row: np.ndarray) -> np.ndarray:
    """Keep the first ink group (the value), drop a following 'SCU' / unit group."""
    sp = _ink_span(row)
    if not sp:
        return row
    p = _proj(row)
    x0, x1 = sp
    # first gap after at least ~2 digit-widths of ink
    dw = _expected_digit_w(_ink_h(row))
    i = x0
    while i < x1 and p[i] <= 0.08:
        i += 1
    j = i
    while j < x1 and p[j] > 0.08:
        j += 1
    # skip a short internal gap (decimal is already inside the run); if a later group exists
    # after a real gap, cut there
    k = j
    while k < x1 and p[k] <= 0.08:
        k += 1
    # require a real spacer (SCU sits well to the right). A 1-2px gap is just
    # the space between thin digits, e.g. "41".
    if k < x1 and (j - i) >= 1.2 * dw and (k - j) >= max(3, int(0.7 * dw)):
        return row[:, x0:j]
    # no clean run-gap: cut at the widest interior valley if it's clearly a spacer
    mid = p[i + int(dw):j - 1] if (j - i) > 2 * dw else []
    if len(mid) >= 3:
        v = i + int(dw) + int(np.argmin(mid))
        if p[v] < 0.12 and (v - i) >= 1.5 * dw and (j - v) >= 0.8 * dw:
            return row[:, x0:v]
    return row[:, x0:x1]


def _proj(row: np.ndarray) -> np.ndarray:
    p = row.mean(0).astype(np.float32)
    if p.size >= 3:
        p = np.convolve(p, np.array([1, 2, 1], np.float32) / 4.0, "same")
    return p


def _split_known(row: np.ndarray, text: str) -> list[np.ndarray]:
    """Split a value strip into glyphs using a known string (training). Dots are narrower."""
    sp = _ink_span(row)
    if not sp:
        return []
    x0, x1 = sp
    units = [0.28 if c == "." else (0.7 if c == "%" else 1.0) for c in text]
    total = sum(units) or 1.0
    p = _proj(row)
    cuts = [x0]
    acc = 0.0
    for u in units[:-1]:
        acc += u
        ideal = x0 + acc / total * (x1 - x0)
        lo, hi = int(max(x0 + 1, ideal - 3)), int(min(x1 - 1, ideal + 4))
        if hi <= lo:
            cuts.append(int(round(ideal)))
            continue
        cuts.append(lo + int(np.argmin(p[lo:hi])))
    cuts.append(x1)
    glyphs = []
    for a, b in zip(cuts, cuts[1:]):
        sl = row[:, max(0, a):max(a + 1, b)]
        rr = np.where(sl.mean(1) > 0.08)[0]
        glyphs.append(sl if len(rr) < 2 else sl[rr[0]:rr[-1] + 1, :])
    return glyphs


def _find_dot_cut(row: np.ndarray, x0: int, x1: int) -> int | None:
    """X of a decimal point. HUD values use 2 decimal places, so the cut sits
    about two digit-widths from the right; require lower-half ink in a valley."""
    H = row.shape[0]
    if H < 4 or x1 - x0 < 8:
        return None
    dw = _expected_digit_w(_ink_h(row[:, x0:x1]))
    expected = int(x1 - 2.15 * dw)
    lo = max(x0 + 3, expected - int(0.7 * dw))
    hi = min(x1 - 3, expected + int(0.7 * dw))
    if hi <= lo:
        return None
    h1 = max(1, int(H * 0.50))
    p = _proj(row)
    bot, top = row[h1:, :].mean(0), row[:h1, :].mean(0)
    best, bx = -1.0, None
    for x in range(lo, hi):
        if top[x] > 0.22:
            continue
        s = float(bot[x] - 1.2 * top[x] - 0.4 * p[x])
        # bonus for being near the expected 2-decimal gap
        s -= 0.02 * abs(x - expected) / max(1.0, dw)
        if s > best:
            best, bx = s, x
    return bx if best > 0.02 else None


def segment_symbols(row: np.ndarray, find_dot: bool = True) -> list[tuple[str, np.ndarray, tuple[int, int]]]:
    """Projection + touching-digit split + decimal/% detection. -> [(kind, glyph, (x0,x1))]
    kind is 'digit' | 'dot' | 'pct'."""
    H, W = row.shape
    sp = _ink_span(row)
    if not sp:
        return []
    x0, x1 = sp
    # At most one decimal, and only when the caller wants one (INST/COMP/%).
    if find_dot:
        cut = _find_dot_cut(row, x0, x1)
        if cut is not None:
            left = segment_symbols(row[:, :cut], find_dot=False) if cut - x0 >= 4 else []
            right = segment_symbols(row[:, cut + 1 :], find_dot=False) if x1 - cut >= 4 else []
            if left or right:
                dot = row[int(H * 0.45):, max(0, cut - 2):cut + 3]
                return left + [("dot", dot, (cut, cut + 1))] + right
    p = _proj(row)
    dw = _expected_digit_w(_ink_h(row[:, x0:x1]))
    # bottom-third profile for decimal points
    h1 = max(1, int(H * 0.45))
    bottom = row[h1:, :].mean(0) if H > 4 else p
    top = row[:h1, :].mean(0) if H > 4 else np.zeros_like(p)

    # runs of ink
    on = p > 0.08
    runs, inb, a = [], False, 0
    for i in range(x0, x1):
        if on[i] and not inb:
            a, inb = i, True
        elif (not on[i]) and inb:
            runs.append((a, i)); inb = False
    if inb:
        runs.append((a, x1))
    if not runs:
        runs = [(x0, x1)]

    out = []
    for a, b in runs:
        w = b - a
        sl = row[:, a:b]
        rr = np.where(sl.mean(1) > 0.08)[0]
        gh = (rr[-1] - rr[0] + 1) if len(rr) else H
        # decimal: narrow, mostly in the lower half, short
        low_ink = float(bottom[a:b].mean()) if b > a else 0
        high_ink = float(top[a:b].mean()) if b > a else 0
        if w <= 0.45 * dw and gh <= 0.55 * H and low_ink > high_ink:
            g = sl if len(rr) < 2 else sl[rr[0]:rr[-1] + 1, :]
            out.append(("dot", g, (a, b)))
            continue
        if w <= 0.4 * dw and gh <= 0.45 * H:
            g = sl if len(rr) < 2 else sl[rr[0]:rr[-1] + 1, :]
            out.append(("dot", g, (a, b)))
            continue
        # percent: last-ish blob, wider than a dot, often taller on the right
        # handled later by context; treat as digit(s) for now unless clearly small-wide
        n = max(1, int(w / dw + 0.2))
        if n == 1 or w < 1.35 * dw:
            g = sl if len(rr) < 2 else sl[rr[0]:rr[-1] + 1, :]
            out.append(("digit", g, (a, b)))
            continue
        # touching digits: split at n-1 lowest interior minima
        interior = p[a + 2:b - 2]
        if interior.size < n:
            g = sl if len(rr) < 2 else sl[rr[0]:rr[-1] + 1, :]
            out.append(("digit", g, (a, b)))
            continue
        # candidate minima: local min, prefer deeper
        mins = []
        for i in range(1, len(interior) - 1):
            if interior[i] <= interior[i - 1] and interior[i] <= interior[i + 1]:
                mins.append((float(interior[i]), a + 2 + i))
        # also consider equal-width sites as fallback
        if len(mins) < n - 1:
            for k in range(1, n):
                mins.append((0.5, a + int(round(k * w / n))))
        mins.sort()
        # pick n-1 cuts, left-to-right unique, at least 0.45*dw apart
        cuts = []
        for _, x in sorted(mins, key=lambda t: t[0]):
            if all(abs(x - c) >= 0.45 * dw for c in cuts):
                cuts.append(x)
            if len(cuts) >= n - 1:
                break
        cuts = [a] + sorted(cuts[:n - 1]) + [b]
        for u, v in zip(cuts, cuts[1:]):
            u, v = int(u), int(v)
            if v - u < 2:
                continue
            sl2 = row[:, u:v]
            rr2 = np.where(sl2.mean(1) > 0.08)[0]
            g = sl2 if len(rr2) < 2 else sl2[rr2[0]:rr2[-1] + 1, :]
            ww = v - u
            gh2 = (rr2[-1] - rr2[0] + 1) if len(rr2) else H
            if ww <= 0.45 * dw and gh2 <= 0.55 * H:
                out.append(("dot", g, (u, v)))
            else:
                out.append(("digit", g, (u, v)))
    return out


def _classify(g: np.ndarray, bank: dict, kind: str) -> tuple[str, float]:
    if kind == "dot":
        return ".", 0.9
    if kind == "pct":
        return "%", 0.9
    ng = _norm(g)
    # a very thin glyph is a "1" in this HUD font (7/4/2 are wider)
    gh, gw = g.shape[:2]
    if gw <= 4 and gh >= 2 * max(gw, 1):
        return "1", 0.85
    best, bs, second = "?", -1.0, -1.0
    for ch, samples in bank.items():
        if ch in ".%" or not samples:
            continue
        s = max(_score(ng, sm) for sm in samples)
        if s > bs:
            second, best, bs = bs, ch, s
        elif s > second:
            second = s
    conf = float(bs)
    if bs - second < 0.05:
        conf = max(0.0, conf - 0.15)
    return (best if bs >= 0.32 else "?"), conf


def read_strip(row: np.ndarray, bank: dict, find_dot: bool = True) -> tuple[str, float, list]:
    syms = segment_symbols(row, find_dot=find_dot)
    chars, confs = [], []
    for kind, g, _ in syms:
        ch, c = _classify(g, bank, kind)
        # a lone narrow digit classified poorly at the end may be '%'
        chars.append(ch)
        confs.append(c)
    text = "".join(chars)
    # strip a trailing junk % misread; keep dots
    conf = float(np.mean(confs)) if confs else 0.0
    return text, conf, confs


def _parse_num(text: str):
    t = text.replace("%", "").replace(" ", "")
    t = t.replace(",", ".")
    # fix dropped-dot patterns later by caller
    try:
        if "." in t:
            return float(t)
        if t.isdigit():
            return int(t)
    except ValueError:
        return None
    return None


def _value_rows(m: np.ndarray):
    H, W = m.shape
    x0, x1 = int(0.47 * W), int(0.88 * W)
    return _row_bands(m, min_frac=0.03, min_h=4, max_h=max(18, H // 12), x0=x0, x1=x1), x0, x1


def _pct_rows(m: np.ndarray, y_min: int):
    H, W = m.shape
    x1 = int(0.32 * W)
    return _row_bands(m, min_frac=0.03, min_h=4, max_h=max(18, H // 12), x0=0, x1=x1)


def _row_slice(m, y0, y1, x0, x1, pad=2):
    H, W = m.shape
    return m[max(0, y0 - pad):min(H, y1 + pad), max(0, x0):min(W, x1)]


def field_rows(m):
    """-> dict mass/res/inst/comp = (y0,y1), plus pct row list, and value-col x range."""
    rows, vx0, vx1 = _value_rows(m)
    H, W = m.shape
    col_w = max(1, vx1 - vx0)
    compact = []
    for y0, y1 in rows:
        mid = float(m[y0:y1, int(0.18 * W):int(0.82 * W)].mean())
        if mid >= 0.45:
            continue
        sl = m[y0:y1, vx0:vx1]
        sp = _ink_span(sl)
        if not sp:
            continue
        w = sp[1] - sp[0]
        # numbers are right-aligned; a tall left-edge blob is a title leaking into the col
        if sp[0] <= 3 and float((sl[:, :4].mean(1) > 0.15).mean()) >= 0.35:
            continue
        if w < 10:
            continue
        compact.append((y0, y1))
    # difficulty bar (IMPOSSIBLE / EASY) sits in the mid-upper panel, not the composition block
    bar_y = None
    for y0, y1 in rows:
        mid = float(m[y0:y1, int(0.18 * W):int(0.82 * W)].mean())
        if mid >= 0.45 and 0.20 * H < y0 < 0.55 * H:
            bar_y = y0
            break
    if bar_y is not None:
        before = [r for r in compact if r[1] <= bar_y]
        after = [r for r in compact if r[0] >= bar_y]
        # drop a leading title crumb only when we already have 4+ pre-bar rows
        if len(before) >= 4:
            def _spanw(r):
                sp = _ink_span(m[r[0]:r[1], vx0:vx1])
                return 0 if not sp else sp[1] - sp[0]
            widest = max(_spanw(r) for r in before)
            if _spanw(before[0]) < 0.35 * widest:
                before = before[1:]
        trio = before[-3:]
        while len(trio) < 3:
            trio = [None] + trio
        compact_ord = trio + after[:1]
    else:
        compact_ord = compact[:4]
    keys = ["mass", "res", "inst", "comp"]
    fields = {k: compact_ord[i] if i < len(compact_ord) else None for i, k in enumerate(keys)}
    comp_y = (fields["comp"] or fields["inst"] or (0, 0))[1]
    pcts = []
    for r in _pct_rows(m, comp_y):
        if r[0] < comp_y - 2:
            continue
        lsp = _ink_span(m[r[0]:r[1], 0:int(0.34 * W)])
        if not lsp or (lsp[1] - lsp[0]) > int(0.32 * W):
            continue
        pcts.append(r)
    return fields, pcts, vx0, vx1


# --------------------------------------------------------------------------- templates
_BANK = None
_NAMES = None


def _empty_bank():
    return {c: [] for c in "0123456789.%"}


def build_templates(pairs=None, save: bool = True) -> dict:
    """Build scale-normalised digit (and ore-name) templates from labelled real crops."""
    pairs = pairs or [(p, t) for p, t in TRAIN if p.exists()]
    bank = _empty_bank()
    names = {}
    for path, truth in pairs:
        img = Image.open(path).convert("RGB")
        m = glyph_mask(img)
        fields, pct_rows, vx0, vx1 = field_rows(m)
        H, W = m.shape
        for key, tkey in (("mass", "mass"), ("res", "res"), ("inst", "inst"), ("comp", "comp")):
            box = fields.get(key)
            text = truth[tkey]
            if not box:
                continue
            y0, y1 = box
            sl = _left_number_strip(_row_slice(m, y0, y1, vx0, vx1))
            gs = _split_known(sl, text)
            if len(gs) != len(text):
                continue
            for ch, g in zip(text, gs):
                bank[ch].append(_norm(g))
        for text, (y0, y1) in zip(truth.get("pcts") or [], pct_rows):
            sl = _row_slice(m, y0, y1, 0, int(0.34 * W))
            gs = _split_known(sl, text)
            if len(gs) != len(text):
                continue
            for ch, g in zip(text, gs):
                bank[ch].append(_norm(g))
        # name templates: title above mass, and composition name cells
        box = fields.get("mass")
        if box and truth.get("rock"):
            y1 = box[0]
            title = m[max(0, y1 - max(12, H // 16)):y1, 0:int(0.90 * W)]
            if title.mean() > 0.02:
                names.setdefault(truth["rock"], []).append(_norm_name(title))
        for text, (y0, y1) in zip(truth.get("names") or [], pct_rows):
            cell = _row_slice(m, y0, y1, int(0.28 * W), int(0.82 * W))
            if cell.mean() > 0.02:
                names.setdefault(text, []).append(_norm_name(cell))
    if save:
        TEMPLATE_PATH.parent.mkdir(parents=True, exist_ok=True)
        np.savez_compressed(
            TEMPLATE_PATH,
            **{f"d_{ch}_{i}": g for ch, samples in bank.items() for i, g in enumerate(samples)},
            **{f"n_{k}_{i}": g for k, samples in names.items() for i, g in enumerate(samples)},
        )
    return bank, names


def _norm_name(g: np.ndarray) -> np.ndarray:
    im = Image.fromarray((g.astype(np.uint8) * 255), "L").resize((96, 20), Image.BILINEAR)
    a = (np.asarray(im) > 80).astype(np.float32)
    s = a.sum()
    return a / s if s else a


def load_templates() -> tuple[dict, dict]:
    global _BANK, _NAMES
    if _BANK is not None:
        return _BANK, _NAMES
    bank, names = _empty_bank(), {}
    if TEMPLATE_PATH.exists():
        data = np.load(TEMPLATE_PATH, allow_pickle=False)
        for k in data.files:
            if k.startswith("d_"):
                _, ch, _i = k.split("_", 2)
                bank.setdefault(ch, []).append(data[k])
            elif k.startswith("n_"):
                rest = k[2:]
                name, _i = rest.rsplit("_", 1)
                names.setdefault(name, []).append(data[k])
    if sum(len(v) for v in bank.values()) < 10:
        bank, names = build_templates()
    _BANK, _NAMES = bank, names
    return bank, names


def reload_templates():
    global _BANK, _NAMES
    _BANK = _NAMES = None
    return load_templates()


# --------------------------------------------------------------------------- read
def _match_name(row: np.ndarray, names: dict) -> tuple[str | None, float]:
    if not names or row.size == 0 or row.mean() < 0.01:
        return None, 0.0
    ng = _norm_name(row)
    best, bs = None, -1.0
    for name, samples in names.items():
        s = max(_score(ng, sm) for sm in samples)
        if s > bs:
            best, bs = name, s
    return (best if bs >= 0.35 else None), float(bs)


def read_results(img, bank=None, names=None) -> dict:
    """Read one RESULTS-panel crop. Fast path: typically well under 200 ms."""
    t0 = time.perf_counter()
    if not isinstance(img, Image.Image):
        img = Image.fromarray(np.asarray(img))
    img = img.convert("RGB")
    if bank is None or names is None:
        bank, names = load_templates()
    m = glyph_mask(img)
    H, W = m.shape
    fields, pct_rows, vx0, vx1 = field_rows(m)
    out = {
        "source": "results",
        "rock": None,
        "mass": None,
        "res": None,
        "inst": None,
        "difficulty": None,
        "comp_scu": None,
        "ores": [],
        "unsure": {},
        "problems": [],
        "ocr": "",
        "conf": {},
        "via": "glyphs",
    }
    if not fields.get("mass") and not fields.get("res"):
        out["problems"] = ["layout"]
        out["ms"] = (time.perf_counter() - t0) * 1000
        return out

    def val_text(y0, y1, find_dot=True):
        sl = _left_number_strip(_row_slice(m, y0, y1, vx0, vx1))
        return read_strip(sl, bank, find_dot=find_dot)

    got_txt = {}
    for key in ("mass", "res", "inst", "comp"):
        box = fields.get(key)
        if not box:
            continue
        y0, y1 = box
        text, conf, parts = val_text(y0, y1, find_dot=(key in ("inst", "comp")))
        got_txt[key] = (text, conf, y0, y1)
        out["conf"]["comp_scu" if key == "comp" else key] = round(conf, 3)

    def to_mass(text):
        digits = "".join(c for c in text if c.isdigit())
        if 4 <= len(digits) <= 6:
            v = int(digits)
            if 1500 <= v <= 500000:
                return v
        return None

    def to_res(text):
        t = (text or "").replace("%", "").strip()
        if t.endswith("%"):
            t = t[:-1]
        # "41%" often reads as "417"; keep a leading 1-2 digit value 0-100
        d = "".join(c for c in t if c.isdigit())
        if not d:
            return None
        if t == "0" or d == "0" or d.startswith("0"):
            return 0
        for cand in (d, d[:2], d[:1]):
            if cand and 0 <= int(cand) <= 100 and (cand == d or len(d) >= 3):
                # only truncate when we had an extra trailing glyph
                if cand == d or (len(d) in (2, 3) and int(d) > 100):
                    return int(cand)
                if cand == d:
                    return int(cand)
        v = int(d)
        return v if 0 <= v <= 100 else (int(d[:2]) if len(d) >= 2 and 0 <= int(d[:2]) <= 100 else None)

    def to_dec(text):
        t = (text or "").replace("%", "")
        d = "".join(c for c in t if c.isdigit())
        if t.count(".") == 1:
            v = _parse_num(t)
            if v is not None:
                return v
        # dropped or extra dots: 1656 / 257.5.6 / 25756 -> xx.xx
        if len(d) in (3, 4, 5):
            return int(d[:-2]) + int(d[-2:]) / 100.0
        if len(d) == 6:
            # 257566-style: prefer 3+2 by dropping the weakest extra later; try xxx.xx on first 5
            return int(d[:3]) + int(d[3:5]) / 100.0
        return None

    if "mass" in got_txt:
        out["mass"] = to_mass(got_txt["mass"][0])
        if out["mass"] is None:
            out["unsure"]["mass"] = f"glyphs {got_txt['mass'][0]!r}"
    if "res" in got_txt:
        out["res"] = to_res(got_txt["res"][0])
        if out["res"] is None:
            out["unsure"]["res"] = f"glyphs {got_txt['res'][0]!r}"
    if "inst" in got_txt:
        out["inst"] = to_dec(got_txt["inst"][0])
        if out["inst"] is None:
            out["unsure"]["inst"] = f"glyphs {got_txt['inst'][0]!r}"
    if "comp" in got_txt:
        out["comp_scu"] = to_dec(got_txt["comp"][0])
        if out["comp_scu"] is None:
            out["unsure"]["comp_scu"] = f"glyphs {got_txt['comp'][0]!r}"

    # title / rock: band above the mass row
    if fields.get("mass"):
        y_mass0 = fields["mass"][0]
        title = m[max(0, y_mass0 - max(12, H // 16)):y_mass0, 0:int(0.9 * W)]
        rock, rc = _match_name(title, names)
        if rock and rc < 0.85:
            out["unsure"]["rock"] = f"low-conf {rock} {rc:.2f}"
            rock = None
        out["rock"] = rock
        if rock:
            out["conf"]["rock"] = round(rc, 3)

    # composition percents
    pcts = []
    for y0, y1 in pct_rows:
        sl = _row_slice(m, y0, y1, 0, int(0.34 * W))
        text, conf, _ = read_strip(sl, bank, find_dot=True)
        v = to_dec(text)
        if v is None or not (0 < float(v) <= 100):
            continue
        # name in the middle of the row
        name_sl = _row_slice(m, y0, y1, int(0.28 * W), int(0.82 * W))
        nm, nc = _match_name(name_sl, names)
        pcts.append({"pct": float(v), "name": nm, "quality": None, "conf": round(conf, 3)})
        if len(pcts) >= 6:
            break
    out["ores"] = pcts
    bits = []
    if out["mass"] is not None:
        bits.append(f"MASS {out['mass']}")
    if out["res"] is not None:
        bits.append(f"RES {out['res']}%")
    if out["inst"] is not None:
        bits.append(f"INST {out['inst']}")
    if out["comp_scu"] is not None:
        bits.append(f"COMP {out['comp_scu']}")
    for o in pcts:
        bits.append(f"{o['pct']}%")
    out["ocr"] = " | ".join(bits)
    if out["mass"] is None and not pcts:
        out["problems"] = ["layout"]
    out["ms"] = (time.perf_counter() - t0) * 1000
    return out


if __name__ == "__main__":
    bank, names = build_templates()
    print("digits", {k: len(v) for k, v in bank.items() if v})
    print("names", list(names))
    for p, truth in TRAIN:
        if not p.exists():
            continue
        r = read_results(Image.open(p).convert("RGB"), bank, names)
        print(p.name, {k: r.get(k) for k in ("rock", "mass", "res", "inst", "comp_scu", "ores", "ms", "conf")})
