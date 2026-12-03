"""Barcode symbols for UDI labels (M10 7.1): Code 128 / GS1-128 and GS1 DataMatrix ECC200.

Pure Python, deterministic. Results are module matrices (rows of 0/1) that the SVG/PDF renderers draw as vector
rectangles; ZPL output lets the printer build the symbol from the same data (`udi/zpl.py`).
"""
from __future__ import annotations

from dataclasses import dataclass

GS = "\x1d"

# ------------------------------------------------------------------------------------------------ Code 128
#: bar/space widths of the 107 symbols (0..105 values, 106 = stop incl. the final bar)
C128 = (
    "212222 222122 222221 121223 121322 131222 122213 122312 132212 221213 221312 231212 112232 122132 122231 "
    "113222 123122 123221 223211 221132 221231 213212 223112 312131 311222 321122 321221 312212 322112 322211 212123 "
    "212321 232121 111323 131123 131321 112313 132113 132311 211313 231113 231311 112133 112331 132131 113123 113321 "
    "133121 313121 211331 231131 213113 213311 213131 311123 311321 331121 312113 312311 332111 314111 221411 431111 "
    "111224 111422 121124 121421 141122 141221 112214 112412 122114 122411 142112 142211 241211 221114 413111 241112 "
    "134111 111242 121142 121241 114212 124112 124211 411212 421112 421211 212141 214121 412121 111143 111341 131141 "
    "114113 114311 411113 411311 113141 114131 311141 411131 211412 211214 211232 2331112").split()
START_B, START_C, CODE_B, CODE_C, FNC1, STOP = 104, 105, 100, 99, 102, 106


def _digits_run(s: str, i: int) -> int:
    n = 0
    while i + n < len(s) and s[i + n].isdigit():
        n += 1
    return n


def code128_values(data: str, gs1: bool = True) -> list[int]:
    """Symbol values incl. start, FNC1 (GS1), code set switches, check value and stop.

    Start C when the data opens with >= 4 digits (or is all digits, even count); in B, switch to C for a digit run
    of >= 4 at the end or >= 6 elsewhere (an odd run sends its first digit in B). `GS` = FNC1."""
    for ch in data:
        if ch != GS and not 32 <= ord(ch) <= 126:
            raise ValueError(f"Code 128 set B cannot encode {ch!r}")
    run0 = _digits_run(data, 0)
    use_c = run0 >= 4 or (run0 == len(data) and run0 % 2 == 0 and run0 >= 2)
    vals = [START_C if use_c else START_B]
    if gs1:
        vals.append(FNC1)
    cset = "C" if use_c else "B"
    i = 0
    while i < len(data):
        ch = data[i]
        if ch == GS:
            vals.append(FNC1)
            i += 1
            continue
        if cset == "C":
            if i + 1 < len(data) and ch.isdigit() and data[i + 1].isdigit():
                vals.append(int(data[i:i + 2]))
                i += 2
                continue
            vals.append(CODE_B)
            cset = "B"
            continue
        run = _digits_run(data, i)
        if run >= 4 and (i + run == len(data) or run >= 6):
            if run % 2:
                vals.append(ord(ch) - 32)
                i += 1
            vals.append(CODE_C)
            cset = "C"
            continue
        vals.append(ord(ch) - 32)
        i += 1
    check = (vals[0] + sum(k * v for k, v in enumerate(vals[1:], start=1))) % 103
    return vals + [check, STOP]


def code128_modules(data: str, gs1: bool = True) -> list[int]:
    """One row of modules (1 = bar) without quiet zones."""
    row: list[int] = []
    for v in code128_values(data, gs1):
        for k, w in enumerate(C128[v]):
            row += [1 if k % 2 == 0 else 0] * int(w)
    return row


# ------------------------------------------------------------------------------------------------ DataMatrix
@dataclass(frozen=True)
class DmSize:
    size: int
    regions: int          # per side
    data_cw: int
    ecc_cw: int


#: square ECC200 symbols with one Reed-Solomon block (enough for UDI data: <= 144 data codewords)
DM_SIZES = (DmSize(10, 1, 3, 5), DmSize(12, 1, 5, 7), DmSize(14, 1, 8, 10), DmSize(16, 1, 12, 12),
            DmSize(18, 1, 18, 14), DmSize(20, 1, 22, 18), DmSize(22, 1, 30, 20), DmSize(24, 1, 36, 24),
            DmSize(26, 1, 44, 28), DmSize(32, 2, 62, 36), DmSize(36, 2, 86, 42), DmSize(40, 2, 114, 48),
            DmSize(44, 2, 144, 56))

_EXP = [0] * 512
_LOG = [0] * 256
_x = 1
for _i in range(255):
    _EXP[_i] = _x
    _LOG[_x] = _i
    _x <<= 1
    if _x & 0x100:
        _x ^= 0x12D
for _i in range(255, 512):
    _EXP[_i] = _EXP[_i - 255]


def _mul(a: int, b: int) -> int:
    return 0 if a == 0 or b == 0 else _EXP[_LOG[a] + _LOG[b]]


def _generator(n: int) -> list[int]:
    """Coefficients g[0..n] (g[n] = 1) of prod (x - a^i), i = 1..n."""
    g = [1]
    for i in range(1, n + 1):
        nxt = [0] * (len(g) + 1)
        for j, c in enumerate(g):
            nxt[j] ^= _mul(c, _EXP[i])
            nxt[j + 1] ^= c
        g = nxt
    return g


def rs_ecc(data: list[int], n: int) -> list[int]:
    g = _generator(n)
    ecc = [0] * n
    for d in data:
        k = d ^ ecc[0]
        ecc = ecc[1:] + [0]
        for j in range(n):
            ecc[j] ^= _mul(k, g[n - 1 - j])
    return ecc


def dm_codewords(data: str, gs1: bool = True) -> list[int]:
    """ASCII encodation: FNC1 (232) first in GS1 mode, digit pairs 130+nn, `GS` -> FNC1."""
    out = [232] if gs1 else []
    i = 0
    while i < len(data):
        ch = data[i]
        if ch == GS:
            out.append(232)
            i += 1
        elif ch.isdigit() and i + 1 < len(data) and data[i + 1].isdigit():
            out.append(130 + int(data[i:i + 2]))
            i += 2
        elif ord(ch) < 128:
            out.append(ord(ch) + 1)
            i += 1
        else:
            out += [235, ord(ch) - 127]
            i += 1
    return out


def dm_pad(cw: list[int], capacity: int) -> list[int]:
    out = list(cw)
    if len(out) < capacity:
        out.append(129)
    while len(out) < capacity:
        r = ((149 * (len(out) + 1)) % 253) + 1
        v = 129 + r
        out.append(v - 254 if v > 254 else v)
    return out


def _place(nrow: int, ncol: int, cws: list[int]) -> list[list[int]]:
    """ISO/IEC 16022 Annex F placement of codeword bits into the mapping matrix."""
    grid: list[list[int | None]] = [[None] * ncol for _ in range(nrow)]

    def module(r: int, c: int, chr_: int, bit: int) -> None:
        if r < 0:
            r += nrow
            c += 4 - ((nrow + 4) % 8)
        if c < 0:
            c += ncol
            r += 4 - ((ncol + 4) % 8)
        v = cws[chr_ - 1] if chr_ - 1 < len(cws) else 0
        grid[r][c] = (v >> (8 - bit)) & 1

    def utah(r: int, c: int, ch: int) -> None:
        for rr, cc, b in ((r - 2, c - 2, 1), (r - 2, c - 1, 2), (r - 1, c - 2, 3), (r - 1, c - 1, 4),
                          (r - 1, c, 5), (r, c - 2, 6), (r, c - 1, 7), (r, c, 8)):
            module(rr, cc, ch, b)

    def corner(ch: int, spec: tuple[tuple[int, int], ...]) -> None:
        for b, (rr, cc) in enumerate(spec, start=1):
            module(rr if rr >= 0 else nrow + rr, cc if cc >= 0 else ncol + cc, ch, b)

    c1 = ((-1, 0), (-1, 1), (-1, 2), (0, -2), (0, -1), (1, -1), (2, -1), (3, -1))
    c2 = ((-3, 0), (-2, 0), (-1, 0), (0, -4), (0, -3), (0, -2), (0, -1), (1, -1))
    c3 = ((-3, 0), (-2, 0), (-1, 0), (0, -2), (0, -1), (1, -1), (2, -1), (3, -1))
    c4 = ((-1, 0), (-1, -1), (0, -3), (0, -2), (0, -1), (1, -3), (1, -2), (1, -1))
    ch, r, c = 1, 4, 0
    while True:
        if r == nrow and c == 0:
            corner(ch, c1)
            ch += 1
        if r == nrow - 2 and c == 0 and ncol % 4:
            corner(ch, c2)
            ch += 1
        if r == nrow - 2 and c == 0 and ncol % 8 == 4:
            corner(ch, c3)
            ch += 1
        if r == nrow + 4 and c == 2 and not ncol % 8:
            corner(ch, c4)
            ch += 1
        while True:
            if r < nrow and c >= 0 and grid[r][c] is None:
                utah(r, c, ch)
                ch += 1
            r -= 2
            c += 2
            if not (r >= 0 and c < ncol):
                break
        r += 1
        c += 3
        while True:
            if r >= 0 and c < ncol and grid[r][c] is None:
                utah(r, c, ch)
                ch += 1
            r += 2
            c -= 2
            if not (r < nrow and c >= 0):
                break
        r += 3
        c += 1
        if not (r < nrow or c < ncol):
            break
    if grid[nrow - 1][ncol - 1] is None:
        grid[nrow - 1][ncol - 1] = grid[nrow - 2][ncol - 2] = 1
    return [[v or 0 for v in row] for row in grid]


def dm_size_for(n_cw: int) -> DmSize:
    for s in DM_SIZES:
        if s.data_cw >= n_cw:
            return s
    raise ValueError("data too long for a single-block DataMatrix (max 144 codewords)")


def datamatrix(data: str, gs1: bool = True, size: int | None = None) -> list[list[int]]:
    """Module matrix (rows top to bottom, 1 = dark) without the quiet zone."""
    cw = dm_codewords(data, gs1)
    sz = next(s for s in DM_SIZES if s.size == size) if size else dm_size_for(len(cw))
    if len(cw) > sz.data_cw:
        raise ValueError("data too long for the symbol size")
    full = dm_pad(cw, sz.data_cw)
    full += rs_ecc(full, sz.ecc_cw)
    reg = (sz.size - 2 * sz.regions) // sz.regions
    mapping = _place(reg * sz.regions, reg * sz.regions, full)
    out = [[0] * sz.size for _ in range(sz.size)]
    blk = reg + 2
    for by in range(sz.regions):
        for bx in range(sz.regions):
            oy, ox = by * blk, bx * blk
            for y in range(blk):
                for x in range(blk):
                    if y == blk - 1 or x == 0:
                        v = 1                                    # solid L: left column, bottom row
                    elif y == 0:
                        v = 1 if x % 2 == 0 else 0               # top clock track
                    elif x == blk - 1:
                        v = 1 if y % 2 else 0                    # right clock track
                    else:
                        v = mapping[by * reg + y - 1][bx * reg + x - 1]
                    out[oy + y][ox + x] = v
    return out
