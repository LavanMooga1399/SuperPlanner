"""ZPL II output of label templates (M10 7.3): `^BXN` GS1 DataMatrix with `_1` FNC1 and `^BC` GS1-128 with
`>;>8` (start in subset C + FNC1). Text uses `^CI28` (UTF-8) with `^FH` hex escapes. Symbol paths are not sent
(printers get text tokens and barcodes; graphic symbols are pre-printed or added as stored graphics)."""
from __future__ import annotations

from typing import Any

from . import barcode as B
from .labels import _texts, symbol

ORIENT = {0: "N", 90: "R", 180: "I", 270: "B"}


def dots(mm: float, dpi: int) -> int:
    return max(0, round(mm * dpi / 25.4))


def fh(text: str) -> str:
    """`^FH\\` field data: `^`, `~`, `\\` and non-ASCII as `\\hh` UTF-8 bytes."""
    out = []
    for ch in text:
        if ch in "^~\\" or ord(ch) > 126 or ord(ch) < 32:
            out.append("".join(f"\\{b:02X}" for b in ch.encode("utf-8")))
        else:
            out.append(ch)
    return "".join(out)


def bc_data(element_string: str, gs1: bool = True) -> str:
    """Code 128 invocation codes from the encoder's symbol values: `>;` start C, `>:` start B, `>8` FNC1,
    `>5` / `>6` switch to C / B; `>` itself is `><`."""
    vals = B.code128_values(element_string, gs1)[:-2]       # without check + stop (the printer adds them)
    out, cset = [], None
    for v in vals:
        if v == B.START_C:
            out.append(">;")
            cset = "C"
        elif v == B.START_B:
            out.append(">:")
            cset = "B"
        elif v == B.FNC1:
            out.append(">8")
        elif v == B.CODE_C:
            out.append(">5")
            cset = "C"
        elif v == B.CODE_B:
            out.append(">6")
            cset = "B"
        elif cset == "C":
            out.append(f"{v:02d}")
        else:
            ch = chr(v + 32)
            out.append("><" if ch == ">" else ch)
    return "".join(out)


def strip_bc(data: str) -> str:
    """Inverse of `bc_data` for tests: the element string (FNC1 after the first -> GS)."""
    out, i, first = [], 0, True
    while i < len(data):
        if data[i] == ">" and i + 1 < len(data):
            code = data[i + 1]
            if code == "8":
                if not first:
                    out.append(B.GS)
                first = False
            elif code == "<":
                out.append(">")
            i += 2
            continue
        out.append(data[i])
        i += 1
    return "".join(out)


def label(t: dict[str, Any], data: dict[str, Any], dpi: int, copies: int = 1) -> str:
    langs = list(t.get("languages") or ["en"])
    z = ["^XA", "^CI28", f"^PW{dots(t['width_mm'], dpi)}", f"^LL{dots(t['height_mm'], dpi)}", "^LH0,0"]
    for el in t.get("elements") or []:
        x, y = dots(el["x_mm"], dpi), dots(el["y_mm"], dpi)
        o = ORIENT.get(el.get("rotation", 0), "N")
        k = el["kind"]
        if k in ("text", "field"):
            h = max(10, round(el.get("font_pt", 8) * dpi / 72))
            z.append(f"^FO{x},{y}^A0{o},{h},{h}^FH\\^FD{fh(_texts(el, data, langs))}^FS")
        elif k == "box":
            z.append(f"^FO{x},{y}^GB{dots(el['w_mm'], dpi)},{dots(el['h_mm'], dpi)},{max(1, dots(0.3, dpi))}^FS")
        elif k == "line":
            w, h = dots(el["w_mm"], dpi), dots(el["h_mm"], dpi)
            z.append(f"^FO{x},{y}^GB{max(w, 1)},{max(h, 1)},{max(1, min(max(w, 1), max(h, 1)))}^FS")
        elif k == "barcode":
            _m, linear, es, _h = symbol(el, data)
            mod = max(1, dots(el["barcode"].get("module_mm", 0.5), dpi))
            sym = el["barcode"].get("symbology")
            if sym == "gs1_datamatrix":
                z.append(f"^FO{x},{y}^BX{o},{mod},200,,,,_^FD_1{es.replace(B.GS, '_1')}^FS")
            else:
                hd = dots(el.get("h_mm") or 10, dpi)
                hri = "Y" if el["barcode"].get("hri") else "N"
                z.append(f"^FO{x},{y}^BY{mod}^BC{o},{hd},{hri},N,N^FD{bc_data(es, sym == 'gs1_128')}^FS")
    if copies > 1:
        z.append(f"^PQ{copies},0,1,Y")
    z.append("^XZ")
    return "\n".join(z) + "\n"


def job(t: dict[str, Any], labels: list[tuple[dict[str, Any], int]], dpi: int) -> str:
    """[(data, copies)] -> one format per distinct data (serials: one each)."""
    return "".join(label(t, d, dpi, n) for d, n in labels)
