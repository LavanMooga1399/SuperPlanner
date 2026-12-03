"""Print-job reconciliation and verification (M10 7.3, 7.4). Pure functions."""
from __future__ import annotations

from datetime import date
from typing import Any, Iterable

from . import gs1


def totals(issued: int, events: Iterable[dict[str, Any]]) -> dict[str, int]:
    """diff = printed + reprinted - used - destroyed - retained."""
    t = {"issued": issued, "printed": 0, "reprinted": 0, "used": 0, "destroyed": 0, "retained": 0}
    for e in events:
        k = e["kind"]
        if k == "printed":
            t["printed"] += e["qty"]
        elif k == "reprint":
            t["reprinted"] += e["qty"]
        elif k in ("used", "destroyed", "retained"):
            t[k] += e["qty"]
    t["diff"] = t["printed"] + t["reprinted"] - t["used"] - t["destroyed"] - t["retained"]
    return t


def verify_state(events: Iterable[dict[str, Any]]) -> dict[str, Any]:
    first = last = False
    mismatches = 0
    for e in events:
        if e["kind"] != "verify":
            continue
        if e.get("result") == "mismatch":
            mismatches += 1
        elif e.get("position") == "first":
            first = True
        elif e.get("position") == "last":
            last = True
    return {"first": first, "last": last, "mismatches": mismatches}


def compare(parsed: dict[str, Any], data: dict[str, Any], serials: list[str] | None) -> dict[str, Any]:
    """Field diffs between a parsed scan and the job data ({} = match)."""
    ais = parsed.get("ais") or {}
    diff: dict[str, Any] = {}
    if not parsed.get("ok"):
        return {"scan": {"expected": "a valid GS1 element string", "scanned": "; ".join(parsed.get("errors") or [])}}

    def chk(name: str, expected: Any, scanned: Any) -> None:
        if expected != scanned:
            diff[name] = {"expected": expected, "scanned": scanned}

    chk("gtin", (data.get("udi.gtin") or "").zfill(14), ais.get("01"))
    if data.get("lot.number") is not None or "10" in ais:
        chk("lot", data.get("lot.number"), ais.get("10"))
    exp = data.get("lot.expiry")
    if exp or "17" in ais:
        chk("expiry", gs1.yymmdd(date.fromisoformat(exp)) if exp else None, ais.get("17"))
    mfg = data.get("lot.mfg_date")
    if "11" in ais:
        chk("production_date", gs1.yymmdd(date.fromisoformat(mfg)) if mfg else None, ais.get("11"))
    if serials or "21" in ais:
        if ais.get("21") not in set(serials or []):
            diff["serial"] = {"expected": "a serial of the job", "scanned": ais.get("21")}
    return diff
