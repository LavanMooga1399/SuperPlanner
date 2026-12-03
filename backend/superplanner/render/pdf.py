"""Deterministic PDF/A-2b writer (M10 5): layout of `render.doc` blocks, subset TrueType (WinAnsi), Flate.

Same `Document` -> byte-identical file: no wall-clock time (CreationDate = record time), `/ID` from the content
hash, sorted resources and a fixed object order. Characters outside WinAnsi (or without a glyph) print as `?`
and add the warning `RENDER_GLYPH_MISSING`.
"""
from __future__ import annotations

import hashlib
import zlib
from dataclasses import dataclass, field
from typing import Any

from . import doc as D
from .pdfa import OUTPUT_CONDITION, pdf_date, srgb_icc, xmp
from .ttf_subset import TrueType, font

PRODUCER = "SuperPlanner sp-pdf/1"
MM = 72 / 25.4
PAPER = {"letter": (612.0, 792.0), "a4": (595.276, 841.89)}
MARGIN = 18 * MM
HEADER_H = 34.0
FOOTER_H = 26.0
UNDEFINED_CP1252 = {0x81, 0x8D, 0x8F, 0x90, 0x9D}
GLYPH_MISSING = "RENDER_GLYPH_MISSING"


def _num(v: float) -> str:
    s = f"{v:.2f}".rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


@dataclass
class _Face:
    key: str                 # F1 / F2
    style: str
    tt: TrueType
    used: dict[int, str] = field(default_factory=dict)


class _Fonts:
    def __init__(self) -> None:
        self.faces = {"regular": _Face("F1", "regular", font("regular")),
                      "bold": _Face("F2", "bold", font("bold"))}
        self.missing: set[str] = set()

    def clean(self, text: str, bold: bool = False) -> str:
        """Text as printed: unsupported characters replaced by `?` (recorded once per character)."""
        tt = self.faces["bold" if bold else "regular"].tt
        out = []
        for ch in text:
            if ch in "\t\n\r":
                ch = " "
            try:
                b = ch.encode("cp1252")
                ok = len(b) == 1 and b[0] >= 0x20 and b[0] not in UNDEFINED_CP1252 and (ch == " " or tt.gid(ch))
            except UnicodeEncodeError:
                ok = False
            if not ok:
                if ord(ch) >= 0x20:
                    self.missing.add(ch)
                ch = "?"
            out.append(ch)
        return "".join(out)

    def show(self, text: str, bold: bool) -> bytes:
        face = self.faces["bold" if bold else "regular"]
        raw = text.encode("cp1252")
        for ch, b in zip(text, raw):
            face.used[b] = ch
        out = bytearray(b"(")
        for b in raw:
            if b in (0x28, 0x29, 0x5C):
                out += b"\\" + bytes([b])
            elif b < 0x20 or b > 0x7E:
                out += f"\\{b:03o}".encode()
            else:
                out.append(b)
        return bytes(out + b")")

    def width(self, text: str, size: float, bold: bool = False) -> float:
        return self.faces["bold" if bold else "regular"].tt.width(text, size)


class _Layout:
    def __init__(self, d: D.Document) -> None:
        self.d = d
        self.w, self.h = PAPER[d.paper]
        self.fonts = _Fonts()
        self.pages: list[list[bytes]] = []
        self.left = MARGIN
        self.right = self.w - MARGIN
        self.top = self.h - MARGIN - HEADER_H
        self.bottom = MARGIN + FOOTER_H
        self.y = 0.0
        self.new_page()

    # -- primitives ------------------------------------------------------------------------------------------------
    @property
    def ops(self) -> list[bytes]:
        return self.pages[-1]

    def new_page(self) -> None:
        self.pages.append([])
        self.y = self.top

    def ensure(self, height: float) -> None:
        if self.y - height < self.bottom and self.y < self.top:
            self.new_page()

    def text(self, x: float, y: float, s: str, size: float, bold: bool = False) -> None:
        s = self.fonts.clean(s, bold)
        if not s:
            return
        key = "F2" if bold else "F1"
        self.ops.append(b"BT /" + key.encode() + f" {_num(size)} Tf {_num(x)} {_num(y)} Td ".encode()
                        + self.fonts.show(s, bold) + b" Tj ET")

    def rect(self, x: float, y: float, w: float, h: float, fill: float | None = None, stroke: bool = True) -> None:
        r = f"{_num(x)} {_num(y)} {_num(w)} {_num(h)} re"
        if fill is not None:
            g = _num(fill)
            self.ops.append(f"{g} {g} {g} rg {r} f 0 0 0 rg".encode())
        if stroke:
            self.ops.append(f"0.3 w {r} S".encode())

    def hline(self, y: float, x0: float | None = None, x1: float | None = None, w: float = 0.5) -> None:
        self.ops.append(f"{_num(w)} w {_num(x0 or self.left)} {_num(y)} m {_num(x1 or self.right)} {_num(y)} l S"
                        .encode())

    def wrap(self, text: str, width: float, size: float, bold: bool = False) -> list[str]:
        text = self.fonts.clean(str(text), bold)
        lines: list[str] = []
        for para in text.split("\n") if "\n" in text else [text]:
            cur = ""
            for word in para.split(" "):
                cand = f"{cur} {word}" if cur else word
                if self.fonts.width(cand, size, bold) <= width:
                    cur = cand
                    continue
                if cur:
                    lines.append(cur)
                cur = ""
                while self.fonts.width(word, size, bold) > width and len(word) > 1:
                    k = len(word)
                    while k > 1 and self.fonts.width(word[:k], size, bold) > width:
                        k -= 1
                    lines.append(word[:k])
                    word = word[k:]
                cur = word
            lines.append(cur)
        return lines or [""]

    # -- blocks ----------------------------------------------------------------------------------------------------
    def block(self, b: D.Block) -> None:
        tw = self.right - self.left
        if isinstance(b, D.PageBreak):
            if self.y < self.top:
                self.new_page()
        elif isinstance(b, D.Spacer):
            self.y -= b.mm * MM
        elif isinstance(b, D.Heading):
            size = {1: 13.0, 2: 11.0}.get(b.level, 9.5)
            self.ensure(size * 3)
            self.y -= size * 0.6
            for line in self.wrap(b.text, tw, size, True):
                self.y -= size * 1.2
                self.text(self.left, self.y, line, size, True)
            if b.level == 1:
                self.hline(self.y - 3, w=0.4)
            self.y -= size * 0.5
        elif isinstance(b, (D.Para, D.Signature)):
            size = b.size if isinstance(b, D.Para) else 8.5
            bold = b.bold if isinstance(b, D.Para) else False
            for line in self.wrap(b.text, tw, size, bold):
                self.ensure(size * 1.3)
                self.y -= size * 1.3
                self.text(self.left, self.y, line, size, bold)
            self.y -= size * 0.4
        elif isinstance(b, D.KeyValues):
            self.table(D.Table(columns=[], rows=[[k, v] for k, v in b.rows],
                               widths=[b.label_width, 1 - b.label_width], size=8.5), label_col=True)
        elif isinstance(b, D.Table):
            self.table(b)
        elif isinstance(b, D.Modules):
            self.modules(b)

    def table(self, t: D.Table, label_col: bool = False) -> None:
        tw = self.right - self.left
        ncol = len(t.columns) or (len(t.rows[0]) if t.rows else 1)
        fr = t.widths or [1 / ncol] * ncol
        tot = sum(fr) or 1
        widths = [tw * f / tot for f in fr]
        pad, lh = 2.0, t.size * 1.25

        def draw_row(cells: list[list[str]], bold_cols: set[int], shade: float | None) -> None:
            n = max(len(c) for c in cells)
            h = n * lh + 2 * pad
            x = self.left
            for i, lines in enumerate(cells):
                self.rect(x, self.y - h, widths[i], h, fill=shade)
                yy = self.y - pad
                for line in lines:
                    yy -= lh
                    self.text(x + pad, yy + lh * 0.22, line, t.size, i in bold_cols)
                x += widths[i]
            self.y -= h

        def header() -> None:
            if t.columns:
                cells = [self.wrap(c, w - 2 * pad, t.size, True) for c, w in zip(t.columns, widths)]
                self.ensure(max(len(c) for c in cells) * lh + 2 * pad + lh + 2 * pad)
                draw_row(cells, set(range(ncol)), 0.9)

        header()
        for row in t.rows:
            row = (list(row) + [""] * ncol)[:ncol]
            cells = [self.wrap("" if v is None else str(v), w - 2 * pad, t.size, label_col and i == 0)
                     for i, (v, w) in enumerate(zip(row, widths))]
            bold = {0} if label_col else set()
            while True:
                avail = int((self.y - self.bottom - 2 * pad) // lh)
                need = max(len(c) for c in cells)
                at_top = self.y >= self.top - 2 * lh - 4 * pad
                if need <= avail or (at_top and avail < 1):
                    draw_row(cells, bold, None)
                    break
                if avail >= 2 or (at_top and avail >= 1):                 # row splitting
                    draw_row([c[:avail] for c in cells], bold, None)
                    cells = [c[avail:] or [""] for c in cells]
                self.new_page()
                header()
        self.y -= 4

    def modules(self, m: D.Modules) -> None:
        mod = m.module_mm * MM
        rows = len(m.matrix)
        h_row = (m.height_mm * MM) if (m.height_mm and rows == 1) else mod
        total_h = h_row * rows + (10 if m.hri else 0)
        self.ensure(total_h + 4)
        x0 = self.left + m.quiet * mod
        top = self.y - 2
        ops = ["0 0 0 rg"]
        for r, line in enumerate(m.matrix):
            y = top - (r + 1) * h_row
            c = 0
            while c < len(line):
                if line[c]:
                    s = c
                    while c < len(line) and line[c]:
                        c += 1
                    ops.append(f"{_num(x0 + s * mod)} {_num(y)} {_num((c - s) * mod)} {_num(h_row)} re")
                else:
                    c += 1
        ops.append("f")
        self.ops.append(" ".join(ops).encode())
        self.y = top - rows * h_row
        if m.hri:
            self.y -= 9
            self.text(x0, self.y, m.hri, 8)
        self.y -= 4

    # -- page furniture --------------------------------------------------------------------------------------------
    def furniture(self) -> None:
        d = self.d
        n = len(self.pages)
        ident = d.number + (f" v{d.version}" if d.version is not None else "")
        for i, page in enumerate(self.pages, start=1):
            saved = self.pages
            self.pages = [page]
            yt = self.h - MARGIN
            self.text(self.left, yt - 8, d.plant, 8)
            self.text(self.right - self.fonts.width(self.fonts.clean(ident), 8), yt - 8, ident, 8)
            self.text(self.left, yt - 24, d.title, 12, True)
            self.hline(yt - HEADER_H + 4, w=0.6)
            yb = MARGIN + FOOTER_H - 6
            self.hline(yb, w=0.4)
            left = f"Page {i} of {n}"
            mid = f"sha256 {d.content_sha256[:12]}"
            right = f"Generated {d.generated_at_local}"
            self.text(self.left, yb - 10, left, 7)
            self.text((self.left + self.right - self.fonts.width(mid, 7)) / 2, yb - 10, mid, 7)
            self.text(self.right - self.fonts.width(self.fonts.clean(right), 7), yb - 10, right, 7)
            self.text(self.left, yb - 19, d.footer_note, 6.5)
            self.pages = saved


class _Writer:
    def __init__(self) -> None:
        self.objs: list[bytes] = []

    def reserve(self) -> int:
        self.objs.append(b"")
        return len(self.objs)

    def set(self, n: int, body: bytes) -> None:
        self.objs[n - 1] = body

    def add(self, body: bytes) -> int:
        n = self.reserve()
        self.set(n, body)
        return n

    def stream(self, dict_body: str, data: bytes, compress: bool = True, extra: str = "") -> int:
        if compress:
            data = zlib.compress(data, 9)
            dict_body += " /Filter /FlateDecode"
        return self.add(f"<< {dict_body}{extra} /Length {len(data)} >>\nstream\n".encode() + data
                        + b"\nendstream")

    def output(self, root: int, info: int, file_id: str) -> bytes:
        out = bytearray(b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n")
        offsets = []
        for i, body in enumerate(self.objs, start=1):
            offsets.append(len(out))
            out += f"{i} 0 obj\n".encode() + body + b"\nendobj\n"
        xref = len(out)
        out += f"xref\n0 {len(self.objs) + 1}\n0000000000 65535 f \n".encode()
        for o in offsets:
            out += f"{o:010d} 00000 n \n".encode()
        out += (f"trailer\n<< /Size {len(self.objs) + 1} /Root {root} 0 R /Info {info} 0 R "
                f"/ID [<{file_id}> <{file_id}>] >>\nstartxref\n{xref}\n%%EOF\n").encode()
        return bytes(out)


def _pdf_text(s: str) -> str:
    try:
        b = s.encode("ascii")
        if all(0x20 <= c < 0x7F for c in b):
            return "(" + s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)") + ")"
    except UnicodeEncodeError:
        pass
    return "<FEFF" + s.encode("utf-16-be").hex().upper() + ">"


def _tag(face: _Face) -> str:
    h = hashlib.sha256(face.style.encode() + bytes(sorted(face.used))).digest()
    return "".join(chr(65 + b % 26) for b in h[:6])


def render(d: D.Document) -> tuple[bytes, list[dict[str, str]]]:
    """(pdf bytes, warnings)."""
    lay = _Layout(d)
    for b in d.blocks:
        lay.block(b)
    lay.furniture()
    return _emit(lay.pages, lay.fonts, lay.w, lay.h, d.title, d.created_at, d.content_sha256)


def _emit(pages: list[list[bytes]], fonts_: "_Fonts", pw: float, ph: float, title: str, created_at: Any,
          content_sha256: str) -> tuple[bytes, list[dict[str, str]]]:
    class _L:
        pass

    lay = _L()
    lay.pages, lay.fonts, lay.w, lay.h = pages, fonts_, pw, ph
    d = _L()
    d.title, d.created_at, d.content_sha256 = title, created_at, content_sha256
    w = _Writer()
    catalog, pages_n = w.reserve(), w.reserve()
    meta = w.stream("/Type /Metadata /Subtype /XML",
                    xmp(title=d.title, producer=PRODUCER, created=d.created_at, doc_id=d.content_sha256),
                    compress=False)
    icc = w.stream("/N 3", srgb_icc())
    intent = w.add(f"<< /Type /OutputIntent /S /GTS_PDFA1 /OutputConditionIdentifier ({OUTPUT_CONDITION}) "
                   f"/Info ({OUTPUT_CONDITION}) /DestOutputProfile {icc} 0 R >>".encode())
    font_refs: dict[str, int] = {}
    for face in lay.fonts.faces.values():
        if not face.used:
            continue
        tt = face.tt
        sub = tt.subset(face.used)
        ff = w.stream("", sub, extra=f" /Length1 {len(sub)}")
        name = f"{_tag(face)}+{tt.name}"
        bb = " ".join(str(tt.scaled(v)) for v in tt.bbox)
        fd = w.add((f"<< /Type /FontDescriptor /FontName /{name} /Flags 32 /FontBBox [{bb}] "
                    f"/ItalicAngle {_num(tt.italic_angle)} /Ascent {tt.scaled(tt.ascent)} "
                    f"/Descent {tt.scaled(tt.descent)} /CapHeight {tt.scaled(tt.cap_height)} "
                    f"/StemV {140 if face.style == 'bold' else 80} /FontFile2 {ff} 0 R >>").encode())
        first, last = min(face.used), max(face.used)
        widths = " ".join(str(tt.pdf_width(face.used[c])) if c in face.used else "0"
                          for c in range(first, last + 1))
        font_refs[face.key] = w.add((f"<< /Type /Font /Subtype /TrueType /BaseFont /{name} /FirstChar {first} "
                                     f"/LastChar {last} /Widths [{widths}] /FontDescriptor {fd} 0 R "
                                     f"/Encoding /WinAnsiEncoding >>").encode())
    fonts = " ".join(f"/{k} {v} 0 R" for k, v in sorted(font_refs.items()))
    kids = []
    for ops in lay.pages:
        content = w.stream("", b"\n".join(ops))
        kids.append(w.add((f"<< /Type /Page /Parent {pages_n} 0 R /MediaBox [0 0 {_num(lay.w)} {_num(lay.h)}] "
                           f"/Resources << /Font << {fonts} >> >> /Contents {content} 0 R >>").encode()))
    w.set(pages_n, f"<< /Type /Pages /Kids [{' '.join(f'{k} 0 R' for k in kids)}] /Count {len(kids)} >>".encode())
    w.set(catalog, (f"<< /Type /Catalog /Pages {pages_n} 0 R /Metadata {meta} 0 R /OutputIntents [{intent} 0 R] "
                    f"/Lang (en) >>").encode())
    date = pdf_date(d.created_at)
    info = w.add((f"<< /Title {_pdf_text(d.title)} /Producer ({PRODUCER}) /Creator ({PRODUCER}) "
                  f"/CreationDate ({date}) /ModDate ({date}) >>").encode())
    data = w.output(catalog, info, (d.content_sha256 + "0" * 32)[:32].upper())
    warnings = [{"code": GLYPH_MISSING, "chars": "".join(sorted(lay.fonts.missing)),
                 "message": f"{len(lay.fonts.missing)} character(s) printed as '?'"}] if lay.fonts.missing else []
    return data, warnings


class Canvas:
    """Free placement (labels): coordinates in points from the top-left corner of each page."""

    def __init__(self, width_pt: float, height_pt: float) -> None:
        self.w, self.h = width_pt, height_pt
        self.fonts = _Fonts()
        self.pages: list[list[bytes]] = []

    def page(self) -> None:
        self.pages.append([])

    def _rot(self, x: float, y: float, rotation: int) -> bytes:
        """q + cm placing the local origin at (x, y-from-top), rotated clockwise by `rotation` degrees."""
        import math

        a = -math.radians(rotation)
        c, s_ = round(math.cos(a), 6), round(math.sin(a), 6)
        return f"q {_num(c)} {_num(s_)} {_num(-s_)} {_num(c)} {_num(x)} {_num(self.h - y)} cm".encode()

    def text(self, x: float, y: float, text: str, size: float, bold: bool = False, rotation: int = 0) -> None:
        t = self.fonts.clean(text, bold)
        if not t:
            return
        key = b"F2" if bold else b"F1"
        self.pages[-1].append(self._rot(x, y, rotation) + b" BT /" + key + f" {_num(size)} Tf 0 {_num(-size)} Td "
                              .encode() + self.fonts.show(t, bold) + b" Tj ET Q")

    def rect(self, x: float, y: float, w: float, h: float, line: float = 0.5, fill: bool = False,
             rotation: int = 0) -> None:
        op = "f" if fill else f"{_num(line)} w S"
        self.pages[-1].append(self._rot(x, y, rotation) + f" 0 {_num(-h)} {_num(w)} {_num(h)} re {op} Q".encode())

    def modules(self, x: float, y: float, module: float, matrix: list[list[int]], row_h: float | None = None,
                rotation: int = 0) -> None:
        rh = row_h or module
        ops = [self._rot(x, y, rotation).decode()]
        for r, line in enumerate(matrix):
            c = 0
            while c < len(line):
                if line[c]:
                    s0 = c
                    while c < len(line) and line[c]:
                        c += 1
                    ops.append(f"{_num(s0 * module)} {_num(-(r + 1) * rh)} {_num((c - s0) * module)} {_num(rh)} re")
                else:
                    c += 1
        ops.append("f Q")
        self.pages[-1].append(" ".join(ops).encode())

    def path(self, x: float, y: float, scale: float, d: str, rotation: int = 0) -> bool:
        """SVG path data (M L H V C Z, absolute and relative) filled; False when other commands occur."""
        import re

        toks = re.findall(r"[MmLlHhVvCcZz]|-?\d*\.?\d+(?:[eE][-+]?\d+)?", d)
        if re.search(r"[AaSsQqTt]", d):
            return False
        ops = [self._rot(x, y, rotation).decode()]
        cx = cy = sx = sy = 0.0
        cmd, i = "M", 0

        def num() -> float:
            nonlocal i
            v = float(toks[i])
            i += 1
            return v

        def pt(px: float, py: float) -> str:
            return f"{_num(px * scale)} {_num(-py * scale)}"

        while i < len(toks):
            if re.fullmatch(r"[A-Za-z]", toks[i]):
                cmd = toks[i]
                i += 1
                if cmd in "Zz":
                    ops.append("h")
                    cx, cy = sx, sy
                continue
            rel = cmd.islower()
            k = cmd.upper()
            if k in "ML":
                nx, ny = num(), num()
                if rel:
                    nx, ny = cx + nx, cy + ny
                ops.append(f"{pt(nx, ny)} {'m' if k == 'M' else 'l'}")
                cx, cy = nx, ny
                if k == "M":
                    sx, sy = cx, cy
                    cmd = "l" if rel else "L"
            elif k in "HV":
                v = num()
                if k == "H":
                    cx = cx + v if rel else v
                else:
                    cy = cy + v if rel else v
                ops.append(f"{pt(cx, cy)} l")
            elif k == "C":
                p = [num() for _ in range(6)]
                if rel:
                    p = [p[j] + (cx if j % 2 == 0 else cy) for j in range(6)]
                ops.append(f"{pt(p[0], p[1])} {pt(p[2], p[3])} {pt(p[4], p[5])} c")
                cx, cy = p[4], p[5]
            else:
                i += 1
        ops.append("f Q")
        self.pages[-1].append(" ".join(ops).encode())
        return True

    def output(self, title: str, created_at: Any, content_sha256: str) -> tuple[bytes, list[dict[str, str]]]:
        if not self.pages:
            self.page()
        return _emit(self.pages, self.fonts, self.w, self.h, title, created_at, content_sha256)


def text_of(pdf: bytes) -> str:
    """The shown text of a PDF written here (tests / manifestation check): decompressed `(...) Tj` strings."""
    import re

    out = []
    for m in re.finditer(rb"/Filter /FlateDecode[^>]*>>\nstream\n", pdf):
        start = m.end()
        end = pdf.index(b"\nendstream", start)
        try:
            raw = zlib.decompress(pdf[start:end])
        except zlib.error:
            continue
        for t in re.finditer(rb"\(((?:\\.|[^\\)])*)\) Tj", raw):
            s = re.sub(rb"\\([0-7]{3})", lambda x: bytes([int(x.group(1), 8)]), t.group(1))
            s = re.sub(rb"\\(.)", rb"\1", s)
            out.append(s.decode("cp1252"))
    return "\n".join(out)
