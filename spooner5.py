import math, logging
log = logging.getLogger("spooner5")
import numpy as _numpy
def _np():
    return _numpy
import re, difflib
def _spooner_title(t: str) -> bool:
    """'RESULTS' as OCR reads it, incl. the Golem's letter-spaced title ('RESU}', 'RES**S')."""
    w = re.sub(r"[^A-Z]", "", str(t).upper())
    if len(w) < 4 or w.startswith("RESI"):
        return False
    if w.startswith("RESU") or w.startswith("SCANRES"):
        return True
    return bool(difflib.get_close_matches(w, ["RESULTS", "SCANRESULTS"], n=1, cutoff=0.75))



# ---------------------------------------------------------------------------
# Spooner Systems' 5.0 SCAN RESULTS reader (RockReader.Read5 / Numbers5 / Comp5), ported from
# SpoonerSystems.cs. Windows' OCR finds the title and the MASS / RESISTANCE / INSTABILITY labels; the
# numbers themselves are matched digit by digit against the game's own 5.0 digit shapes, because on
# Drake ships they are drawn over the ends of their labels and plain OCR misreads them.
# ---------------------------------------------------------------------------
_SP_GLYPHS = {
"4x": [
    "0AQEIFyg0PD46LRwPCAQCAgspU3qWo6WhjGY4FAYFCSxmn8be5uXj1bKBRBQEHmWu2+fp5+jq69/EhzYIPJrS6OXRws7h6eTesmEaTbfk6NKfibDW5OPnzYg0UsDp47dsYqrc5OTq2p9CUsXs365qccDn6OXn2qdGUcbr3LKDltTt6ePk2ahGU8Xs4MGpvd/p493g16dDU8Ts5c/F1uLc0NXg16hCUcLp5t3c5uLDr8nj3a9HT8Pm4uLl6tWZgbrl5LNITsXo4+Tm4bluY7Xn4rJJTMXs5ePk1JdPXbrr369JRLjo6OLhy5FkgMnt3qQ9Mpra7Ojl2Lakut3rzoUnHGy65erq5dra5OjdrloQCDh+udbg39vd3NCubygCAhQ5aJKnq6uro41jKgcAAAQQIjxMU1VSSDUaBAAA",
    "1AQABDCItMDExKxwIAwMCAQAGMnKXoqCdj2QnCQQDAQAQVLfe5ODf1Z1ACwMCAAAQXMPm6Ofq57dRDgMDAQEKOoWkutjo579VDwMDAQICES5Hdr3h5cBZEgQEAQAAAgsSRKjf5L9YEQYGAAABAQEFN6Pj6cFXDwUFAAAAAQIENaLi6cRaEQQHAQAAAQEDMqLh6MVcEgUFAgEAAAACM6Li6cVcEgUDAQEBAQADMqHh6cZcEQQEAQAAAQECL57h6MdbEQQDAQAAAQECLpzg6MVbEgQDAAABAgMELZvf6cZdEQMDAQABAgUFLZrg6shdDwICAAAAAgUGKpjg6sdbDwICAQAAAQQFKJTg68RbEQMDAgAAAAEDIn7M3rFQDwICAgAAAAAAEk2NoHUtBgABAQAAAAAABRkyOigNAQAC",
    "2AgECCxwqMDMwKBgJAwIDAgIVQnGUpKaikGs3EwUDAhVUmcba4uHf17yGQhIECD6c2Ojn4d7g4uDHiDQIFWG/5OPOsKayyuLfuWQVEkyXtqZ2TUNbldTiz4MfBx8/VEghCgkjdMnj1Y0lBAgNEg8IBxE4jNPl04slBQQFBQcSKlSRx+HhyXYbBAYIFCxViLbY5efWpksNBQgcT4q71d/m5NSnXRsHBRlbpdTm5t3Rt4hOGggGDUaj2eXh1LiJUygMAwQGHnLL5ODFlVwtEAcEBQYHKYnY59WYUCMRDQsLCgkIK47b6dOXW0VCQ0M+MRwMLJDb6d/ErKSnq6ujh0kUKIzY6Ofh3dze4+Tdw3IZH3rJ3t/d3dvc3t7YwnQYEUqFnJ+fnp2eoJ+XgEYNBhYrNzk6OTc4Ojo0JQ8D",
    "3BggLFiUuMjMvJxkKBAEBBhAoU3+bpKSbiGQ1EQUDDzNxqczf4+Hd07iHRREEI2q64enl39zg5d/FhjIJOpPV6NzBqae40+Lbs1oWLXSnsJRmR0hqqtriyXUiDidBSzgaCxA1jNPj0YIoAwgQFRUTEx5ElNXk04EnAwQHDCNKZnWOudzjy3AbBAQJFUiaztjc4uPgu1gQBAUJGFaz5Ofm6efgsksMAwUHEkKTwcnP3ubhuVgSBAQGCx5IaXuQu9ziyXQhBggLDg8XHydCiczg0YUuECM6Py8ZEBMtecji14wzI12WqIlWOThRk9Lm2YkwMYTI4NW7pqOwyuPny3AfJXK/5+7q4+Ll6ejXokcPCzKBwtrf3Nrc3NCpYh0DBA0wYYOTmZqZkHlQIQcBAwQIFCQxOT06MiEQBAEB",
    "4CQcIBwUCBBElMTAiDAIBCgcHBwUGFUF0i4RhMAwCCAgGBggSPYnF2s+iVhQDBgkHBg4udMPq7+bAbRsDCQkJCSBdrt/t7uTEcxsECwoHE0GR1Obp6ePGdBsECQoKKXbG6ejk5uLFdR4FCQkaVKvi6trS4OHEdB8FCBI8itDm3LWz3ePGdB8FCiZrwOXhvoGV3+fLeB8GGEuk5ujUmFaH4OfNfSMGNoTO7uPDglOQ3+PPizUNXbnn7OHAmYy34+HUrGkvcszq6ufa09bh6OTi2K9bds3m5+Tf4OPm5eHh4MJqYa7M0MrIztXe5OHg16xVLFdwdG9qb4Oy3+TWrGYlChMbHBkWGS1/1uTLgS0HBgUHBwYHCRdsz+PCbx0BAwMHCQcGBQ1AiqaEQhACAwIFBwQFBgkZLjUpEwQB",
    "5AAsfLTU1NDMzNDAjDgQBCz12lJ6hn56fn5JxOg0BHnXB3uPp6Obn6N67axoBJYzR4uPg19jZ2dW7ZRkDKZLW5t/IpqChoJuAPQsCLZTY5MuIRDM0My8iCwMDK5XY4cZ5MhwaFQ0GAwQDKZHU4NOgaVdQQioTBQYFKI/U5ODPs6umnIdVHAYGJYXR5uXj2tzf3c+fVRgGH3DD3d/d2Nnh5OPRlToJEDh3io2SiYykyeLlu1wRBAgWHB8fGyJJmdflyHAaAwQDAgQEAgMYeNPm0n4fBhs1PSoQBAgggNXm1H0iF0yOooZXPjpXpNrjynAdKHPG4tfAsqq32Ofjvl4UG12y3urs6ubn6uXTlTkIBCVtrtDa2tvZ1MKeUBEDAwgfS3mRnqGajXFCEgIDBAIDCxkpMzUwJRYGAAEC",
    "6BAcJEiQzOTg0KBMIBQYDBwooXo+nsrCpmGwzDAUDCyZysdXi5+bj2b6EPxIGF2K33eXi3tzh5eDHizAFNpvZ7OHBop2y0OTZslASTb/m7s2EVExkjrSvjD8SVcnk5bhiMys7VW1dPRkHV8zk5siSe32DhXVGHAkGVczl59vOzM7R0LuGPw4GU8zl6OTi4eDj5+HHkj8RUsvl6ubYycLI2OfhyHIiUcrk6dqqf2t3qODm3JEyT8nk5sRsMBsoctLl46I7Tsnl5bhNEQULWsvk56xCS8no6LpQEQgQYM/l6K9FQLvk5sqCTjxOj9rk5KhCL5va597ApZyoxOPk2pEyGF+04erj29rh5ebctVsZCSdxtdrg4uHk4taxcCYJBQosYI+krauro49hLgsCAwQIFzFBSEZFPS4ZCAIB",
    "7DSAsLS4wMjI0NTg4MBwHMXihpKWmp6alpaeklGIhTrfn6erp5ufl5eXj1Zc8Urvr7Onm4uPm6eru5KNBLXSZnZ6enqO61+Pq3I8yEi0+REZITFmPzuXlxmwdDA4QDQ0OEzKI2fDcnz8OCwsKCQgGC0ep4/DIcSAJDAsKCQgIHXbN5+ShQQwIDg0LCgYJPqnl6ctzHwUGDw4NCgQXbc3s4qdJDwQDDw4ODAg6oOPp0HojBwYGDw8PChpyzevisU4PBQcIDw4LDD6k4OnThysIBQcIDgsKG3DN5+W1VBIEBAUGDAkNOaTj59iMKgUCAwQHCQcXZcft5LdbEgICAgMGCggujdvy2IsyBgEDAwUGDQw8ntrltFcTAAACAwMECgonbJqebCUDAAABAgEBBwYLHzM0IAgCAQECAQIB",
    "8AQQJHDE+R0hEPSsQBAIBBA80aZissrGvp4lVIwcCDS13tt3o5+Xm5M+gXxsFG2a24e7q4dzh5+bRn0MNLpXS5+fFpZ2rxN7gxW0hPrLd5NKFTENVitLk1YszR7/f4L9WDwUbYsrj2pk8QrXb4clyLiM4e9Lm2pU4N6DW5dyrgXiKtOHn0oApJIHN7O/h1NTb4+rlw2IZHnbK7O7n4eLm6efhv1oXJ4XO6ejYyMXM2eTjx2seN6PW596uf25/qdjk1oovQrPd5st1MR40dcjg2pw8QrPe5clqIA4ka8fg3KFAOaHX5tqZXkxgl9Xk3Jk4K4HI5+jNsaqyy+ThyHonFVKp3+zo4eDg5OfVqFIWByRrsdrj39ve39SubiMFBQ4rWYaZoKKhnIZbKQwBAwMJFSk2PT88NSUQBAAB",
    "9AQUOHjdJTklORi4XBwECAwo2X4aeq6uplnRJJQoAEzKBttDX29zY0cedYBwELW2y3evs6OHk6OLPljoVP5jM7PDKsKq3zOTftmcoTLfb7ttsMDRLhtvmyYw5U7/a6c5CAAcaaOHz1pY5U7vW6dE/AAISY9/w1p07U7jX69RHChAnctnw26E6RZ7M5taEW2d+reTx2aA6M3i+4+XXzcrT4Ozt1qA+HFCv4uzs5tzi6fDx26M+DCxomL3IycXG0OPs2aE9CBgvUn+JjYuIntHm2aI9BSVUdH9TODM5b87n16A7FEeTt6d1UUNTjtrs05I6JFeq1NLLu6q60+juynUpF0Ch2OXp4t7n6+notkkRBiZtqNDe39nk5NazdCgFAhAmTH+bpqOnnoldMA0CAwcIFS47QkI7LyMaDQQG",
    "%Oj0zHwoDAwIAAAcQFhMHs7afeD0VCAcEDj5uel4p7OjgxY09DwcPPJHMyZpI4dTd3rpoHggpeMrp1pc6qI203Ml9LhBMq+PivGwXaUaO1tOIOyt40OjTkzYDVS+A0tmSTlqs4+O3XBIBdFOU19qdbYjP6dKOLAUCs6LG49mrkrLg4bNfGQ0O5N/l48uvstDf1p5aUF9i3trSwqupx93YzKiWtMnMi4yBdYKs3OXWwLbP4unqHSIkNnrC5ePNrrnk49LHBAcVRKLa38ymjbPizI9vBQglb8vq2KRvbrPguF4yBw9JpOPmw3E9XLLiuGA2Cip70OrWmTYeVLDlx4tvFlWt5uu+ZhIOQ6Lj3sa+HWu839KPNgcDJ3rC3eTiFEmCl4JHEQMBCTVtmLO3BRgrMCILAgIBAQYcNEpO",
],
"5": [
    "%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",
],
}
_SP_HW, _SP_GW, _SP_GH = 260, 15, 21
_SP_SURE = 0.02
_SP_PITCH = 15.2


def _sp_load(gs):
    import base64
    np = _np()
    return [(g[0], np.frombuffer(base64.b64decode(g[1:]), dtype=np.uint8).astype(np.float32)) for g in gs]


_SP_CACHE: dict = {}


def _sp_glyphs():
    if "g" not in _SP_CACHE:
        g4 = _sp_load(_SP_GLYPHS["4x"])
        g5 = _sp_load(_SP_GLYPHS["5"])
        have = {k for k, _ in g5}
        _SP_CACHE["g"] = g4
        _SP_CACHE["g5"] = g5 + [(k, v) for k, v in g4 if k not in have]      # Both(): 4.x's 9 stands in
        _SP_CACHE["soft"] = {}
    return _SP_CACHE


def _sp_soften(width: int, v5: bool = True):
    """Glyphs as a screen this size shows them (Soften)."""
    np = _np()
    c = _sp_glyphs()
    key = (min(_SP_HW, width) // 8, v5)
    if key in c["soft"]:
        return c["soft"][key]
    k = _SP_HW / float(min(_SP_HW, max(60, width)))
    out = []
    for ch, gv in (c["g5"] if v5 else c["g"]):
        g = gv.reshape(_SP_GH, _SP_GW)
        sg = max(0.01, (k - 1.0) * 0.42)
        n = int(math.ceil(sg * 2.5))
        f = np.zeros_like(g)
        for y in range(_SP_GH):
            for x in range(_SP_GW):
                s = q = 0.0
                for j in range(-n, n + 1):
                    for i in range(-n, n + 1):
                        e = math.exp(-(i * i + j * j) / (2 * sg * sg))
                        yy = min(_SP_GH - 1, max(0, y + j)); xx = min(_SP_GW - 1, max(0, x + i))
                        s += e * float(g[yy, xx]); q += e
                f[y, x] = s / q
        out.append((ch, f.reshape(-1)))
    c["soft"][key] = out
    return out


def _sp_letters(s: str) -> str:
    b = []
    for ch in str(s).upper():
        if "A" <= ch <= "Z":
            b.append(ch)
        elif ch == "0":
            b.append("O")
        elif ch == "5":
            b.append("S")
        elif ch == "1":
            b.append("I")
    return "".join(b)


def _sp_near(a: str, b: str, mx: int) -> bool:
    if abs(len(a) - len(b)) > mx:
        return False
    p = list(range(len(b) + 1))
    for i in range(1, len(a) + 1):
        d = p[0]; p[0] = i
        for j in range(1, len(b) + 1):
            t = p[j]
            p[j] = min(min(p[j], p[j - 1]) + 1, d + (0 if a[i - 1] == b[j - 1] else 1))
            d = t
    return p[len(b)] <= mx


def _sp_box_blur(a, r: int):
    """Separable box blur, edges clamped (Blur)."""
    np = _np()
    h, w = a.shape
    pad = np.pad(a, ((0, 0), (r, r)), mode="edge")
    cs = np.cumsum(pad, axis=1, dtype=np.float64)
    cs = np.concatenate([np.zeros((h, 1)), cs], axis=1)
    t = ((cs[:, 2 * r + 1:] - cs[:, :w]) / (2 * r + 1)).astype(np.float32)
    pad = np.pad(t, ((r, r), (0, 0)), mode="edge")
    cs = np.cumsum(pad, axis=0, dtype=np.float64)
    cs = np.concatenate([np.zeros((1, w)), cs], axis=0)
    return ((cs[2 * r + 1:, :] - cs[:h, :]) / (2 * r + 1)).astype(np.float32)


class _SpTitle:
    """RockReader.Title: the SCAN RESULTS title and the other lines ('under') of one Spooner prep."""

    def __init__(self):
        self.head = None          # (l, t, r, b) floats
        self.under = []           # [(letters, (x, y, w, h) of first word, rectf)]
        self.chan = 0


def _sp_lines_from_words(words):
    """Group engine words (text, x, y, w, h) into lines by vertical overlap, left to right."""
    ws = sorted([tuple(w[:5]) for w in words if str(w[0]).strip()], key=lambda w: (w[2] + w[4] / 2))
    lines = []
    for w in ws:
        cy = w[2] + w[4] / 2
        for ln in lines:
            if abs(ln["cy"] - cy) < max(4.0, 0.6 * max(w[4], ln["h"])):
                ln["ws"].append(w)
                n = len(ln["ws"])
                ln["cy"] = (ln["cy"] * (n - 1) + cy) / n
                ln["h"] = max(ln["h"], w[4])
                break
        else:
            lines.append({"cy": cy, "h": w[4], "ws": [w]})
    out = []
    for ln in lines:
        out.append(sorted(ln["ws"], key=lambda w: w[1]))
    return out


def _sp_title_from_lines(lines, sx, s):
    """Title(): returns (head or None, under list)."""
    t = None
    under = []
    for ws in lines:
        txt = ""; l = 1e9; tp = 1e9; r = -1.0; b = -1.0; started = ended = False
        for wd in ws:
            u = _sp_letters(wd[0]); br = wd[1:5]; txt += u
            if ended:
                continue
            if not started and not (_sp_near(u, "SCAN", 1) or _sp_near(u, "SCANRESULTS", 3)):
                continue
            spaced = started and 3 <= len(u) <= 8 and u.startswith("RES") and not _sp_near(u, "RESULTS", 2)
            started = True; l = min(l, br[0]); r = max(r, br[0] + br[2])
            if not spaced:
                tp = min(tp, br[1]); b = max(b, br[1] + br[3])
            if _sp_near(u, "RESULTS", 2) or _sp_near(u, "SCANRESULTS", 3) or spaced:
                ended = True
        if ended and t is None:
            t = (l / sx, tp / s, math.ceil(r / sx), math.ceil(b / s))
            continue
        w0 = ws[0][1:5]
        under.append((txt, (w0[0] / sx, w0[1] / s, w0[2] / sx, w0[3] / s)))
    if t is None:
        for l1 in lines:
            if len(l1) != 1 or not _sp_near(_sp_letters(l1[0][0]), "SCAN", 1):
                continue
            a1 = l1[0][1:5]
            for l2 in lines:
                u2 = "".join(_sp_letters(wd[0]) for wd in l2)
                a2 = l2[0][1:5]; z = l2[-1][1:5]
                if 3 <= len(u2) <= 8 and u2.startswith("RES") and not u2.startswith("RESI") and a2[0] > a1[0] + a1[2] and a2[0] < a1[0] + a1[2] * 2.2 and abs(a2[1] - a1[1]) < a1[3] * 1.3:
                    t = (a1[0] / sx, a1[1] / s, math.ceil((z[0] + z[2]) / sx), math.ceil((a1[1] + a1[3]) / s))
                    break
            if t is not None:
                break
    if t is not None:
        wdt, hgt = t[2] - t[0], t[3] - t[1]
        if wdt < 4 * hgt or wdt > 30 * hgt:
            t = None
    return t, under


def _sp_prep_img(rgb, ch, s, sx, soft=False):
    """Title prep image (black text on white), as Title() builds it."""
    from PIL import Image
    np = _np()
    y8 = np.asarray(rgb.convert("RGB")).astype(np.float32)[:, :, ch]
    h, w = y8.shape
    return y8


async def spooner_title_lines(engine, frame, cfg: dict | None = None):
    """Find the 5.0 SCAN RESULTS title the way RockReader.Read does and collect the lines under it.
    -> dict(head=(l,t,r,b), under=[(letters, rect)], chan=..) in frame pixels, or None."""
    from PIL import Image
    np = _np()
    W, H = frame.size
    cfg = cfg or {}
    a = cfg.get("search_area", [0.40, 0.12, 1.0, 0.97])
    box = (int(a[0] * W), int(a[1] * H), int(a[2] * W), int(a[3] * H))
    crop = frame.crop(box)
    s = max(1.0, min(2.7, 2880.0 / H))
    arr = np.asarray(crop.convert("RGB"))
    h, w = arr.shape[:2]
    rad = max(6, H // 70)
    for ch in (0, 1, 2):
        y8 = arr[:, :, ch].astype(np.float32)
        from PIL import ImageFilter
        bg = np.asarray(Image.fromarray(y8.astype(np.uint8)).filter(ImageFilter.BoxBlur(rad))).astype(np.float32)
        d = (y8 - bg) / np.maximum(40.0, 255.0 - bg)
        o = Image.fromarray(np.where(d > 0.38, 0, 255).astype(np.uint8))
        if s != 1:
            o = o.resize((max(1, int(w * s)), max(1, int(h * s))), Image.BICUBIC)
        try:
            words = await engine.words(o.convert("RGB"), sparse=True)
        except Exception as e:
            log.debug("spooner title OCR failed: %s", e)
            continue
        lines = _sp_lines_from_words(words)
        t, under = _sp_title_from_lines(lines, s, s)
        if t is None:
            # the Golem's letter-spaced title can read 'RESU]' with no SCAN before it on the same line
            for ws in lines:
                u = "".join(_sp_letters(x[0]) for x in ws)
                if _spooner_title(u) or any(_spooner_title(x[0]) for x in ws):
                    l = min(x[1] for x in ws if _spooner_title(x[0]) or True)
                    hit = [x for x in ws if _spooner_title(x[0])] or ws
                    x0 = min(x[1] for x in hit); y0 = min(x[2] for x in hit)
                    x1 = max(x[1] + x[3] for x in hit); y1 = max(x[2] + x[4] for x in hit)
                    t = (x0 / s, y0 / s, math.ceil(x1 / s), math.ceil(y1 / s))
                    under = []
                    for ws2 in lines:
                        if ws2 is ws:
                            continue
                        txt = "".join(_sp_letters(x[0]) for x in ws2)
                        w0 = ws2[0][1:5]
                        under.append((txt, (w0[0] / s, w0[1] / s, w0[2] / s, w0[3] / s)))
                    break
        if t is None:
            continue
        # Tesseract (sparse) reports one block per word, so its "lines" are single words; Windows OCR lines
        # join a label with its number. Use the words themselves as the 'under' entries as well.
        for wd in words:
            u = _sp_letters(wd[0])
            if u:
                under.append((u, (wd[1] / s, wd[2] / s, wd[3] / s, wd[4] / s)))
        ox, oy = box[0], box[1]
        head = (t[0] + ox, t[1] + oy, t[2] + ox, t[3] + oy)
        und = [(k, (r[0] + ox, r[1] + oy, r[2], r[3])) for k, r in under]
        return {"head": head, "under": und, "chan": ch, "lines": lines, "scale": s, "origin": box[:2]}
    return None


class _Sp:
    """Panel-space state for one read (PW x PH planes)."""

    def __init__(self):
        self.PW = 640
        self.PH = 240
        self.soft = None
        self.rowS = []
        self.rowU = []
        self.why = ""


def _sp_panel_at(rgb_arr, left, top, kx, ky, PW, PH):
    """PanelAt: bilinear sample, then take off the sky (lower quartile of the surroundings)."""
    np = _np()
    h, w = rgb_arr.shape[:2]
    xs = np.clip(left + np.arange(PW) * kx, 0, w - 1.001)
    ys = np.clip(top + np.arange(PH) * ky, 0, h - 1.001)
    x0 = np.floor(xs).astype(int); y0 = np.floor(ys).astype(int)
    wx = (xs - x0).astype(np.float32); wy = (ys - y0).astype(np.float32)
    x1 = np.minimum(w - 1, x0 + 1); y1 = np.minimum(h - 1, y0 + 1)
    c = []
    for i in range(3):
        p = rgb_arr[:, :, i].astype(np.float32)
        a = (p[np.ix_(y0, x0)] * (1 - wx) + p[np.ix_(y0, x1)] * wx) * (1 - wy)[:, None] + \
            (p[np.ix_(y1, x0)] * (1 - wx) + p[np.ix_(y1, x1)] * wx) * wy[:, None]
        c.append(a.astype(np.float32))
    D, R = 3, 9
    sw, sh = PW // D, PH // D
    for i in range(3):
        samp = c[i][:sh * D:D, :sw * D:D].astype(int)
        m = np.zeros((sh, sw), dtype=np.float32)
        for y in range(sh):
            ya, yb = max(0, y - R), min(sh - 1, y + R)
            for x in range(sw):
                xa, xb = max(0, x - R), min(sw - 1, x + R)
                win = samp[ya:yb + 1, xa:xb + 1].ravel()
                hist = np.bincount(np.clip(win, 0, 255), minlength=256)
                want = len(win) // 4
                cs = np.cumsum(hist)
                v = int(np.searchsorted(cs, want + 1)) if cs[-1] > want else 255
                # C#: sum = hist[0]; while sum <= want and v < 255: sum += hist[++v]
                v = 0; sm = hist[0]
                while sm <= want and v < 255:
                    v += 1; sm += hist[v]
                m[y, x] = v
        yy = np.minimum(sh - 1, np.arange(PH) // D); xx = np.minimum(sw - 1, np.arange(PW) // D)
        g = m[np.ix_(yy, xx)]
        c[i] = np.clip((c[i] - g) / np.maximum(30.0, 255.0 - g) * 255.0, 0, 255).astype(np.float32)
    return c


def _sp_ink(c):
    np = _np()
    R, G, B = c
    alt = np.where(R >= G, 255 - 4 * np.maximum(0, G - B - 25), 255)
    return np.maximum(0, np.minimum(np.maximum(R, G), alt)).astype(np.float32)


def _sp_nolabel(c, a, PW, PH):
    np = _np()
    o = (c[0] > 90) & (c[0] - c[2] > 60) & (c[1] - c[2] > 28)
    near = np.zeros_like(o)
    for j in (-1, 0, 1):
        for i in (-1, 0, 1):
            ys0, ys1 = max(0, j), min(PH, PH + j)
            xs0, xs1 = max(0, i), min(PW, PW + i)
            near[ys0:ys1, xs0:xs1] |= o[ys0 - j:ys1 - j, xs0 - i:xs1 - i]
    return np.where(near & (a < 170), 0.6, 1.0).astype(np.float32)


def _sp_row(sp, a, wt, yc, x0, xEnd, dy=5, gapMax=1.75):
    """Row(): one row's number by digit templates. -> (text, score, at, sure)"""
    np = _np()
    PW, PH = sp.PW, sp.PH
    A = a.reshape(PH, PW); Wt = wt.reshape(PH, PW)
    GW, GH = _SP_GW, _SP_GH
    hits = []
    score = 0.0; sure = 0.0; at = []
    xmax = min(xEnd, PW - GW // 2 - 1)
    for y in range(int(yc) - dy, int(yc) + dy + 1):
        if y - GH // 2 < 0 or y + GH // 2 >= PH:
            continue
        for x in range(int(x0), int(xmax)):
            if x - GW // 2 < 0:
                continue
            f = A[y - GH // 2:y + GH // 2 + 1, x - GW // 2:x - GW // 2 + GW].reshape(-1)
            u = Wt[y - GH // 2:y + GH // 2 + 1, x - GW // 2:x - GW // 2 + GW].reshape(-1)
            mn = float(f.min()); mx = float(f.max())
            sw = float(u.sum())
            if mx - mn < 60 or sw < f.size * 0.5:
                continue
            sf = float((u * f).sum()); sff = float((u * f * f).sum())
            vf = sff - sf * sf / sw
            if vf < 1:
                continue
            for ch, t in sp.soft:
                st = float((u * t).sum()); stt = float((u * t * t).sum()); s = float((u * f * t).sum())
                s = (s - st * sf / sw) / math.sqrt(max(1.0, (stt - st * st / sw)) * vf)
                if s > 0.66:
                    hits.append((s, x, ch))
    hits.sort(key=lambda e: -e[0])
    got = []
    for e in hits:
        if all(abs(g[1] - e[1]) >= 10 for g in got):
            got.append(e)
    got.sort(key=lambda e: e[1])
    best = None; bs = 0.0
    for i in range(len(got)):
        run = [got[i]]; s = got[i][0]
        for j in range(i + 1, len(got)):
            gap = (got[j][1] - got[j - 1][1]) / _SP_PITCH
            if 0.8 < gap < gapMax:
                run.append(got[j]); s += got[j][0]
            else:
                break
        if s > bs:
            bs = s; best = run
    if best is None:
        return "", score, at, sure
    sb = []; score = 1.0; sure = 1.0; sp.rowS = []; sp.rowU = []
    for i, b in enumerate(best):
        if i > 0 and b[2] != "%" and (b[1] - best[i - 1][1]) / _SP_PITCH > 1.25:
            sb.append(".")
        sb.append(b[2]); at.append(b[1]); score = min(score, b[0]); su = 1.0
        for e in hits:
            if e[2] != b[2] and abs(e[1] - b[1]) < 4:
                su = b[0] - e[0]; break
        sure = min(sure, su); sp.rowS.append(b[0]); sp.rowU.append(su)
        if b[2] == "%":
            break
    return "".join(sb), score, at, sure


def _sp_mid(sp, a, yc, x0, xe):
    PW, PH = sp.PW, sp.PH
    A = a.reshape(PH, PW)
    SP = 16
    rows = [0] * (2 * SP + 1); top = 0; ti = -1
    for j in range(-SP, SP + 1):
        y = yc + j
        if y < 0 or y >= PH:
            continue
        n = int((A[y, max(0, x0):max(0, min(PW, xe))] > 140).sum())
        rows[j + SP] = n
        if n > top:
            top = n; ti = j + SP
    if top < 3:
        return yc
    lo = hi = ti
    while lo > 0 and rows[lo - 1] * 4 >= top:
        lo -= 1
    while hi < 2 * SP and rows[hi + 1] * 4 >= top:
        hi += 1
    m = yc - SP + (lo + hi) // 2
    return m if abs(m - yc) <= 12 else yc


def _sp_whole(sp, m, s, u, at):
    i = m.find(".")
    if i < 0:
        return m, s, u
    if i != len(m) - 2 or i < 1 or len(sp.rowS) != len(at):
        return "", s, u
    s = 1.0; u = 1.0
    for j in range(len(at) - 1):
        s = min(s, sp.rowS[j]); u = min(u, sp.rowU[j])
    del at[-1]
    return m[:i], s, u


def _sp_numbers5(sp, c, a, yc, x0, xe):
    np = _np()
    one = np.ones(a.size, dtype=np.float32)
    wt = _sp_nolabel(c, a.reshape(sp.PH, sp.PW), sp.PW, sp.PH).reshape(-1)
    a = a.reshape(-1)
    m, s1, x1, u1 = _sp_row(sp, a, one, yc[0], x0[0], xe)
    m, s1, u1 = _sp_whole(sp, m, s1, u1, x1)
    if not (1 <= len(m) <= 7 and m.isdigit() and int(m) >= 1):
        sp.why = "panel seen, mass not read"; return None
    mass = int(m)
    end = x1[-1]
    r, s2, x2, u2 = _sp_row(sp, a, wt, yc[1], max(x0[1], end - int(4.5 * _SP_PITCH)), end + 12)
    if not r.endswith("%") or not r[:-1].isdigit() or int(r[:-1]) > 100:
        sp.why = "panel seen, resistance not read"; return None
    res = int(r[:-1])
    if abs(x2[-1] - end) > 10:
        sp.why = "panel seen, resistance cut off"; return None
    if min(u1, u2) < _SP_SURE:
        sp.why = "panel seen, a digit could be either of two"; return None
    k = {"mass": mass, "res": res, "score": min(s1, s2), "sure": min(u1, u2), "inst": -1.0, "side": 0}
    n, s3, x3, u3 = _sp_row(sp, a, wt, yc[2], max(x0[2], end - int(5.6 * _SP_PITCH)), end + 8)
    try:
        dd = float(n)
    except ValueError:
        dd = None
    if s3 >= 0.72 and u3 >= 0.03 and "." in n and n.find(".") == len(n) - 3 and len(n) >= 4 and x3 and abs(x3[-1] - end) <= 6 and dd is not None:
        k["inst"] = dd
    A2 = a.reshape(sp.PH, sp.PW)
    Rs = Gs = q = 0.0
    for y in range(yc[1] - 9, yc[1] + 10):
        for x in range(x2[0] - 7, min(x2[-1] + 8, sp.PW)):
            if y < 0 or y >= sp.PH or x < 0:
                continue
            if A2[y, x] < 150:
                continue
            Rs += float(c[0][y, x]); Gs += float(c[1][y, x]); q += 1
    if q > 0:
        k["side"] = 1 if Rs / q - Gs / q > 51 else -1 if Gs / q - Rs / q > 45 else 0
    sp.why = ""
    return k


def spooner_read5(frame, title: dict, debug: dict | None = None):
    """Read5: labels -> rows -> digit templates, two looks (ink, red alone). -> rock dict or None."""
    np = _np()
    sp = _Sp()
    rgb = np.asarray(frame.convert("RGB"))
    t = title["head"]
    tl, tt, tr, tb = t
    th = tb - tt
    lab = [None, None, None]
    want = ["MASS", "RESISTANCE", "INSTABILITY"]; tol = [1, 3, 4]
    for kk, r in title["under"]:
        top = r[1]; left = r[0]; rh = r[3]; right = r[0] + r[2]
        if top <= tt or top > tb + th * 14 or abs(left - tl) > max(th, rh) * 2:
            continue
        for i in range(3):
            u = kk[:len(want[i])]
            like = (len(u) >= 3 and _sp_near(u, want[i], tol[i])) or (i == 0 and 3 <= len(kk) <= 4 and kk.endswith("SS")) \
                or (i == 1 and len(kk) >= 8 and kk.startswith("RES")) or (i == 2 and len(kk) >= 6 and ("STAB" in kk or kk.endswith("TY")))
            # Tesseract on this box cuts the labels short ('RES:', 'INST:' -> 'WAST', 'STi'); accept those
            # prefixes too when the word starts where the labels start
            if not like and i == 1 and kk in ("RES", "RESI", "RESS") :
                like = True
            if not like and i == 2 and (kk in ("STI", "WAST", "INST", "NST") or (len(kk) >= 3 and kk.endswith("ST"))):
                like = True
            if not like and i == 0 and kk in ("MAS", "MASS"):
                like = True
            if lab[i] is None and like:
                lab[i] = (left, top, right, top + rh)
                break
    got = sum(1 for r in lab if r is not None)
    if debug is not None:
        debug["labels"] = lab; debug["under"] = title["under"]; debug["head"] = t
    if got < 2:
        sp.why = "not a 5.0 panel"; title["why"] = sp.why
        return None
    cy = lambda r: r[1] + (r[3] - r[1]) / 2
    hs = sorted((r[3] - r[1]) for r in lab if r is not None)
    Hh = (hs[0] + hs[1]) / 2 if len(hs) == 2 else hs[1]
    a0 = 0 if lab[0] is not None else 1
    a1 = 2 if lab[2] is not None else 1
    d = (cy(lab[a1]) - cy(lab[a0])) / (a1 - a0)
    if Hh < 5 or d < Hh * 1.3 or d > Hh * 3.5:
        title["why"] = "panel seen, its rows not found"; return None
    lx = min(r[0] for r in lab if r is not None)
    ys = [cy(lab[i]) if lab[i] is not None else cy(lab[a0]) + (i - a0) * d for i in range(3)]
    ln = [3.9, 7.6, 7.4]
    ends = [lab[i][2] if lab[i] is not None else lx + Hh * ln[i] for i in range(3)]
    if lab[0] is None:
        lab[0] = (lx, ys[0] - Hh / 2, lx + Hh * ln[0], ys[0] + Hh / 2)
    L0 = lx + Hh * 3.0; far = lx + Hh * 24.0
    sp.PW = 640
    G = 1.0; F = 0.0; bs = 0.0; Hd = 0.425 * d
    for g, f in ((1.0, 1.2), (0.94, 1.2), (1.06, 1.2), (1.0, 1.34), (1.0, 1.06)):
        ky = Hd * g / 19.0; kx = Hd * g * 0.68 * f / 15.2
        sp.PH = int((ys[2] - ys[0]) / ky) + 56
        sp.soft = _sp_soften(int(_SP_HW * ky), True)
        c = _sp_panel_at(rgb, L0, ys[0] - 28 * ky, kx, ky, sp.PW, sp.PH)
        a = _sp_ink(c).reshape(-1)
        one = np.ones(a.size, dtype=np.float32)
        xm = max(0, int((ends[0] - L0) / kx)); xz = int((far - L0) / kx)
        m, s1, x1, u1 = _sp_row(sp, a, one, _sp_mid(sp, a, 28, xm, xz), xm, xz)
        m, s1, u1 = _sp_whole(sp, m, s1, u1, x1)
        if not (1 <= len(m) <= 7 and m.isdigit() and int(m) >= 1):
            continue
        if s1 + min(u1, 0.05) > bs:
            bs = s1 + min(u1, 0.05); G = g; F = f
    if bs == 0:
        title["why"] = "panel seen, mass not read"; return None
    KY = Hd * G / 19.0; KX = Hd * G * 0.68 * F / 15.2
    sp.PH = int((ys[2] - ys[0]) / KY) + 56
    sp.soft = _sp_soften(int(_SP_HW * KY), True)
    C = _sp_panel_at(rgb, L0, ys[0] - 28 * KY, KX, KY, sp.PW, sp.PH)
    C0 = _sp_ink(C)
    yc = [28, int(round(28 + (ys[1] - ys[0]) / KY)), int(round(28 + (ys[2] - ys[0]) / KY))]
    x0 = [max(0, int((ends[i] - L0) / KX)) for i in range(3)]
    xe = int((far - L0) / KX)
    yc = [_sp_mid(sp, C0.reshape(-1), yc[i], x0[i], xe) for i in range(3)]
    A = _sp_numbers5(sp, C, C0, yc, x0, xe); why = sp.why
    B = _sp_numbers5(sp, C, C[0], yc, x0, xe)
    if debug is not None:
        debug.update(scale=(G, F), KX=KX, KY=KY, yc=yc, x0=x0, xe=xe, A=A, B=B, whyA=why, whyB=sp.why, ys=ys, d=d, H=Hh, lx=lx)
    if A is not None and B is not None and (A["mass"] != B["mass"] or A["res"] != B["res"]):
        title["why"] = "panel seen, two looks don't agree"; return None
    if A is None and B is None:
        title["why"] = why; return None
    if (A is None or B is None) and (A or B)["sure"] < 0.045:
        title["why"] = why if A is None else "panel seen, only one look was sure"; return None
    if A is None:
        B["inst"] = -1
    elif B is not None and B["inst"] >= 0 and B["inst"] != A["inst"]:
        A["inst"] = -1
    if A is not None and B is not None:
        A["looks"] = 2; A["sure"] = max(A["sure"], B["sure"])
    k = A if A is not None else B
    k["head"] = (tl, tt, tl + round(Hh * 19), tb)
    k["geom"] = {"H": Hh, "d": d, "row_top": lab[0][1], "lx": lx - tl, "y2": ys[2] - tt, "kx": KX, "ky": KY}
    # rock name: the line between the title and MASS
    k["name"] = ""
    for kk, r in title["under"]:
        if r[1] > tt + th - 2 and r[1] < lab[0][1] - Hh * 0.5 and abs(r[0] - tl) < Hh * 2 and len(kk) >= 3:
            k["name"] = kk[:24]; break
    title["why"] = ""
    return k
