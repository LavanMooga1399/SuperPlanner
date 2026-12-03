"""GS1 element strings for UDI (M10 7.1): GTIN check, element string + HRI, scan parser.

Pure functions; errors are `ApiError` 422 with the M10 codes.
"""
from __future__ import annotations

import re
from datetime import date
from typing import Any

from ..api.errors import ApiError

GS = "\x1d"
FIXED = {"01": 14, "11": 6, "17": 6}
VARIABLE = {"10": 20, "21": 20}
ORDER = ("01", "11", "17", "10", "21")
#: GS1 AI encodable character set 82
CSET82 = re.compile(r"^[!\"%&'()*+,\-./0-9:;<=>?A-Z_a-z]*$")
PREFIXES = ("]d2", "]C1", "]Q3", "]e0", "]d1")


def check_digit(body: str) -> int:
    """Mod-10 check digit of the digits before it (weights 3,1 from the right)."""
    total = sum(int(c) * (3 if i % 2 == 0 else 1) for i, c in enumerate(reversed(body)))
    return (10 - total % 10) % 10


def gtin_ok(gtin: str) -> bool:
    return bool(re.fullmatch(r"[0-9]{8}|[0-9]{12,14}", gtin or "")) and check_digit(gtin[:-1]) == int(gtin[-1])


def normalise(gtin: str) -> str:
    """GTIN-8/12/13/14 -> 14 digits; 422 `UDI_GTIN_CHECK` when the check digit is wrong."""
    g = (gtin or "").strip()
    if not gtin_ok(g):
        exp = check_digit(g[:-1]) if re.fullmatch(r"[0-9]{8,14}", g) else None
        raise ApiError(422, "UDI_GTIN_CHECK", f"GTIN {g!r} has an invalid check digit.",
                       {"gtin": g, "expected_check_digit": exp})
    return g.zfill(14)


def yymmdd(d: date) -> str:
    return d.strftime("%y%m%d")


def from_yymmdd(s: str) -> date | None:
    try:
        yy, mm, dd = int(s[:2]), int(s[2:4]), int(s[4:6])
        year = 2000 + yy if yy < 50 else 1900 + yy          # GS1 sliding window, simplified
        if dd == 0:                                          # day 00 = last day of the month
            import calendar
            dd = calendar.monthrange(year, mm)[1]
        return date(year, mm, dd)
    except (ValueError, IndexError):
        return None


def values(*, gtin: str, lot: str | None = None, serial: str | None = None, expiry: date | None = None,
           mfg_date: date | None = None, ais: list[str] | None = None, expiry_required: bool = False
           ) -> dict[str, str]:
    """AI -> value for the requested AIs (default all available)."""
    want = list(ais or ORDER)
    out: dict[str, str] = {"01": normalise(gtin)}
    if "17" in want:
        if expiry is None:
            if expiry_required:
                raise ApiError(422, "UDI_EXPIRY_MISSING", "The lot has no expiry date but the label needs one.", {})
        else:
            out["17"] = yymmdd(expiry)
    if "11" in want and mfg_date is not None:
        out["11"] = yymmdd(mfg_date)
    for ai, v in (("10", lot), ("21", serial)):
        if ai in want and v:
            if len(v) > VARIABLE[ai] or not CSET82.match(v):
                raise ApiError(422, "UDI_CHARSET", f"AI ({ai}) value {v!r} is not GS1 encodable (set 82, max "
                                                   f"{VARIABLE[ai]}).", {"ai": ai, "value": v})
            out[ai] = v
    return out


def element_string(ai_values: dict[str, str]) -> str:
    """Fixed-length AIs first, then (10), then (21); GS after a variable field that is not last."""
    keys = [k for k in ORDER if k in ai_values]
    out = ""
    for i, k in enumerate(keys):
        out += k + ai_values[k]
        if k in VARIABLE and i < len(keys) - 1:
            out += GS
    return out


def hri(ai_values: dict[str, str]) -> str:
    return "".join(f"({k}){ai_values[k]}" for k in ORDER if k in ai_values)


def parse(code: str) -> dict[str, Any]:
    """Scan / HRI -> {ok, symbology, ais, gtin_check_ok, expiry, production_date, data, hri, errors}."""
    raw = code or ""
    sym = None
    for p in PREFIXES:
        if raw.startswith(p):
            sym, raw = p, raw[len(p):]
            break
    raw = raw.replace("<GS>", GS).replace("<gs>", GS).replace("\\x1d", GS).replace("^]", GS)
    ais: dict[str, str] = {}
    errors: list[str] = []
    if raw.startswith("("):
        for m in re.finditer(r"\((\d{2})\)([^(]*)", raw):
            ais[m.group(1)] = m.group(2)
        if not ais:
            errors.append("no application identifiers")
    else:
        i = 0
        raw = raw.lstrip(GS)
        while i < len(raw):
            ai = raw[i:i + 2]
            i += 2
            if ai in FIXED:
                v = raw[i:i + FIXED[ai]]
                if len(v) != FIXED[ai] or not v.isdigit():
                    errors.append(f"AI ({ai}) needs {FIXED[ai]} digits")
                    break
                ais[ai] = v
                i += FIXED[ai]
                if i < len(raw) and raw[i] == GS:
                    i += 1
            elif ai in VARIABLE:
                j = raw.find(GS, i)
                j = len(raw) if j < 0 else j
                ais[ai] = raw[i:j]
                if j - i > VARIABLE[ai]:
                    errors.append(f"AI ({ai}) longer than {VARIABLE[ai]}")
                i = j + 1
            else:
                errors.append(f"unsupported AI ({ai})")
                break
    gok = None
    if "01" in ais:
        gok = gtin_ok(ais["01"])
        if not gok:
            errors.append("GTIN check digit")
    for ai in ("10", "21"):
        if ai in ais and not CSET82.match(ais[ai]):
            errors.append(f"AI ({ai}) outside GS1 set 82")
    exp = from_yymmdd(ais["17"]) if "17" in ais else None
    prod = from_yymmdd(ais["11"]) if "11" in ais else None
    return {"ok": not errors and bool(ais), "symbology": sym, "ais": ais, "gtin_check_ok": gok, "expiry": exp,
            "production_date": prod, "data": element_string(ais) if not errors else "",
            "hri": hri(ais) if not errors else "", "errors": errors}
