"""Label templates (M10 7.2): field resolution, validation, SVG preview and PDF output. Pure functions.

Data of a label is a flat dict keyed by field path (`item.name`, `udi.gtin`, `lot.number`, `lot.expiry`, ...).
Coordinates are millimetres from the top-left corner.
"""
from __future__ import annotations

from datetime import date
from typing import Any
from xml.sax.saxutils import escape

from ..api.errors import ApiError
from . import barcode as B
from . import gs1

MM_PT = 72 / 25.4
SYMBOL_TEXT = {"sterile_eo": "STERILE EO", "sterile_r": "STERILE R", "single_use": "Do not re-use",
               "rx_only": "Rx only", "latex_free": "Not made with natural rubber latex", "md": "MD",
               "do_not_resterilize": "Do not resterilize", "keep_dry": "Keep dry"}
SYMBOL_TEXT_FR = {"single_use": "Ne pas réutiliser", "do_not_resterilize": "Ne pas restériliser",
                  "keep_dry": "Garder au sec", "latex_free": "Non fabriqué avec du latex de caoutchouc naturel",
                  "rx_only": "Sur ordonnance seulement"}
SAMPLE = {"item.name": "Sample device", "item.part_number": "PN-0001", "item.description": "Sample description",
          "udi.gtin": "09521234500018", "udi.brand": "Brand", "udi.catalog_no": "CAT-1", "udi.qty_per_package": "1",
          "lot.number": "LOT0001", "lot.expiry": "2029-12-31", "lot.mfg_date": "2026-12-01", "serial": "SN0001",
          "plant.name": "Plant", "plant.address": "1 Example Street"}


def field_value(field: str, data: dict[str, Any], lang: str | None = None) -> str:
    if field.startswith("symbols."):
        k = field.split(".", 1)[1]
        if lang == "fr" and k in SYMBOL_TEXT_FR:
            return SYMBOL_TEXT_FR[k]
        return SYMBOL_TEXT.get(k, k.replace("_", " ").upper())
    if field == "udi.hri":
        return str(data.get("udi.hri") or "")
    v = data.get(field)
    return "" if v is None else str(v)


def ai_values(data: dict[str, Any], ais: list[str], *, expiry_required: bool = False) -> dict[str, str]:
    def d(k: str) -> date | None:
        v = data.get(k)
        return date.fromisoformat(v) if isinstance(v, str) and v else v if isinstance(v, date) else None

    return gs1.values(gtin=str(data.get("udi.gtin") or ""), lot=data.get("lot.number") or None,
                      serial=data.get("serial") or None, expiry=d("lot.expiry"), mfg_date=d("lot.mfg_date"),
                      ais=ais, expiry_required=expiry_required and "17" in ais)


def symbol(el: dict[str, Any], data: dict[str, Any]) -> tuple[list[list[int]], bool, str, str]:
    """(matrix, linear, element string, hri) of a barcode element."""
    spec = el["barcode"]
    vals = ai_values(data, list(spec.get("ais") or ["01"]), expiry_required=bool(data.get("_expiry_required")))
    es, h = gs1.element_string(vals), gs1.hri(vals)
    sym = spec.get("symbology")
    if sym == "gs1_datamatrix":
        return B.datamatrix(es), False, es, h
    if sym == "gs1_128":
        return [B.code128_modules(es)], True, es, h
    plain = es.replace(B.GS, "")
    return [B.code128_modules(plain, gs1=False)], True, plain, plain


def _extent(el: dict[str, Any], data: dict[str, Any]) -> tuple[float, float]:
    if el["kind"] == "barcode":
        try:
            m, linear, _es, _h = symbol(el, {**SAMPLE, **data})
        except (ApiError, ValueError):
            return el.get("w_mm") or 0, el.get("h_mm") or 0
        mod = el["barcode"].get("module_mm", 0.5)
        w = len(m[0]) * mod
        h = (el.get("h_mm") or 10) if linear else len(m) * mod
        return w, h + (3 if el["barcode"].get("hri") and linear else 0)
    return el.get("w_mm") or 0, el.get("h_mm") or 0


def validate(t: dict[str, Any], dpi: int | None = None) -> list[dict[str, Any]]:
    """422 `LBL_MODULE_TOO_SMALL` when a barcode module is below the printer dot; returns findings (elements
    outside the label with sample data)."""
    dot = 25.4 / (dpi or t.get("dpi") or 300)
    issues: list[dict[str, Any]] = []
    for i, el in enumerate(t.get("elements") or []):
        if el["kind"] == "barcode" and el["barcode"].get("module_mm", 0.5) + 1e-9 < dot:
            raise ApiError(422, "LBL_MODULE_TOO_SMALL", f"Element {i + 1}: the barcode module "
                           f"({el['barcode']['module_mm']} mm) is smaller than one printer dot ({dot:.3f} mm).",
                           {"element": i, "module_mm": el["barcode"]["module_mm"], "dot_mm": round(dot, 4)})
        w, h = _extent(el, {})
        if el["rotation"] in (90, 270):
            w, h = h, w
        if el["x_mm"] + w > t["width_mm"] + 1e-6 or el["y_mm"] + h > t["height_mm"] + 1e-6:
            issues.append({"code": "LBL_ELEMENT_OUTSIDE", "element": i,
                           "message": f"Element {i + 1} extends beyond the label with sample data."})
    return issues


def _texts(el: dict[str, Any], data: dict[str, Any], langs: list[str]) -> str:
    if el["kind"] == "text":
        return el.get("text") or ""
    return field_value(el["field"], data, el.get("lang"))


def svg(t: dict[str, Any], data: dict[str, Any], *, specimen: bool = True, lang: str | None = None) -> str:
    """Server-side SVG preview (mm units); watermark "SPECIMEN"."""
    W, H = t["width_mm"], t["height_mm"]
    langs = list(t.get("languages") or ["en"])
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}mm" height="{H}mm" viewBox="0 0 {W} {H}">',
           f'<rect x="0" y="0" width="{W}" height="{H}" fill="#fff" stroke="#999" stroke-width="0.2"/>']
    for i, el in enumerate(t.get("elements") or []):
        if lang and el.get("lang") and el["lang"] != lang:
            continue
        x, y, rot = el["x_mm"], el["y_mm"], el.get("rotation", 0)
        tr = f' transform="rotate({rot} {x} {y})"' if rot else ""
        k = el["kind"]
        g = f'<g data-el="{i}"{tr}>'
        if k in ("text", "field"):
            fs = el.get("font_pt", 8) / MM_PT
            wt = ' font-weight="bold"' if el.get("bold") else ""
            out.append(f'{g}<text x="{x}" y="{y + fs:.3f}" font-family="DejaVu Sans, sans-serif" '
                       f'font-size="{fs:.3f}"{wt}>{escape(_texts(el, data, langs))}</text></g>')
        elif k == "box":
            out.append(f'{g}<rect x="{x}" y="{y}" width="{el["w_mm"]}" height="{el["h_mm"]}" fill="none" '
                       f'stroke="#000" stroke-width="0.3"/></g>')
        elif k == "line":
            out.append(f'{g}<line x1="{x}" y1="{y}" x2="{x + el["w_mm"]}" y2="{y + el["h_mm"]}" stroke="#000" '
                       f'stroke-width="0.3"/></g>')
        elif k == "symbol":
            sc = (el.get("w_mm") or 10) / 100
            out.append(f'{g}<path transform="translate({x} {y}) scale({sc})" d="{escape(el["path"])}"/></g>')
        elif k == "barcode":
            try:
                m, linear, _es, h = symbol(el, data)
            except ApiError as exc:
                out.append(f'{g}<text x="{x}" y="{y + 3}" font-size="2.5" fill="#c00">'
                           f'{escape(exc.code)}</text></g>')
                continue
            mod = el["barcode"].get("module_mm", 0.5)
            rh = (el.get("h_mm") or 10) if linear else mod
            rects = []
            for r, line in enumerate(m):
                c = 0
                while c < len(line):
                    if line[c]:
                        s0 = c
                        while c < len(line) and line[c]:
                            c += 1
                        rects.append(f'<rect x="{x + s0 * mod:.3f}" y="{y + r * rh:.3f}" '
                                     f'width="{(c - s0) * mod:.3f}" height="{rh:.3f}"/>')
                    else:
                        c += 1
            out.append(g + "".join(rects))
            if el["barcode"].get("hri") and linear:
                out.append(f'<text x="{x}" y="{y + rh + 2.6:.3f}" font-size="2.2" '
                           f'font-family="DejaVu Sans, sans-serif">{escape(h)}</text>')
            out.append("</g>")
    if specimen:
        out.append(f'<text x="{W / 2}" y="{H / 2}" text-anchor="middle" font-size="{min(W, H) / 5:.2f}" '
                   f'fill="#d00" fill-opacity="0.25" transform="rotate(-20 {W / 2} {H / 2})" '
                   f'font-family="DejaVu Sans, sans-serif">SPECIMEN</text>')
    out.append("</svg>")
    return "".join(out)


def pdf(t: dict[str, Any], labels: list[dict[str, Any]], *, title: str, created_at: Any, content_sha256: str
        ) -> tuple[bytes, list[dict[str, str]]]:
    """One page per label (`labels` = resolved data dicts), page size = label size."""
    from ..render.pdf import Canvas

    cv = Canvas(t["width_mm"] * MM_PT, t["height_mm"] * MM_PT)
    langs = list(t.get("languages") or ["en"])
    warnings: list[dict[str, str]] = []
    for data in labels:
        cv.page()
        for el in t.get("elements") or []:
            x, y, rot, k = el["x_mm"] * MM_PT, el["y_mm"] * MM_PT, el.get("rotation", 0), el["kind"]
            if k in ("text", "field"):
                cv.text(x, y, _texts(el, data, langs), el.get("font_pt", 8), bool(el.get("bold")), rot)
            elif k == "box":
                cv.rect(x, y, el["w_mm"] * MM_PT, el["h_mm"] * MM_PT, 0.85, rotation=rot)
            elif k == "line":
                cv.rect(x, y, max(el["w_mm"], 0.3) * MM_PT, max(el["h_mm"], 0.3) * MM_PT, fill=True, rotation=rot)
            elif k == "symbol":
                if not cv.path(x, y, (el.get("w_mm") or 10) / 100 * MM_PT, el["path"], rot):
                    warnings.append({"code": "LBL_SYMBOL_PATH", "message": "symbol path uses unsupported commands"})
            elif k == "barcode":
                m, linear, _es, h = symbol(el, data)
                mod = el["barcode"].get("module_mm", 0.5) * MM_PT
                rh = (el.get("h_mm") or 10) * MM_PT if linear else mod
                cv.modules(x, y, mod, m, rh, rot)
                if el["barcode"].get("hri") and linear:
                    cv.text(x, y + rh + 0.6 * MM_PT, h, 6, False, rot)
    data, w2 = cv.output(title, created_at, content_sha256)
    return data, warnings + w2
