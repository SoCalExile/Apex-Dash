"""Star Citizen 5.0 mining RESULTS panel reader (numpy + Pillow only).

Colour-agnostic: the text mask is brightness/contrast against the local background,
so Hyun cyan, Mole orange and the green RES value all read the same way.

Numbers are decoded with a format-constrained template alignment (DP over columns):
MASS = 3-6 digits, RES = 1-3 digits + %, INST/COMP = digits . 2 digits, composition
rows = 1-2 digits . 2 digits %. Templates are learned from the user's own frames by
forced alignment with known values (see TRAIN / build()).
The lower-right target INFO panel is never read.
"""
from __future__ import annotations

import time
from pathlib import Path

import numpy as np
from PIL import Image

import hudglyphs as _hg

HERE = Path(__file__).resolve().parent
TEMPLATE_PATH = HERE / "dev" / "samples" / "hud_glyphs.npz"
TW, TH = 12, 20
CHARS = "0123456789.%SCU"
_KEY = {".": "dot", "%": "pct"}
_UNKEY = {v: k for k, v in _KEY.items()}

S = HERE / "dev" / "samples"
TRAIN = [
    # (image, crop box or None=region_for, truth)
    (S / "ore-savrilium-golden.png", None, dict(rock="SAVRILIUM (ORE)", mass="26742", res="41%", inst="257.56",
     comp="16.56", pcts=["12.41%", "38.49%", "8.83%", "40.25%"],
     names=["SAVRILIUM (ORE)", "SAVRILIUM (ORE)", "GOLD (ORE)", "INERT MATERIALS"])),
    (S / "ore-lindinium-2224.png", None, dict(rock="LINDINIUM (ORE)", mass="24533", res="43%", inst="372.59",
     comp="17.46", pcts=["10.21%", "66.29%", "7.72%", "15.77%"],
     names=["LINDINIUM (ORE)", "LINDINIUM (ORE)", "TUNGSTEN (ORE)", "INERT MATERIALS"])),
    (S / "ore-lindinium-2224b.png", None, dict(rock="LINDINIUM (ORE)", mass="28300", res="37%", inst="394.76",
     comp="24.69", pcts=["13.93%", "43.39%", "7.99%", "34.67%"],
     names=["LINDINIUM (ORE)", "LINDINIUM (ORE)", "TUNGSTEN (ORE)", "INERT MATERIALS"])),
    (S / "ore-live-results-204705.png", "full", dict(rock="IRON (ORE)", mass="24470", res="0%", inst="29.04",
     comp="28.12", pcts=["12.57%", "61.47%", "25.94%"],
     names=["IRON (ORE)", "IRON (ORE)", "INERT MATERIALS"])),
    (S / "ore-live-2144-full.png", None, dict(rock="SAVRILIUM (ORE)", mass="26742",
     res="41%", inst="257.56", comp="16.56", pcts=["12.41%", "38.49%", "8.83%", "40.25%"],
     names=["SAVRILIUM (ORE)", "SAVRILIUM (ORE)", "GOLD (ORE)", "INERT MATERIALS"])),
]



# ----------------------------------------------------------------------------- mask
def glyph_mask(img) -> np.ndarray:
    """Bright-on-background text, any hue."""
    a = np.asarray(img.convert("RGB")).astype(np.float32)
    bg = _hg._local_bg(a, 32)
    vmax = a.max(2) - bg.max(2)
    lum = a.mean(2) - bg.mean(2)
    return ((vmax > 60) & (a.max(2) > 130)) | (lum > 60)


def crop_results(img, box=None):
    """RESULTS crop of a full frame (configured region) or the image itself."""
    if box == "full":
        return img
    if box is None and img.size[0] >= 1000:
        try:
            import oreocr
            box = oreocr.region_for(oreocr.DEFAULT_CONFIG, *img.size)
        except Exception:
            box = None
    if box:
        x, y, w, h = box
        return img.crop((x, y, x + w, y + h))
    return img


# ----------------------------------------------------------------------------- features
def ink_map(img) -> np.ndarray:
    """Continuous 0..1 text strength (any hue), for template matching."""
    a = np.asarray(img.convert("RGB")).astype(np.float32)
    bg = _hg._local_bg(a, 32)
    return np.maximum(a.max(2) - bg.max(2), a.mean(2) - bg.mean(2))     # raw contrast; normalised per row


def _strip(m, y0, y1, x0, x1, ink=None):
    H, W = m.shape
    ys, ye, xs, xe = max(0, y0 - 1), min(H, y1 + 1), max(0, x0), min(W, x1)
    con = ink[ys:ye, xs:xe] if ink is not None else m[ys:ye, xs:xe].astype(np.float32) * 100
    p = float(np.percentile(con, 99)) if con.size else 1.0
    p = max(p, 40.0)                                # faint text (green RES on cyan sky) is stretched
    src = np.clip((con - 0.30 * p) / (0.55 * p), 0.0, 1.0).astype(np.float32)
    sl = (src > 0.35).astype(np.float32)
    rows = np.where(sl.mean(1) > 0.04)[0]
    if len(rows) >= 3:
        src = src[rows[0]:rows[-1] + 1]
        sl = sl[rows[0]:rows[-1] + 1]
    return src, sl


def _number_part(src, sl, gap_frac=0.55, min_w=0.0):
    """Split the strip into ink groups at clear gaps; return the first group at least
    min_w*h wide (skips debris / a planet edge on the left; drops a name to the right)."""
    col = sl.mean(0)
    on = col > 0.05
    if on.sum() < 2:
        return src
    h = sl.shape[0]
    gap_need = max(3, int(gap_frac * h))
    groups, start, last, gap = [], None, None, 0
    for x in range(sl.shape[1]):
        if on[x]:
            if start is None:
                start = x
            elif gap >= gap_need:
                groups.append((start, last + 1)); start = x
            last, gap = x, 0
        elif start is not None:
            gap += 1
    if start is not None:
        groups.append((start, last + 1))
    pick = next((g for g in groups if g[1] - g[0] >= min_w * h), groups[0])
    return src[:, max(0, pick[0] - 1):pick[1] + 1]


def _vec(seg):
    """Column segment (full row height) -> zero-mean unit vector."""
    h, w = seg.shape
    if w == 0:
        return np.zeros(TW * TH, np.float32)
    yi = (np.arange(TH) * h / TH).astype(int)
    xi = (np.arange(TW) * w / TW).astype(int)
    v = seg[np.ix_(yi, xi)].ravel().astype(np.float32)
    v = v - v.mean()
    n = float(np.linalg.norm(v))
    return v / n if n > 1e-6 else v


def _vecs(sl, w):
    """All width-w windows of strip sl -> (n_windows, TW*TH) unit vectors."""
    h, W = sl.shape
    n = W - w + 1
    if n <= 0:
        return np.zeros((0, TW * TH), np.float32)
    yi = (np.arange(TH) * h / TH).astype(int)
    xi = (np.arange(TW) * w / TW).astype(int)
    cols = np.arange(n)[:, None] + xi[None, :]
    V = sl[yi][:, cols]                       # (TH, n, TW)
    V = V.transpose(1, 0, 2).reshape(n, -1).astype(np.float32)
    V = V - V.mean(1, keepdims=True)
    nr = np.linalg.norm(V, axis=1, keepdims=True)
    return V / np.maximum(nr, 1e-6)


def _width_range(ch, h):
    if ch == ".":
        return max(1, int(0.08 * h)), max(2, int(round(0.45 * h)))
    if ch == "%":
        return max(4, int(0.55 * h)), max(6, int(round(1.25 * h)))
    if ch in "SCU":
        return max(3, int(0.40 * h)), max(5, int(round(1.0 * h)))
    return max(2, int(0.28 * h)), max(4, int(round(0.95 * h)))


def _ideal_w(c, h):
    return {".": 0.25 * h, "%": 0.9 * h, "1": 0.45 * h}.get(c, 0.65 * h)


class Bank:
    def __init__(self, samples: dict | None = None, names: dict | None = None):
        self.samples = {c: list(v) for c, v in (samples or {}).items() if len(v)}
        self.names = names or {}
        self._T = None

    def matrix(self):
        """(templates x dim) matrix and the char of each row (samples + per-char mean)."""
        if self._T is None:
            rows, labels = [], []
            for c, vs in self.samples.items():
                M = np.stack(vs)
                mean = M.mean(0)
                nm = float(np.linalg.norm(mean))
                for v in vs:
                    rows.append(v); labels.append(c)
                if nm > 1e-6:
                    rows.append(mean / nm); labels.append(c)
            self._T = (np.stack(rows).astype(np.float32), np.array(labels))
        return self._T

    def save(self, path=TEMPLATE_PATH):
        out = {}
        for c, vs in self.samples.items():
            for i, v in enumerate(vs):
                out[f"t_{_KEY.get(c, c)}_{i}"] = np.asarray(v, np.float32)
        for k, vs in self.names.items():
            for i, v in enumerate(vs):
                out[f"n_{k}_{i}"] = v
        path.parent.mkdir(parents=True, exist_ok=True)
        np.savez_compressed(path, **out)

    @classmethod
    def load(cls, path=TEMPLATE_PATH):
        samples, names = {}, {}
        if path.exists():
            d = np.load(path, allow_pickle=False)
            for k in d.files:
                if k.startswith("t_"):
                    _, c, _i = k.split("_", 2)
                    samples.setdefault(_UNKEY.get(c, c), []).append(d[k])
                elif k.startswith("n_"):
                    name, _i = k[2:].rsplit("_", 1)
                    names.setdefault(name, []).append(d[k])
        return cls(samples, names)


# ----------------------------------------------------------------------------- DP decode
# pattern: list of (class, min_repeat, max_repeat); class 'D' = any digit, else a literal char
# 'N' = digit 1-9 (no leading zeros). Each kind may list alternatives.
PATTERNS = {
    "mass": [[("N", 1, 1), ("D", 2, 5)]],
    "res": [[("N", 1, 1), ("D", 0, 2), ("%", 1, 1)], [("0", 1, 1), ("%", 1, 1)]],
    "inst": [[("N", 1, 1), ("D", 0, 3), (".", 1, 1), ("D", 2, 2)], [("0", 1, 1), (".", 1, 1), ("D", 2, 2)]],
    "comp": [[("N", 1, 1), ("D", 0, 3), (".", 1, 1), ("D", 2, 2), ("S", 1, 1), ("C", 1, 1), ("U", 1, 1)],
             [("0", 1, 1), (".", 1, 1), ("D", 2, 2), ("S", 1, 1), ("C", 1, 1), ("U", 1, 1)]],
    "pct": [[("N", 1, 1), ("D", 0, 1), (".", 1, 1), ("D", 2, 2), ("%", 1, 1)],
            [("0", 1, 1), (".", 1, 1), ("D", 2, 2), ("%", 1, 1)]],
}
_CLS = {"D": "0123456789", "N": "123456789"}
BIAS = 0.72          # a token only adds to the path score if it matches better than this


def _slot_scores(sl, bank, chars_needed, prior):
    """score[(w)][a] -> dict char -> cosine, computed in batches per width."""
    h, W = sl.shape
    out = {}
    if prior or bank is None:
        return None
    T, labels = bank.matrix()
    uniq = sorted(set(labels))
    idx = {c: np.where(labels == c)[0] for c in uniq}
    widths = set()
    for c in chars_needed:
        lo, hi = _width_range(c, h)
        widths.update(range(lo, hi + 1))
    for w in sorted(widths):
        V = _vecs(sl, w)
        if not len(V):
            continue
        Sm = V @ T.T
        out[w] = {c: Sm[:, ii].max(1) for c, ii in idx.items()}
    return out


def align(sl, pattern, bank=None, prior=False):
    """Format-constrained segmentation. pattern = list of (cls, min, max) or a literal string.
    Returns (text, conf(mean cosine), segments)."""
    if isinstance(pattern, str):
        pattern = [(c, 1, 1) for c in pattern]
    h, W = sl.shape
    if W < 2 or h < 4:
        return "", -1.0, []
    slots, eps = [], {}
    for cls, mn, mx in pattern:
        b = len(slots)
        slots += [cls] * mx
        for k in range(mn, mx):
            eps.setdefault(b + k, []).append(b + mx)
    n = len(slots)
    needed = set()
    for c in slots:
        needed.update(_CLS.get(c, c))
    S = _slot_scores(sl, bank, needed, prior)
    CB = {}
    if S is not None:
        for w, tw in S.items():
            for cls in set(slots):
                chs = [ch for ch in _CLS.get(cls, cls) if ch in tw]
                if chs:
                    A = np.stack([tw[ch] for ch in chs])
                    CB[(w, cls)] = (A.max(0), chs, A.argmax(0))
    col = sl.mean(0)
    ccum = np.concatenate([[0.0], np.cumsum(col)])
    skip = 1.2 * col + 0.02
    NEG = -1e9
    dp = np.full((n + 1, W + 1), NEG)
    back = {}
    dp[0, 0] = 0.0

    def close(x):
        for s in range(n + 1):
            if dp[s, x] <= NEG / 2:
                continue
            for t in eps.get(s, ()):
                if dp[s, x] > dp[t, x]:
                    dp[t, x] = dp[s, x]
                    back[(t, x)] = ("eps", s)

    close(0)
    for x in range(1, W + 1):
        for s in range(n + 1):                         # gap (skip a column)
            if dp[s, x - 1] > NEG / 2:
                v = dp[s, x - 1] - skip[x - 1]
                if v > dp[s, x]:
                    dp[s, x] = v
                    back[(s, x)] = ("gap",)
        for s in range(n):                             # token slot s -> s+1 ending at x
            cls = slots[s]
            chars = _CLS.get(cls, cls)
            lo, hi = _width_range("0" if cls in _CLS else cls, h)
            for w in range(lo, hi + 1):
                a = x - w
                if a < 0 or dp[s, a] <= NEG / 2:
                    continue
                if S is None:
                    c = chars[0]
                    sc = 0.9 - abs(w - _ideal_w(c, h)) / h
                else:
                    best = CB.get((w, cls))
                    if best is None:
                        continue
                    sc = float(best[0][a])
                    c = best[1][int(best[2][a])]
                if (ccum[x] - ccum[a]) < 0.03 * w:
                    sc -= 1.0
                if c in "023456789" and w < 0.45 * h:
                    sc -= 0.3                      # a digit sliver: likely a split glyph
                elif c == "1" and w > 0.75 * h:
                    sc -= 0.3
                v = dp[s, a] + sc - BIAS
                if v > dp[s + 1, x]:
                    dp[s + 1, x] = v
                    back[(s + 1, x)] = ("tok", a, c, sc)
        close(x)
    if dp[n, W] <= NEG / 2:
        return "", -1.0, []
    total = float(dp[n, W])
    s, x = n, W
    chars, segs, scores = [], [], []
    guard = 0
    while (s, x) != (0, 0) and guard < 10000:
        guard += 1
        b = back.get((s, x))
        if b is None:
            return "", -1.0, []
        if b[0] == "gap":
            x -= 1
        elif b[0] == "eps":
            s = b[1]
        else:
            _, a, c, sc = b
            chars.append(c); segs.append((a, x)); scores.append(sc)
            s, x = s - 1, a
    chars.reverse(); segs.reverse(); scores.reverse()
    align.total = total
    return "".join(chars), float(np.mean(scores)) if scores else -1.0, segs


def decode(sl, kind, bank):
    best, bt = ("", -1.0, []), -1e18
    for pat in PATTERNS[kind]:
        r = align(sl, pat, bank)
        if r[0] and align.total > bt:
            best, bt = r, align.total
    text, conf, segs = best
    if kind == "comp":
        text = text.replace("SCU", "")
    return text, conf, segs


# ----------------------------------------------------------------------------- panel layout
# Reference geometry: Lindinium 22:24 frame, 2560x1440, configured RESULTS box (244x352).
REF_ROWS = {"rock": (73, 85), "mass": (94, 105), "res": (114, 125), "inst": (135, 146), "bar": (154, 167),
            "comp": (190, 202), "dots": (206, 221)}
REF_PCT0, REF_PITCH, REF_ROWH = 231, 16, 11
_REF_PROFILE = None


def _profile(m):
    H, W = m.shape
    return m[:, int(0.04 * W):int(0.90 * W)].mean(1).astype(np.float32)


def _ref_profile():
    global _REF_PROFILE
    if _REF_PROFILE is None:
        p = np.zeros(352, np.float32)
        for k, (a, b) in REF_ROWS.items():
            p[a:b] = 0.7 if k in ("bar", "dots") else 0.3
        for i in range(4):
            a = REF_PCT0 + i * REF_PITCH
            p[a:a + REF_ROWH] = 0.55
        _REF_PROFILE = p
    return _REF_PROFILE


def locate(m):
    """(dy, s): panel row y = dy + s * ref_y, by matching the row-ink profile (robust to debris)."""
    prof = _profile(m)
    H = len(prof)
    ref = _ref_profile()
    best = (-9.0, 0.0, 1.0)
    for s in (0.75, 0.84, 0.92, 1.0, 1.08, 1.17, 1.33, 1.5):
        n = int(352 * s)
        r = np.interp(np.arange(n) / s, np.arange(352), ref).astype(np.float32)
        r = r[int(60 * s):int(300 * s)]          # rock title .. 4th composition row
        off0 = int(60 * s)
        L = len(r)
        rz = (r - r.mean()) / (r.std() + 1e-6)
        for y in range(-off0 - 10, H - off0 - L + 10):
            a, b = y + off0, y + off0 + L
            seg = np.zeros(L, np.float32)
            sa, sb = max(0, a), min(H, b)
            if sb - sa < L * 0.7:
                continue
            seg[sa - a:sb - a] = prof[sa:sb]
            sz = (seg - seg.mean()) / (seg.std() + 1e-6)
            c = float((sz * rz).mean())
            if c > best[0]:
                best = (c, float(y), s)
    return best[1], best[2], best[0]


def _refine(m, y0, y1, x0, x1, pad, largest=False):
    """Snap a predicted row to the ink rows inside it (+-pad)."""
    H = m.shape[0]
    a, b = max(0, int(round(y0 - pad))), min(H, int(round(y1 + pad)))
    if b - a < 3:
        return None
    rows = np.where(m[a:b, x0:x1].mean(1) > 0.03)[0]
    if len(rows) < 3:
        return None
    # largest run of inked rows
    runs, start = [], rows[0]
    for i in range(1, len(rows)):
        if rows[i] != rows[i - 1] + 1:
            runs.append((start, rows[i - 1] + 1)); start = rows[i]
    runs.append((start, rows[-1] + 1))
    if largest:
        ra, rb = max(runs, key=lambda r: r[1] - r[0])
        return a + ra, a + rb
    return a + runs[0][0], a + runs[-1][1]


def _layout(m):
    H, W = m.shape
    dy, s, conf = locate(m)
    vx0, vx1 = int(0.47 * W), int(0.88 * W)
    pad = 2 * s
    fields = {}
    for k in ("mass", "res", "inst", "comp"):
        a, b = REF_ROWS[k]
        fields[k] = _refine(m, dy + s * a, dy + s * b, vx0, vx1, pad)
    pcts = []
    for i in range(6):
        a = REF_PCT0 + i * REF_PITCH
        r = _refine(m, dy + s * a, dy + s * (a + REF_ROWH), 0, int(0.40 * W), pad, largest=True)
        if r is None or r[1] > H - 1:
            break
        pcts.append(r)
    return fields, pcts, vx0, vx1, (dy, s, conf)


def _strips(m, ink):
    H, W = m.shape
    fields, pct_rows, vx0, vx1, geo = _layout(m)
    out = {}
    for k in ("mass", "res", "inst", "comp"):
        if fields.get(k):
            y0, y1 = fields[k]
            src, sl = _strip(m, y0, y1, vx0, vx1, ink)
            out[k] = _number_part(src, sl, gap_frac=9.0 if k == "comp" else 0.55, min_w=0.8)
    pcts = []
    for y0, y1 in pct_rows[:6]:
        src, sl = _strip(m, y0, y1, 0, int(0.40 * W), ink)
        pcts.append(((y0, y1), _number_part(src, sl, min_w=1.8)))
    return fields, out, pcts[:6]


# ----------------------------------------------------------------------------- train
EXTRA_DIR = HERE / "ore_training"


def extra_train():
    """User-added labelled frames: ore_training/<name>.json next to an image (see --add)."""
    import json
    out = []
    for j in sorted(EXTRA_DIR.glob("*.json")) if EXTRA_DIR.exists() else []:
        try:
            d = json.loads(j.read_text(encoding="utf-8"))
            out.append((EXTRA_DIR / d.pop("image"), d.pop("box", None), d))
        except Exception:
            continue
    return out


def build(train=None, save=True, iters=3) -> Bank:
    train = train if train is not None else TRAIN + extra_train()
    items = []   # (strip, truth_text)
    name_items = []
    for path, box, truth in train:
        if not Path(path).exists():
            continue
        img = crop_results(Image.open(path).convert("RGB"), box)
        m = glyph_mask(img)
        fields, strips, pcts = _strips(m, ink_map(img))
        for k in ("mass", "res", "inst", "comp"):
            if k in strips:
                items.append((strips[k], truth[k] + ("SCU" if k == "comp" else "")))
        for ((y0, y1), sl), t in zip(pcts, truth.get("pcts") or []):
            items.append((sl, t))
        H, W = m.shape
        if fields.get("mass") and truth.get("rock"):
            y = fields["mass"][0]
            title = m[max(0, y - max(12, H // 16)):y, 0:int(0.9 * W)]
            if title.mean() > 0.02:
                name_items.append((truth["rock"], _hg._norm_name(title)))
        for ((y0, y1), _), t in zip(pcts, truth.get("names") or []):
            cell = _hg._row_slice(m, y0, y1, int(0.28 * W), int(0.82 * W))
            if cell.mean() > 0.02:
                name_items.append((t, _hg._norm_name(cell)))
    bank = None
    for it in range(iters):
        samples = {c: [] for c in CHARS}
        for sl, text in items:
            _, sc, segs = align(sl, text, bank, prior=(bank is None))
            if len(segs) != len(text):
                continue
            for c, (a, b) in zip(text, segs):
                samples[c].append(_vec(sl[:, a:b]))
        bank = Bank(samples)
    names = {}
    for k, v in name_items:
        names.setdefault(k, []).append(v)
    bank.names = names
    if save:
        bank.save()
    return bank


_BANK = None


def get_bank() -> Bank:
    global _BANK
    if _BANK is None:
        b = Bank.load()
        if sum(len(v) for v in b.samples.values()) < 20 or "S" not in b.samples:
            b = build()
        _BANK = b
    return _BANK


# ----------------------------------------------------------------------------- read
def _num(text):
    t = text.replace("%", "")
    try:
        return float(t) if "." in t else int(t)
    except ValueError:
        return None


def plausibility(scan) -> list[str]:
    """Problems with a parse; empty list = plausible."""
    bad = []
    res = scan.get("res")
    if res is not None and not (0 <= res <= 100):
        bad.append("res out of 0-100")
    mass, comp = scan.get("mass"), scan.get("comp_scu")
    if mass is not None and not (500 <= mass <= 2_000_000):
        bad.append("mass implausible")
    if mass and comp:
        ratio = mass / max(comp, 1e-6)
        if not (300 <= ratio <= 4000):        # kg per SCU across ores/inert seen in real frames: ~850-1650
            bad.append(f"comp {comp} inconsistent with mass {mass}")
    ores = scan.get("ores") or []
    if len(ores) >= 2:
        tot = sum(o["pct"] for o in ores)
        if not (97.0 <= tot <= 103.0):
            bad.append(f"composition sums to {tot:.2f}%")
    return bad


def read_results(img, bank: Bank | None = None, min_conf: float = 0.45) -> dict:
    t0 = time.perf_counter()
    if not isinstance(img, Image.Image):
        img = Image.fromarray(np.asarray(img))
    img = img.convert("RGB")
    bank = bank or get_bank()
    m = glyph_mask(img)
    H, W = m.shape
    fields, strips, pcts = _strips(m, ink_map(img))
    out = {"source": "results", "via": "glyphs", "rock": None, "mass": None, "res": None, "inst": None,
           "difficulty": None, "comp_scu": None, "ores": [], "unsure": {}, "problems": [], "conf": {}, "ocr": ""}
    raw = {}
    for k, sl in strips.items():
        text, sc, _ = decode(sl, k, bank)
        raw[k] = text
        key = "comp_scu" if k == "comp" else k
        out["conf"][key] = round(sc, 3)
        v = _num(text)
        if v is None or sc < min_conf:
            out["unsure"][key] = f"glyphs {text!r} conf {sc:.2f}"
            continue
        out[key] = v
    for (y0, y1), sl in pcts:
        text, sc, _ = decode(sl, "pct", bank)
        v = _num(text)
        if v is None or sc < min_conf or not (0 < v <= 100):
            continue
        cell = _hg._row_slice(m, y0, y1, int(0.28 * W), int(0.82 * W))
        nm, nc = _hg._match_name(cell, bank.names)
        out["ores"].append({"pct": float(v), "name": nm, "quality": None, "conf": round(sc, 3)})
        if 99.0 <= sum(o["pct"] for o in out["ores"]) <= 101.0:
            break
    if fields.get("mass") and bank.names:
        y = fields["mass"][0]
        title = m[max(0, y - max(12, H // 16)):y, 0:int(0.9 * W)]
        rock, rc = _hg._match_name(title, bank.names)
        if rock and rc >= 0.80:
            out["rock"] = rock
            out["conf"]["rock"] = round(rc, 3)
    # COMP inconsistent with MASS: usually one duplicated leading digit (17.46 -> 117.46); retry shorter
    if out["mass"] and out["comp_scu"] and "comp" in strips and any("inconsistent" in p for p in plausibility(out)):
        lead = len(str(int(out["comp_scu"])))
        for n in range(lead - 1, 0, -1):
            pat = [("N", 1, 1), ("D", n - 1, n - 1), (".", 1, 1), ("D", 2, 2), ("S", 1, 1), ("C", 1, 1), ("U", 1, 1)]
            pat = [x for x in pat if x[2] > 0]
            text, sc, _ = align(strips["comp"], pat, bank)
            v = _num(text.replace("SCU", ""))
            if v and 300 <= out["mass"] / v <= 4000:
                out["comp_scu"], out["conf"]["comp_scu"] = v, round(sc, 3)
                out["unsure"]["comp_scu"] = "re-read with fewer digits (mass consistency)"
                break
    # plausibility gates: drop the offending values rather than show nonsense
    probs = plausibility(out)
    for p in probs:
        if p.startswith("res"):
            out["res"] = None
        elif p.startswith("mass"):
            out["mass"] = None
        elif p.startswith("comp "):
            # trust the more confident of mass / comp
            if out["conf"].get("comp_scu", 0) < out["conf"].get("mass", 0):
                out["comp_scu"] = None
            else:
                out["mass"] = None
        elif p.startswith("composition"):
            out["unsure"]["ores"] = p
    out["problems"] = probs
    out["raw"] = raw
    bits = [f"MASS {out['mass']}" if out["mass"] is not None else None,
            f"RES {out['res']}%" if out["res"] is not None else None,
            f"INST {out['inst']}" if out["inst"] is not None else None,
            f"COMP {out['comp_scu']}" if out["comp_scu"] is not None else None]
    bits += [f"{o['pct']}%" for o in out["ores"]]
    out["ocr"] = " | ".join(b for b in bits if b)
    if out["mass"] is None and not out["ores"]:
        out["problems"] = out["problems"] + ["layout"]
    out["ms"] = round((time.perf_counter() - t0) * 1000, 1)
    return out


def _cli(argv):
    """python hudocr5.py --read shot.png
       python hudocr5.py --add shot.png "LINDINIUM (ORE)" 24533 43 372.59 17.46 10.21 66.29 7.72 15.77
       (rock, mass, res, inst, comp, composition %s top to bottom) then rebuilds the templates."""
    import json
    import shutil
    if len(argv) >= 2 and argv[0] == "--read":
        r = read_results(crop_results(Image.open(argv[1]).convert("RGB")))
        print(json.dumps({k: r[k] for k in ("rock", "mass", "res", "inst", "comp_scu", "ores", "problems", "ms")}, indent=1))
        return 0
    if len(argv) >= 7 and argv[0] == "--add":
        src = Path(argv[1])
        EXTRA_DIR.mkdir(exist_ok=True)
        dst = EXTRA_DIR / src.name
        if src.resolve() != dst.resolve():
            shutil.copy2(src, dst)
        rock, mass, res, inst, comp, *pcts = argv[2:]
        d = {"image": dst.name, "box": None, "rock": rock, "mass": mass, "res": res.rstrip("%") + "%",
             "inst": inst, "comp": comp, "pcts": [p.rstrip("%") + "%" for p in pcts], "names": []}
        (EXTRA_DIR / (src.stem + ".json")).write_text(json.dumps(d, indent=1), encoding="utf-8")
        b = build()
        print("templates rebuilt:", {c: len(v) for c, v in b.samples.items()})
        return 0
    b = build()
    print({c: len(v) for c, v in b.samples.items()}, list(b.names))
    return 0


if __name__ == "__main__":
    import sys
    sys.exit(_cli(sys.argv[1:]))
