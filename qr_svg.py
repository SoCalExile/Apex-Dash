"""Tiny zero-dependency QR code generator (byte mode, versions 1-6, ECC level M).

qr_matrix(text) -> square list of lists of bool (True = dark), including the quiet zone is NOT added.
qr_svg(text)    -> standalone SVG string (with a 4-module quiet zone).
Used for the tablet/phone pairing QR in Dash CONFIG.
"""
from __future__ import annotations

# version: (total codewords, ecc codewords per block, [(block count, data codewords per block), ...], alignment centers)
_V = {
    1: (26, 10, [(1, 16)], []),
    2: (44, 16, [(1, 28)], [6, 18]),
    3: (70, 26, [(1, 44)], [6, 22]),
    4: (100, 18, [(2, 32)], [6, 26]),
    5: (134, 24, [(2, 43)], [6, 30]),
    6: (172, 16, [(4, 27)], [6, 34]),
}

# ---- GF(256) arithmetic (primitive polynomial 0x11D)
_EXP = [0] * 512
_LOG = [0] * 256
_x = 1
for _i in range(255):
    _EXP[_i] = _x
    _LOG[_x] = _i
    _x <<= 1
    if _x & 0x100:
        _x ^= 0x11D
for _i in range(255, 512):
    _EXP[_i] = _EXP[_i - 255]


def _mul(a: int, b: int) -> int:
    return 0 if a == 0 or b == 0 else _EXP[_LOG[a] + _LOG[b]]


def _rs_generator(n: int) -> list[int]:
    g = [1]
    for i in range(n):
        ng = [0] * (len(g) + 1)
        for j, c in enumerate(g):
            ng[j] ^= c
            ng[j + 1] ^= _mul(c, _EXP[i])
        g = ng
    return g


def _rs_ecc(data: list[int], n: int) -> list[int]:
    g = _rs_generator(n)
    rem = [0] * n
    for b in data:
        f = b ^ rem[0]
        rem = rem[1:] + [0]
        if f:
            for j in range(n):
                rem[j] ^= _mul(g[j + 1], f)
    return rem


def _bch(val: int, poly: int, bits: int) -> int:
    v = val << bits
    top = poly.bit_length() - 1
    while v.bit_length() - 1 >= top:
        v ^= poly << (v.bit_length() - 1 - top)
    return (val << bits) | v


def _format_bits(mask: int) -> int:
    return _bch((0b00 << 3) | mask, 0x537, 10) ^ 0x5412       # ECC level M = 0b00


def _version_bits(ver: int) -> int:
    return _bch(ver, 0x1F25, 12)


def _codewords(data: bytes) -> tuple[int, list[int]]:
    ver = None
    for v, (_, _, blocks, _) in _V.items():
        cap = sum(c * d for c, d in blocks)
        if 2 + len(data) <= cap:          # 4-bit mode + 8-bit count = 12 bits -> 2 bytes overhead (rounded up)
            ver = v
            break
    if ver is None:
        raise ValueError("text too long for QR versions 1-6")
    total, ecn, blocks, _ = _V[ver]
    bits: list[int] = []

    def put(val, n):
        for i in range(n - 1, -1, -1):
            bits.append((val >> i) & 1)

    put(0b0100, 4)
    put(len(data), 8)
    for b in data:
        put(b, 8)
    cap_bits = sum(c * d for c, d in blocks) * 8
    put(0, min(4, cap_bits - len(bits)))
    while len(bits) % 8:
        bits.append(0)
    cw = [int("".join(map(str, bits[i:i + 8])), 2) for i in range(0, len(bits), 8)]
    pad = 0xEC
    while len(cw) * 8 < cap_bits:
        cw.append(pad)
        pad ^= 0xEC ^ 0x11
    dblocks, eblocks, pos = [], [], 0
    for cnt, dlen in blocks:
        for _ in range(cnt):
            d = cw[pos:pos + dlen]
            pos += dlen
            dblocks.append(d)
            eblocks.append(_rs_ecc(d, ecn))
    out = []
    for i in range(max(len(d) for d in dblocks)):
        out += [d[i] for d in dblocks if i < len(d)]
    for i in range(ecn):
        out += [e[i] for e in eblocks]
    return ver, out


_MASKS = [
    lambda r, c: (r + c) % 2 == 0,
    lambda r, c: r % 2 == 0,
    lambda r, c: c % 3 == 0,
    lambda r, c: (r + c) % 3 == 0,
    lambda r, c: (r // 2 + c // 3) % 2 == 0,
    lambda r, c: (r * c) % 2 + (r * c) % 3 == 0,
    lambda r, c: ((r * c) % 2 + (r * c) % 3) % 2 == 0,
    lambda r, c: ((r + c) % 2 + (r * c) % 3) % 2 == 0,
]


def _base(ver: int):
    n = 17 + 4 * ver
    m = [[False] * n for _ in range(n)]
    fn = [[False] * n for _ in range(n)]

    def setf(r, c, dark):
        if 0 <= r < n and 0 <= c < n:
            m[r][c] = dark
            fn[r][c] = True

    for r in range(n):                                   # timing
        setf(6, r, r % 2 == 0)
        setf(r, 6, r % 2 == 0)
    for (cr, cc) in ((3, 3), (3, n - 4), (n - 4, 3)):    # finders
        for dr in range(-4, 5):
            for dc in range(-4, 5):
                d = max(abs(dr), abs(dc))
                setf(cr + dr, cc + dc, d != 2 and d != 4)
    centers = _V[ver][3]
    for ar in centers:
        for ac in centers:
            if (ar < 8 and ac < 8) or (ar < 8 and ac > n - 9) or (ar > n - 9 and ac < 8):
                continue
            for dr in range(-2, 3):
                for dc in range(-2, 3):
                    setf(ar + dr, ac + dc, max(abs(dr), abs(dc)) != 1)
    # reserve format areas
    for i in range(9):
        if i != 6:
            setf(8, i, False)
            setf(i, 8, False)
    for i in range(8):
        setf(8, n - 1 - i, False)
        setf(n - 1 - i, 8, False)
    setf(n - 8, 8, True)                                 # dark module
    if ver >= 7:
        vb = _version_bits(ver)
        for i in range(18):
            bit = bool((vb >> i) & 1)
            setf(n - 11 + i % 3, i // 3, bit)
            setf(i // 3, n - 11 + i % 3, bit)
    return m, fn


def _place_format(m, mask: int):
    n = len(m)
    fb = _format_bits(mask)
    bit = lambda i: bool((fb >> i) & 1)  # noqa: E731
    for i in range(6):
        m[i][8] = bit(i)
    m[7][8] = bit(6)
    m[8][8] = bit(7)
    m[8][7] = bit(8)
    for i in range(9, 15):
        m[8][14 - i] = bit(i)
    for i in range(8):
        m[8][n - 1 - i] = bit(i)
    for i in range(8, 15):
        m[n - 15 + i][8] = bit(i)
    m[n - 8][8] = True


def _place_data(m, fn, cw: list[int], mask: int):
    n = len(m)
    bits = [(b >> i) & 1 for b in cw for i in range(7, -1, -1)]
    k = 0
    right = n - 1
    while right >= 1:
        if right == 6:
            right = 5
        for vert in range(n):
            for j in range(2):
                c = right - j
                upward = ((right + 1) & 2) == 0
                r = (n - 1 - vert) if upward else vert
                if not fn[r][c]:
                    b = bool(bits[k]) if k < len(bits) else False
                    k += 1
                    if _MASKS[mask](r, c):
                        b = not b
                    m[r][c] = b
        right -= 2


def _penalty(m) -> int:
    n = len(m)
    p = 0
    lines = [row[:] for row in m] + [[m[r][c] for r in range(n)] for c in range(n)]
    for ln in lines:
        run, prev = 0, None
        for v in ln + [None]:
            if v == prev:
                run += 1
            else:
                if run >= 5:
                    p += run - 2
                run, prev = 1, v
        s = "".join("1" if v else "0" for v in ln)
        p += 40 * (s.count("10111010000") + s.count("00001011101"))
    for r in range(n - 1):
        for c in range(n - 1):
            if m[r][c] == m[r][c + 1] == m[r + 1][c] == m[r + 1][c + 1]:
                p += 3
    dark = sum(v for row in m for v in row)
    p += 10 * (abs(dark * 20 - n * n * 10) // (n * n))
    return p


def qr_matrix(text: str) -> list[list[bool]]:
    ver, cw = _codewords(str(text).encode("utf-8"))
    best, best_p = None, None
    for mask in range(8):
        m, fn = _base(ver)
        _place_data(m, fn, cw, mask)
        _place_format(m, mask)
        pen = _penalty(m)
        if best_p is None or pen < best_p:
            best, best_p = m, pen
    return best


def qr_svg(text: str, quiet: int = 4, dark: str = "#000000", light: str = "#ffffff") -> str:
    m = qr_matrix(text)
    n = len(m)
    size = n + 2 * quiet
    parts = []
    for r, row in enumerate(m):
        c = 0
        while c < n:
            if row[c]:
                c2 = c
                while c2 < n and row[c2]:
                    c2 += 1
                parts.append(f"M{c + quiet} {r + quiet}h{c2 - c}v1h{c - c2}z")
                c = c2
            else:
                c += 1
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {size} {size}" shape-rendering="crispEdges">'
            f'<rect width="{size}" height="{size}" fill="{light}"/><path d="{"".join(parts)}" fill="{dark}"/></svg>')
