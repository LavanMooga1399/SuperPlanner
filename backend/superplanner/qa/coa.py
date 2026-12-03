"""Certificate of analysis lines (M10-DESIGN 6). Pure: agreement characteristics x inspection results -> lines.

Per characteristic: spec = customer override, else the inspection plan's; `value` reports mean / min / max and
conforms when every value and the mean lie within the spec; `summary` reports n / defects; `pass` conforms when every
result passed. A line without results does not conform.
"""
from __future__ import annotations

from typing import Any


def _fmt(v: float) -> str:
    return f"{v:.4g}"


def _within(v: float, spec: dict[str, Any] | None) -> bool:
    if not spec:
        return True
    lo, hi = spec.get("lsl"), spec.get("usl")
    return (lo is None or v >= lo - 1e-12) and (hi is None or v <= hi + 1e-12)


def spec_text(spec: dict[str, Any] | None) -> str:
    if not spec:
        return "-"
    u = f" {spec['unit']}" if spec.get("unit") else ""
    lo, hi, nom = spec.get("lsl"), spec.get("usl"), spec.get("nominal")
    if lo is not None and hi is not None:
        return f"{_fmt(lo)} - {_fmt(hi)}{u}"
    if hi is not None:
        return f"<= {_fmt(hi)}{u}"
    if lo is not None:
        return f">= {_fmt(lo)}{u}"
    return f"{_fmt(nom)}{u}" if nom is not None else "-"


def lines(chars: list[dict[str, Any]], plan_specs: dict[str, dict[str, Any]],
          results: dict[str, list[dict[str, Any]]]) -> list[dict[str, Any]]:
    """`chars`: agreement characteristics; `plan_specs`: code -> {nominal, lsl, usl, unit}; `results`: code ->
    [{value, passed, defects}] (current, not superseded)."""
    out = []
    for c in chars:
        code = c["code"]
        cust = c.get("spec")
        spec = cust or plan_specs.get(code)
        src = "customer" if cust else ("plan" if code in plan_specs else "none")
        rs = results.get(code) or []
        vals = [float(r["value"]) for r in rs if r.get("value") is not None]
        n, defects = len(rs), sum(int(r.get("defects") or 0) for r in rs)
        all_passed = all(bool(r.get("passed")) for r in rs)
        mean = sum(vals) / len(vals) if vals else None
        line = {"code": code, "label": c.get("label") or code, "label_fr": c.get("label_fr") or "",
                "report": c.get("report", "value"), "spec": spec, "spec_source": src, "n": n, "defects": defects,
                "mean": round(mean, 6) if mean is not None else None, "min": min(vals) if vals else None,
                "max": max(vals) if vals else None}
        rep = line["report"]
        if n == 0:
            conforms, text = False, "no result"
        elif rep == "value" and vals:
            conforms = all(_within(v, spec) for v in vals) and _within(mean, spec) and (cust is not None or
                                                                                         all_passed)
            unit = f" {spec['unit']}" if spec and spec.get("unit") else ""
            text = f"mean {_fmt(mean)}{unit} (min {_fmt(min(vals))}, max {_fmt(max(vals))}, n={len(vals)})"
        elif rep == "summary" or (rep == "value" and not vals):
            conforms = defects == 0 and all_passed
            text = f"n={n}, defects {defects}"
        else:
            conforms = all_passed
            text = "Pass" if conforms else "Fail"
        line["conforms"], line["result_text"], line["spec_text"] = conforms, text, spec_text(spec)
        out.append(line)
    return out
