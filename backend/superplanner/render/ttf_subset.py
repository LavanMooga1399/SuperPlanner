"""TrueType reading and deterministic subsetting for the in-house PDF writer (M10 5).

Only what a simple (WinAnsi) TrueType font in PDF needs: metrics, a Unicode cmap, and a subset font file with
renumbered glyphs (composites followed), a (3,1) format 4 cmap for the kept characters, `post` 3.0 and fixed
checksums. The same input always gives the same bytes.
"""
from __future__ import annotations

import struct
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

FONT_DIR = Path(__file__).parent / "fonts"
FONTS = {"regular": "DejaVuSans.ttf", "bold": "DejaVuSans-Bold.ttf"}
KEEP_TABLES = ("OS/2", "cvt ", "fpgm", "glyf", "head", "hhea", "hmtx", "loca", "maxp", "name", "post", "prep",
               "cmap")


def _u16(b: bytes, o: int) -> int:
    return struct.unpack_from(">H", b, o)[0]


def _i16(b: bytes, o: int) -> int:
    return struct.unpack_from(">h", b, o)[0]


def _u32(b: bytes, o: int) -> int:
    return struct.unpack_from(">I", b, o)[0]


def _checksum(data: bytes) -> int:
    data = data + b"\0" * (-len(data) % 4)
    return sum(struct.unpack(f">{len(data) // 4}I", data)) & 0xFFFFFFFF


@dataclass
class TrueType:
    name: str
    data: bytes
    tables: dict[str, tuple[int, int]] = field(default_factory=dict)
    units_per_em: int = 2048
    bbox: tuple[int, int, int, int] = (0, 0, 0, 0)
    ascent: int = 0
    descent: int = 0
    cap_height: int = 0
    italic_angle: float = 0.0
    num_glyphs: int = 0
    advances: list[int] = field(default_factory=list)
    cmap: dict[int, int] = field(default_factory=dict)
    long_loca: bool = False

    def table(self, tag: str) -> bytes:
        off, ln = self.tables[tag]
        return self.data[off:off + ln]

    def gid(self, ch: str) -> int:
        return self.cmap.get(ord(ch), 0)

    def advance(self, ch: str) -> int:
        g = self.gid(ch)
        return self.advances[min(g, len(self.advances) - 1)]

    def width(self, text: str, size: float) -> float:
        """Advance width of `text` at `size` points."""
        return sum(self.advance(c) for c in text) * size / self.units_per_em

    def pdf_width(self, ch: str) -> int:
        return round(self.advance(ch) * 1000 / self.units_per_em)

    def scaled(self, v: int) -> int:
        return round(v * 1000 / self.units_per_em)

    # -- parsing ---------------------------------------------------------------------------------------------------
    @classmethod
    def parse(cls, name: str, data: bytes) -> "TrueType":
        f = cls(name=name, data=data)
        n = _u16(data, 4)
        for i in range(n):
            rec = 12 + 16 * i
            tag = data[rec:rec + 4].decode("latin-1")
            f.tables[tag] = (_u32(data, rec + 8), _u32(data, rec + 12))
        head = f.table("head")
        f.units_per_em = _u16(head, 18)
        f.bbox = (_i16(head, 36), _i16(head, 38), _i16(head, 40), _i16(head, 42))
        f.long_loca = _i16(head, 50) == 1
        hhea = f.table("hhea")
        f.ascent, f.descent = _i16(hhea, 4), _i16(hhea, 6)
        n_hm = _u16(hhea, 34)
        f.num_glyphs = _u16(f.table("maxp"), 4)
        hmtx = f.table("hmtx")
        adv = [_u16(hmtx, 4 * i) for i in range(n_hm)]
        f.advances = adv + [adv[-1]] * (f.num_glyphs - n_hm)
        if "OS/2" in f.tables:
            os2 = f.table("OS/2")
            f.cap_height = _i16(os2, 88) if _u16(os2, 0) >= 2 and len(os2) >= 90 else f.ascent
        else:
            f.cap_height = f.ascent
        post = f.table("post")
        f.italic_angle = _i16(post, 4) + _u16(post, 6) / 65536
        f.cmap = _parse_cmap(f.table("cmap"))
        return f

    # -- glyph data ------------------------------------------------------------------------------------------------
    def _loca(self) -> list[int]:
        loca = self.table("loca")
        if self.long_loca:
            return [_u32(loca, 4 * i) for i in range(self.num_glyphs + 1)]
        return [2 * _u16(loca, 2 * i) for i in range(self.num_glyphs + 1)]

    def subset(self, chars: dict[int, str]) -> bytes:
        """A font file with .notdef plus the glyphs of `chars` (PDF code -> character); cmap (3,1) maps each
        character's Unicode value to its new glyph. Deterministic."""
        loca = self._loca()
        goff = self.tables["glyf"][0]
        def glyph(g: int) -> bytes:
            return self.data[goff + loca[g]:goff + loca[g + 1]]

        keep: list[int] = [0]
        seen = {0}
        todo = sorted({self.gid(c) for c in chars.values()})
        while todo:
            g = todo.pop(0)
            if g in seen:
                continue
            seen.add(g)
            keep.append(g)
            for comp in _components(glyph(g)):
                if comp not in seen:
                    todo.append(comp)
        new_of = {old: new for new, old in enumerate(keep)}
        glyf = bytearray()
        offsets = [0]
        for old in keep:
            gdata = _remap_composite(glyph(old), new_of)
            glyf += gdata + b"\0" * (-len(gdata) % 4)
            offsets.append(len(glyf))
        n = len(keep)
        loca_b = struct.pack(f">{n + 1}I", *offsets)
        hmtx_src = self.table("hmtx")
        n_hm_src = _u16(self.table("hhea"), 34)
        hmtx = bytearray()
        for old in keep:
            lsb_off = 4 * old + 2 if old < n_hm_src else 4 * n_hm_src + 2 * (old - n_hm_src)
            hmtx += struct.pack(">Hh", self.advances[old], _i16(hmtx_src, lsb_off))
        head = bytearray(self.table("head"))
        struct.pack_into(">I", head, 8, 0)           # checkSumAdjustment, set below
        struct.pack_into(">h", head, 50, 1)          # long loca
        struct.pack_into(">II", head, 20, 0, 0)      # created (fixed for determinism)
        struct.pack_into(">II", head, 28, 0, 0)      # modified
        hhea = bytearray(self.table("hhea"))
        struct.pack_into(">H", hhea, 34, n)
        maxp = bytearray(self.table("maxp"))
        struct.pack_into(">H", maxp, 4, n)
        post = bytearray(self.table("post")[:32])
        struct.pack_into(">I", post, 0, 0x00030000)
        uni = sorted({ord(c): new_of[self.gid(c)] for c in chars.values()}.items())
        tables = {"head": bytes(head), "hhea": bytes(hhea), "maxp": bytes(maxp), "hmtx": bytes(hmtx),
                  "loca": loca_b, "glyf": bytes(glyf), "post": bytes(post), "cmap": _cmap4(uni)}
        for tag in ("OS/2", "cvt ", "fpgm", "prep", "name"):
            if tag in self.tables:
                tables[tag] = self.table(tag)
        return _assemble(tables)


def _parse_cmap(cmap: bytes) -> dict[int, int]:
    n = _u16(cmap, 2)
    best = None
    for i in range(n):
        pid, eid, off = _u16(cmap, 4 + 8 * i), _u16(cmap, 6 + 8 * i), _u32(cmap, 8 + 8 * i)
        if (pid, eid) in ((3, 1), (0, 3)) and _u16(cmap, off) == 4:
            best = off
            break
    out: dict[int, int] = {}
    if best is None:
        return out
    o = best
    segx2 = _u16(cmap, o + 6)
    ends = o + 14
    starts = ends + segx2 + 2
    deltas = starts + segx2
    ranges = deltas + segx2
    for i in range(segx2 // 2):
        end, start = _u16(cmap, ends + 2 * i), _u16(cmap, starts + 2 * i)
        delta, ro = _i16(cmap, deltas + 2 * i), _u16(cmap, ranges + 2 * i)
        for c in range(start, end + 1):
            if c == 0xFFFF:
                continue
            if ro == 0:
                g = (c + delta) & 0xFFFF
            else:
                gi = ranges + 2 * i + ro + 2 * (c - start)
                g = _u16(cmap, gi)
                g = (g + delta) & 0xFFFF if g else 0
            if g:
                out[c] = g
    return out


def _components(g: bytes) -> list[int]:
    if len(g) < 10 or _i16(g, 0) >= 0:
        return []
    out, o = [], 10
    while True:
        flags, gi = _u16(g, o), _u16(g, o + 2)
        out.append(gi)
        o += 4 + (4 if flags & 0x1 else 2)
        o += 2 if flags & 0x8 else 4 if flags & 0x40 else 8 if flags & 0x80 else 0
        if not flags & 0x20:
            return out


def _remap_composite(g: bytes, new_of: dict[int, int]) -> bytes:
    if len(g) < 10 or _i16(g, 0) >= 0:
        return g
    b = bytearray(g)
    o = 10
    while True:
        flags = _u16(b, o)
        struct.pack_into(">H", b, o + 2, new_of[_u16(b, o + 2)])
        o += 4 + (4 if flags & 0x1 else 2)
        o += 2 if flags & 0x8 else 4 if flags & 0x40 else 8 if flags & 0x80 else 0
        if not flags & 0x20:
            return bytes(b)


def _cmap4(pairs: list[tuple[int, int]]) -> bytes:
    """Format 4 subtable, one segment per character (plus the 0xFFFF terminator)."""
    segs = [(c, c, (g - c) & 0xFFFF) for c, g in pairs if c < 0xFFFF] + [(0xFFFF, 0xFFFF, 1)]
    n = len(segs)
    search = 1
    while search * 2 <= n:
        search *= 2
    entry = search.bit_length() - 1
    body = struct.pack(">HHHH", 2 * n, 2 * search, entry, 2 * n - 2 * search)
    body += struct.pack(f">{n}H", *(e for _s, e, _d in segs)) + b"\0\0"
    body += struct.pack(f">{n}H", *(s for s, _e, _d in segs))
    body += struct.pack(f">{n}H", *(d for _s, _e, d in segs))
    body += struct.pack(f">{n}H", *([0] * n))
    sub = struct.pack(">HHH", 4, 6 + len(body), 0) + body
    return struct.pack(">HHHHI", 0, 1, 3, 1, 12) + sub


def _assemble(tables: dict[str, bytes]) -> bytes:
    tags = sorted(tables)
    n = len(tags)
    search = 1
    while search * 2 <= n:
        search *= 2
    header = struct.pack(">IHHHH", 0x00010000, n, 16 * search, search.bit_length() - 1, 16 * n - 16 * search)
    offset = 12 + 16 * n
    dirs, blobs = b"", b""
    for tag in tags:
        data = tables[tag]
        dirs += struct.pack(">4sIII", tag.encode("latin-1"), _checksum(data), offset, len(data))
        padded = data + b"\0" * (-len(data) % 4)
        blobs += padded
        offset += len(padded)
    font = bytearray(header + dirs + blobs)
    adj = (0xB1B0AFBA - _checksum(bytes(font))) & 0xFFFFFFFF
    head_off = 12 + 16 * n
    for tag in tags:
        if tag == "head":
            break
        head_off += len(tables[tag]) + (-len(tables[tag]) % 4)
    struct.pack_into(">I", font, head_off + 8, adj)
    return bytes(font)


@lru_cache(maxsize=4)
def font(style: str = "regular") -> TrueType:
    name = FONTS[style]
    return TrueType.parse(name.removesuffix(".ttf"), (FONT_DIR / name).read_bytes())
