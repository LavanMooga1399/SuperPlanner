"""Review-by-exception rules registry (M10-DESIGN 4.2). Pure: `evaluate(content, rules)` -> exception dicts.

Every exception has a code, a severity (`major`, `minor`, `info`), the section it belongs to, a source reference
(`ref_type`, `ref_id`, `ref_number`), a message, decisive data and a stable fingerprint = sha256 of
(code, ref ids, decisive data) in canonical JSON. Dispositions carry over between record versions when the
fingerprint is unchanged. `allowed(code, severity)` lists the dispositions; `info` exceptions need none.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from ..esig.content import canonical

#: code -> allowed dispositions (4.2)
ALLOWED: dict[str, tuple[str, ...]] = {
    "DHR_NCR": ("accepted", "ncr"), "DHR_DEVIATION": ("accepted", "deviation"), "DHR_CORRECTION": ("accepted",),
    "DHR_OVERRIDE": ("accepted", "deviation"), "DHR_TIME_WINDOW": ("accepted", "deviation", "ncr"),
    "DHR_YIELD": ("accepted", "ncr"), "DHR_QTY_BALANCE": ("ncr", "deviation"), "DHR_LATE_ENTRY": ("accepted",),
    "DHR_CAL": ("ncr",), "DHR_MATERIAL_HOLD": ("ncr",), "DHR_GENEALOGY_POSSIBLE": (), "DHR_STER": ("ncr",),
    "DHR_LABEL_RECON": ("accepted", "ncr"), "DHR_POST_RELEASE": ("accepted", "ncr")}
#: `accepted` of a time window needs a comment of at least this length (4.2)
TIME_WINDOW_COMMENT = 20
EPS = 1e-6


@dataclass(frozen=True)
class Rules:
    late_entry_hours: int = 24
    min_yield_pct: float | None = None
    label_tolerance: int = 0
    verify_first_last: bool = True


def fingerprint(code: str, refs: list[Any], data: Any) -> str:
    return hashlib.sha256(canonical({"code": code, "refs": refs, "data": data}).encode("utf-8")).hexdigest()


def allowed(code: str, severity: str) -> list[str]:
    return [] if severity == "info" else list(ALLOWED.get(code, ()))


def _x(out: list[dict[str, Any]], code: str, severity: str, section: str, ref_type: str, ref_id: str | None,
       ref_number: str | None, message: str, data: dict[str, Any], decisive: Any = None) -> None:
    out.append({"code": code, "severity": severity, "section": section, "ref_type": ref_type, "ref_id": ref_id,
                "ref_number": ref_number, "message": message[:500], "data": data,
                "fingerprint": fingerprint(code, [ref_type, ref_id], data if decisive is None else decisive)})


def _dt(v: Any) -> datetime | None:
    if v is None or isinstance(v, datetime):
        return v
    return datetime.fromisoformat(str(v).replace("Z", "+00:00"))


def evaluate(content: dict[str, Any], rules: Rules, post_release_of: dict[str, Any] | None = None
             ) -> list[dict[str, Any]]:
    """All exceptions of one record content (sorted by section, code, fingerprint)."""
    out: list[dict[str, Any]] = []
    h = content["header"]
    for n in content["nonconformance"].get("ncrs", []):
        _x(out, "DHR_NCR", "major", "nonconformance", "ncr", n["id"], n.get("number"),
           f"{n.get('number')} ({n.get('status')}): {n.get('title', '')}", {"status": n.get("status")}, [])
    for d in content["nonconformance"].get("deviations", []):
        ok = d.get("kind") == "planned" and d.get("status") in ("approved", "closed") and d.get("in_scope")
        sev = "info" if ok else "major"
        why = "approved planned deviation in scope" if ok else (
            "unplanned deviation" if d.get("kind") == "unplanned" else
            "planned deviation not approved" if d.get("status") not in ("approved", "closed") else
            f"out of scope ({d.get('scope_issue') or 'scope'})")
        _x(out, "DHR_DEVIATION", sev, "nonconformance", "deviation", d["id"], d.get("number"),
           f"{d.get('number')}: {why}.", {"in_scope": bool(d.get("in_scope")), "kind": d.get("kind"),
                                          "status": d.get("status"), "scope_issue": d.get("scope_issue")},
           {"ok": ok})
    for w in h.get("wos", []):
        if w.get("release_override"):
            _x(out, "DHR_OVERRIDE", "minor", "operations", "work_order", w["id"], w.get("number"),
               f"{w.get('number')} was released with an override: {w['release_override']}",
               {"override": w["release_override"]})
    ops = content["operations"].get("operations", [])
    for op in ops:
        ref = f"{op.get('wo_number')}/{op.get('seq')}"
        for e in op.get("events", []):
            et = e.get("type")
            if et in ("correct", "reopen", "skip"):
                _x(out, "DHR_CORRECTION", "minor", "operations", "floor_event", e["id"], ref,
                   f"Operation {ref}: {et} by a supervisor" + (f" ({e['note']})" if e.get("note") else "") + ".",
                   {"type": et})
            if e.get("forced"):
                _x(out, "DHR_OVERRIDE", "minor", "operations", "floor_event", e["id"], ref,
                   f"Operation {ref}: forced quantity ({e['forced']}).", {"forced": e["forced"]})
            ea, ra = _dt(e.get("event_at")), _dt(e.get("recorded_at"))
            if ea and ra and (ra - ea).total_seconds() > rules.late_entry_hours * 3600 + EPS:
                hours = round((ra - ea).total_seconds() / 3600.0, 1)
                _x(out, "DHR_LATE_ENTRY", "minor", "operations", "floor_event", e["id"], ref,
                   f"Operation {ref}: {et} recorded {hours} h after it happened (limit {rules.late_entry_hours} h).",
                   {"hours": hours, "limit": rules.late_entry_hours}, {"limit": rules.late_entry_hours})
        mx, mn = op.get("max_minutes"), op.get("minutes")
        if mx is not None and mn is not None and mn > mx + EPS:
            _x(out, "DHR_TIME_WINDOW", "major", "operations", "wo_operation", op["id"], ref,
               f"Operation {ref} {op.get('name', '')} ran {mn:g} min; the routing allows {mx} min.",
               {"kind": "duration", "seq": op.get("seq"), "minutes": mn, "max_minutes": mx}, {"kind": "duration"})
        mw, wt = op.get("max_wait_minutes"), op.get("wait_minutes")
        if mw is not None and wt is not None and wt > mw + EPS:
            _x(out, "DHR_TIME_WINDOW", "major", "operations", "wo_operation", op["id"], ref,
               f"Wait after operation {ref} was {wt:g} min; the routing allows {mw} min.",
               {"kind": "wait", "seq": op.get("seq"), "wait_minutes": wt, "max_wait_minutes": mw}, {"kind": "wait"})
        qin = op.get("qty_in")
        if qin is not None and op.get("status") == "completed":
            qout = sum(float(op.get(k) or 0) for k in ("qty_good", "qty_scrap", "qty_rework", "qty_nc"))
            if abs(qin - qout) > EPS:
                _x(out, "DHR_QTY_BALANCE", "major", "operations", "wo_operation", op["id"], ref,
                   f"Operation {ref}: {qin:g} in, {qout:g} out (good + scrap + rework + nonconforming).",
                   {"qty_in": qin, "qty_out": qout})
    for c in content["inspections"].get("corrections", []):
        _x(out, "DHR_CORRECTION", "minor", "inspections", "qa_result", c["id"], c.get("lot_number"),
           f"Inspection result corrected in {c.get('lot_number')}: {c.get('reason') or 'no reason'}.",
           {"corrects": c.get("corrects_result_id")})
    if rules.min_yield_pct is not None and (h.get("qty_started") or 0) > 0:
        y = 100.0 * float(h.get("qty_good") or 0) / float(h["qty_started"])
        if y + EPS < rules.min_yield_pct:
            _x(out, "DHR_YIELD", "minor", "header", "item", h["item"]["id"], h["item"].get("part_number"),
               f"Yield {y:.1f} % ({h.get('qty_good'):g} good of {h['qty_started']:g} started) is below "
               f"{rules.min_yield_pct:g} %.", {"yield_pct": round(y, 3), "min_pct": rules.min_yield_pct},
               {"min_pct": rules.min_yield_pct})
    for eq in content["equipment"].get("equipment", []):
        if not eq.get("valid", True):
            _x(out, "DHR_CAL", "major", "equipment", "equipment", eq["id"], eq.get("code"),
               f"{eq.get('code')} was not calibrated / in service on {eq.get('use_date')}.",
               {"use_date": eq.get("use_date"), "due_on": eq.get("calibration_due")})
    for m in content["materials"].get("lines", []):
        inc = (m.get("incoming") or {}).get("decision")
        if m.get("held_at_issue") or (m.get("incoming") and inc != "accept"):
            why = "issued while held" if m.get("held_at_issue") else f"incoming decision {inc or 'pending'}"
            _x(out, "DHR_MATERIAL_HOLD", "major", "materials", "lot", m.get("lot_id"), m.get("lot_code"),
               f"Component lot {m.get('lot_code')} ({m['item'].get('part_number')}) {why}.",
               {"held_at_issue": bool(m.get("held_at_issue")), "incoming": inc, "txn": m.get("txn_id")})
    for g in content["genealogy"].get("possible_items", []):
        _x(out, "DHR_GENEALOGY_POSSIBLE", "info", "genealogy", "item", g["item_id"], g.get("part_number"),
           f"{g.get('part_number')} lots are linked as possible only ({g.get('edges')} links).",
           {"edges": g.get("edges")}, [])
    ster = content["sterilisation"]
    if ster.get("required"):
        loads = ster.get("loads", [])
        failed = [x for x in loads if x.get("status") == "failed"]
        wrong = [x for x in loads if x.get("status") == "released" and ster.get("cycle_code")
                 and x.get("cycle_code") != ster.get("cycle_code")]
        for x in failed:
            _x(out, "DHR_STER", "major", "sterilisation", "ster_load", x["id"], x.get("number"),
               f"Sterilisation load {x.get('number')} failed.", {"issue": "failed"})
        for x in wrong:
            _x(out, "DHR_STER", "major", "sterilisation", "ster_load", x["id"], x.get("number"),
               f"Load {x.get('number')} was released with cycle {x.get('cycle_code')}; the item requires "
               f"{ster.get('cycle_code')}.", {"issue": "cycle", "cycle_code": x.get("cycle_code")})
        if not loads and not ster.get("hold_open"):
            _x(out, "DHR_STER", "major", "sterilisation", "item", h["item"]["id"], h["item"].get("part_number"),
               "The item requires sterilisation; no sterilisation load is recorded for this lot.",
               {"issue": "missing"})
    for j in content["labels"].get("jobs", []):
        if j.get("status") == "void":
            continue
        t = j.get("totals") or {}
        v = j.get("verify") or {}
        issues = []
        if j.get("status") != "reconciled":
            issues.append("not reconciled")
        if abs(int(t.get("diff") or 0)) > rules.label_tolerance:
            issues.append(f"difference {t.get('diff')} explained")
        if int(v.get("mismatches") or 0) > 0:
            issues.append(f"{v.get('mismatches')} verification mismatch(es)")
        if issues:
            _x(out, "DHR_LABEL_RECON", "major", "labels", "print_job", j["id"], j.get("number"),
               f"Print job {j.get('number')}: " + ", ".join(issues) + ".",
               {"status": j.get("status"), "diff": t.get("diff"), "mismatches": v.get("mismatches", 0)})
    if post_release_of is not None:
        _x(out, "DHR_POST_RELEASE", "major", "review", "dhr", post_release_of["id"], post_release_of.get("number"),
           f"Sources changed after version {post_release_of.get('version')} was released"
           + (f": {post_release_of['reason']}" if post_release_of.get("reason") else "") + ".",
           {"released_version": post_release_of.get("version")})
    out.sort(key=lambda x: (x["section"], x["code"], x["fingerprint"]))
    return out


__all__ = ["ALLOWED", "Rules", "TIME_WINDOW_COMMENT", "allowed", "evaluate", "fingerprint"]
