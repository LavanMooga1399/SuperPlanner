"""eDHR snapshot loader (M10-DESIGN 0.1, 4.1): reads the sources of one subject in the caller's session and returns
the eleven source sections as plain JSON (`assemble.assemble` adds `review`, the hashes and the exceptions).

Subject = the finished lot (lot-controlled items; every WO that received into it) else the WO. Sources: M2 ledger
(issues, receipts), M4 floor events / operations / serials, M5 genealogy edges and ECO revisions, M7 inspection
lots / results / NCRs / holds / equipment, M8 sterilisation loads, M10 deviations and label jobs. Callers read on
the primary in one transaction (the API: REPEATABLE READ for assembly; the release re-assembles under the plant
lock), never on the replica.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..api.errors import ApiError


@dataclass
class Subject:
    kind: str                       # lot | wo
    lot: Any | None
    wos: list[Any]
    item: Any
    lot_ids: list[str] = field(default_factory=list)


def _aware(d: datetime | None) -> datetime | None:
    if d is None:
        return None
    return d if d.tzinfo else d.replace(tzinfo=UTC)


def _iso(d: Any) -> str | None:
    if d is None:
        return None
    if isinstance(d, datetime):
        return _aware(d).astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    return d.isoformat()


def _minutes(a: datetime | None, b: datetime | None) -> float | None:
    if a is None or b is None:
        return None
    return round((_aware(b) - _aware(a)).total_seconds() / 60.0, 3)


def resolve(s: Session, lot_id: str | None, wo_id: str | None) -> Subject:
    from ..api.mfg.db_models import MfgItemRow
    from ..api.mfg.db_models_m2 import MfgInvTransactionRow, MfgLotRow, MfgWorkOrderRow

    if wo_id is not None:
        wo = s.get(MfgWorkOrderRow, wo_id)
        if wo is None:
            raise ApiError(404, "NOT_FOUND", "Work order not found.", {"id": wo_id})
        item = s.get(MfgItemRow, wo.item_id)
        lots = list(s.execute(select(MfgInvTransactionRow.lot_id).where(
            MfgInvTransactionRow.wo_id == wo.id, MfgInvTransactionRow.txn_type == "wo_receipt",
            MfgInvTransactionRow.lot_id.is_not(None)).distinct()).scalars())
        if item is not None and item.lot_controlled and len(lots) == 1:
            lot_id = lots[0]                  # a lot-controlled item: the subject is its finished lot
        else:
            return Subject("wo", None, [wo], item, sorted(lots))
    lot = s.get(MfgLotRow, lot_id) if lot_id else None
    if lot is None:
        raise ApiError(404, "NOT_FOUND", "Lot not found.", {"id": lot_id})
    wo_ids = list(s.execute(select(MfgInvTransactionRow.wo_id).where(
        MfgInvTransactionRow.lot_id == lot.id, MfgInvTransactionRow.txn_type == "wo_receipt",
        MfgInvTransactionRow.wo_id.is_not(None)).distinct()).scalars())
    wos = list(s.execute(select(MfgWorkOrderRow).where(MfgWorkOrderRow.id.in_(wo_ids or ["-"]))
                         .order_by(MfgWorkOrderRow.number)).scalars())
    if not wos:
        raise ApiError(422, "DHR_NO_SUBJECT", "This lot was not received from a work order; it has no device "
                       "history record.", {"lot_id": lot.id})
    return Subject("lot", lot, wos, s.get(MfgItemRow, lot.item_id), [lot.id])


def dhr_required(s: Session, item_id: str) -> bool:
    from ..api.audit_diff import part11_on
    from ..api.mfg.db_models_m8 import MfgItemPlanningRow
    from ..api.mfg.services.qa_common import settings_of

    v = s.execute(select(MfgItemPlanningRow.dhr_required).where(MfgItemPlanningRow.item_id == item_id)).scalar()
    if v is not None:
        return bool(v)
    st = settings_of(s).dhr_required
    return bool(st) if st is not None else part11_on(s)


def serial_list(s: Session, wo_ids: list[str]) -> list[str]:
    from ..api.mfg.db_models_m4 import MfgUnitSerialRow

    return sorted(s.execute(select(MfgUnitSerialRow.serial).where(MfgUnitSerialRow.wo_id.in_(wo_ids or ["-"])))
                  .scalars())


def load(s: Session, subj: Subject) -> dict[str, Any]:
    """The eleven source sections (plain values)."""
    from ..api.mfg.db_models import MfgBomRow, MfgItemRow, MfgLineRow, MfgOperationRow, MfgRoutingRow
    from ..api.mfg.db_models_m2 import (MfgInvPostingRow, MfgInvTransactionRow, MfgLocationRow, MfgLotRow,
                                        MfgSupplierRow)
    from ..api.mfg.db_models_m4 import MfgFloorEventRow, MfgWoOperationRow
    from ..api.mfg.db_models_m5 import MfgChangeRequestItemRow, MfgChangeRequestRow, MfgTraceEdgeRow
    from ..api.mfg.db_models_m7 import (EsigSignatureRow, MfgLotHoldRow, QaCalibrationRow, QaEquipmentRow,
                                        QaInspectionLotRow, QaInspectionPlanRow, QaNcrDispositionRow, QaNcrRow,
                                        QaResultRow)
    from ..api.mfg.db_models_m8 import MfgItemPlanningRow, MfgSterLoadMemberRow, MfgSterLoadRow
    from ..api.mfg.db_models_m10 import LblPrintJobRow, LblTemplateRow, QaDeviationRow, UdiDeviceRecordRow
    from ..api.mfg.services.m2util import plant as plant_rec
    from ..qa.deviation import scope_check

    item = subj.item
    wo_ids = [w.id for w in subj.wos]
    lot_ids = list(subj.lot_ids)
    item_ref = {"id": item.id, "part_number": item.part_number, "revision": item.revision, "name": item.description}
    pl = plant_rec(s)
    # ---------------------------------------------------------------- receipts / header
    rec_q = select(MfgInvTransactionRow).where(MfgInvTransactionRow.wo_id.in_(wo_ids),
                                               MfgInvTransactionRow.txn_type == "wo_receipt")
    if subj.lot is not None:
        rec_q = rec_q.where(MfgInvTransactionRow.lot_id == subj.lot.id)
    receipts = list(s.execute(rec_q.order_by(MfgInvTransactionRow.seq)).scalars())
    qty_received = round(sum(t.qty for t in receipts), 6)
    boms = {b.id: b for b in s.execute(select(MfgBomRow).where(MfgBomRow.id.in_(
        [w.bom_id for w in subj.wos if w.bom_id] or ["-"]))).scalars()}
    rtgs = {r.id: r for r in s.execute(select(MfgRoutingRow).where(MfgRoutingRow.id.in_(
        [w.routing_id for w in subj.wos if w.routing_id] or ["-"]))).scalars()}
    doc_ids = list(boms) + list(rtgs)
    ecos = sorted(set(s.execute(select(MfgChangeRequestRow.number).join(
        MfgChangeRequestItemRow, MfgChangeRequestItemRow.cr_id == MfgChangeRequestRow.id).where(
        MfgChangeRequestItemRow.doc_id.in_(doc_ids or ["-"]), MfgChangeRequestRow.status == "implemented"))
        .scalars()))
    revision = {"boms": [{"id": b.id, "version": b.version, "revision": b.revision} for b in boms.values()],
                "routings": [{"id": r.id, "code": r.code, "version": r.version} for r in rtgs.values()],
                "ecos": ecos}
    revision["boms"].sort(key=lambda x: x["id"])
    revision["routings"].sort(key=lambda x: x["id"])
    planning = s.execute(select(MfgItemPlanningRow).where(MfgItemPlanningRow.item_id == item.id)).scalars().first()
    cycle = planning.ster_cycle_code if planning is not None else None
    from ..api.mfg.db_models_m8 import MfgItemPackagingRow

    dis = [{"level": lvl, "gtin": u.gtin, "status": u.status, "id": u.id} for u, lvl in s.execute(
        select(UdiDeviceRecordRow, MfgItemPackagingRow.level).join(
            MfgItemPackagingRow, MfgItemPackagingRow.id == UdiDeviceRecordRow.packaging_id).where(
            UdiDeviceRecordRow.item_id == item.id, UdiDeviceRecordRow.status != "obsolete")
        .order_by(UdiDeviceRecordRow.gtin)).all()]
    # ---------------------------------------------------------------- operations
    ops_rows = list(s.execute(select(MfgWoOperationRow).where(MfgWoOperationRow.wo_id.in_(wo_ids))
                              .order_by(MfgWoOperationRow.wo_id, MfgWoOperationRow.seq)).scalars())
    events = list(s.execute(select(MfgFloorEventRow).where(MfgFloorEventRow.wo_id.in_(wo_ids))
                            .order_by(MfgFloorEventRow.seq)).scalars())
    by_op: dict[str, list[Any]] = {}
    for e in events:
        by_op.setdefault(e.wo_operation_id, []).append(e)
    rops: dict[tuple[str, int], Any] = {}
    for r in s.execute(select(MfgOperationRow).where(MfgOperationRow.routing_id.in_(list(rtgs) or ["-"]))).scalars():
        rops[(r.routing_id, r.seq)] = r
    lines = {ln.id: ln for ln in s.execute(select(MfgLineRow)).scalars()}
    wo_by = {w.id: w for w in subj.wos}
    from ..api.mfg.services.m2util import user_names

    people = user_names(s, {o for e in events for o in (e.operator_ids or [])} | {e.actor_id for e in events})
    ops: list[dict[str, Any]] = []
    prev_by_wo: dict[str, Any] = {}
    for o in ops_rows:
        w = wo_by[o.wo_id]
        ro = rops.get((w.routing_id, o.seq)) if w.routing_id else None
        evs = by_op.get(o.id, [])
        nc = round(sum(float(e.qty_nc or 0) for e in evs if e.event_type in ("report", "complete")), 6)
        prev = prev_by_wo.get(o.wo_id)
        wait = _minutes(prev.actual_end, o.actual_start) if prev is not None else None
        if prev is not None and prev.status == "completed":
            qty_in = round(float(prev.qty_good) + float(o.qty_rework_in or 0), 6)
        else:
            qty_in = None
        ops.append({
            "id": o.id, "wo_id": o.wo_id, "wo_number": w.number, "seq": o.seq, "name": o.name, "status": o.status,
            "line": lines[o.line_id].code if o.line_id in lines else None, "line_id": o.line_id,
            "operators": sorted({people.get(x, x) for e in evs for x in (e.operator_ids or [])}),
            "started_at": _iso(o.actual_start), "ended_at": _iso(o.actual_end),
            "minutes": _minutes(o.actual_start, o.actual_end), "max_minutes": ro.max_minutes if ro else None,
            "wait_minutes": None, "max_wait_minutes": None, "qty_in": qty_in,
            "qty_good": float(o.qty_good), "qty_scrap": float(o.qty_scrap), "qty_rework": float(o.qty_rework_out),
            "qty_nc": nc, "corrections": sum(1 for e in evs if e.event_type in ("correct", "reopen", "skip")),
            "events": [{"id": e.id, "type": e.event_type, "event_at": _iso(e.event_at),
                        "recorded_at": _iso(e.recorded_at), "actor": people.get(e.actor_id, e.actor_id),
                        "qty_good": e.qty_good, "qty_scrap": e.qty_scrap, "qty_rework": e.qty_rework,
                        "qty_nc": e.qty_nc, "forced": e.forced, "note": e.note or "",
                        "corrects_event_id": e.corrects_event_id, "line_id": e.line_id} for e in evs]})
        if prev is not None:                  # the wait after the previous operation is checked on that one
            p = next(x for x in reversed(ops[:-1]) if x["id"] == prev.id)
            p["wait_minutes"] = wait
            pro = rops.get((w.routing_id, prev.seq)) if w.routing_id else None
            p["max_wait_minutes"] = pro.max_wait_minutes if pro else None
        prev_by_wo[o.wo_id] = o
    first_ops = [next((o for o in ops if o["wo_id"] == w.id), None) for w in subj.wos]
    started = 0.0
    for w, fo in zip(subj.wos, first_ops):
        if fo is not None and fo["status"] in ("completed", "running", "paused", "setup"):
            started += fo["qty_good"] + fo["qty_scrap"] + fo["qty_rework"] + fo["qty_nc"]
        else:
            started += float(w.qty)
    starts = [o.actual_start for o in ops_rows if o.actual_start is not None]
    # ---------------------------------------------------------------- materials
    issues = list(s.execute(select(MfgInvTransactionRow).where(
        MfgInvTransactionRow.wo_id.in_(wo_ids), MfgInvTransactionRow.txn_type.in_(("wo_issue", "wo_return")))
        .order_by(MfgInvTransactionRow.seq)).scalars())
    comp_items = {i.id: i for i in s.execute(select(MfgItemRow).where(MfgItemRow.id.in_(
        {t.item_id for t in issues} or {"-"}))).scalars()}
    clots = {x.id: x for x in s.execute(select(MfgLotRow).where(MfgLotRow.id.in_(
        {t.lot_id for t in issues if t.lot_id} or {"-"}))).scalars()}
    locs = {x.id: x.code for x in s.execute(select(MfgLocationRow)).scalars()}
    posts = {x.id: x.number for x in s.execute(select(MfgInvPostingRow).where(MfgInvPostingRow.id.in_(
        {t.posting_id for t in issues} or {"-"}))).scalars()}
    holds_by_lot: dict[str, list[Any]] = {}
    for h in s.execute(select(MfgLotHoldRow).where(MfgLotHoldRow.lot_id.in_(list(clots) or ["-"]))).scalars():
        holds_by_lot.setdefault(h.lot_id, []).append(h)
    incoming: dict[str, Any] = {}
    for il in s.execute(select(QaInspectionLotRow).where(QaInspectionLotRow.lot_id.in_(list(clots) or ["-"]),
                                                         QaInspectionLotRow.scope == "incoming",
                                                         QaInspectionLotRow.status != "cancelled")
                        .order_by(QaInspectionLotRow.number)).scalars():
        incoming[il.lot_id] = {"inspection_lot": il.number, "decision": il.decision}
    sups = {x.id: x.name for x in s.execute(select(MfgSupplierRow)).scalars()}
    materials = []
    for t in issues:
        lt = clots.get(t.lot_id) if t.lot_id else None
        at = _aware(t.created_at)
        held = any(_aware(h.placed_at) <= at and (h.released_at is None or _aware(h.released_at) > at)
                   for h in holds_by_lot.get(t.lot_id or "", []))
        ci = comp_items.get(t.item_id)
        sup_id = None
        if t.lot_id:
            sup_id = s.execute(select(QaInspectionLotRow.supplier_id).where(
                QaInspectionLotRow.lot_id == t.lot_id).limit(1)).scalar()
        materials.append({
            "txn_id": t.id, "item": {"id": t.item_id, "part_number": ci.part_number if ci else None,
                                     "name": ci.description if ci else None},
            "lot_id": t.lot_id, "lot_code": lt.lot_code if lt else None, "supplier_lot": lt.supplier_lot if lt else "",
            "supplier": sups.get(sup_id) if sup_id else None, "qty": -float(t.qty), "uom": ci.uom if ci else None,
            "location": locs.get(t.location_id), "posting": posts.get(t.posting_id), "posting_id": t.posting_id,
            "txn_type": t.txn_type, "at": _iso(t.created_at), "incoming": incoming.get(t.lot_id or ""),
            "held_at_issue": held, "possible": False})
    # ---------------------------------------------------------------- genealogy (one level each way)
    back = list(s.execute(select(MfgTraceEdgeRow).where(MfgTraceEdgeRow.to_kind == "wo",
                                                        MfgTraceEdgeRow.to_id.in_(wo_ids))
                          .order_by(MfgTraceEdgeRow.event_at, MfgTraceEdgeRow.id)).scalars())
    fwd_q = select(MfgTraceEdgeRow).where(MfgTraceEdgeRow.from_kind == "lot",
                                          MfgTraceEdgeRow.from_id.in_(lot_ids or ["-"]))
    fwd = list(s.execute(fwd_q.order_by(MfgTraceEdgeRow.event_at, MfgTraceEdgeRow.id)).scalars())
    lot_codes = {x.id: x.lot_code for x in s.execute(select(MfgLotRow).where(MfgLotRow.id.in_(
        {e.from_id for e in back if e.from_kind == "lot"} or {"-"}))).scalars()}
    possible: dict[str, int] = {}
    for e in back:
        if e.precision == "possible" and e.from_item_id:
            possible[e.from_item_id] = possible.get(e.from_item_id, 0) + 1
    pitems = {i.id: i for i in s.execute(select(MfgItemRow).where(MfgItemRow.id.in_(list(possible) or ["-"])))
              .scalars()}
    for m in materials:
        m["possible"] = m["item"]["id"] in possible
    genealogy = {
        "backward": [{"kind": e.from_kind, "id": e.from_id, "lot_code": lot_codes.get(e.from_id),
                      "item_id": e.from_item_id, "qty": e.qty, "precision": e.precision} for e in back],
        "forward": [{"kind": e.to_kind, "id": e.to_id, "item_id": e.to_item_id, "qty": e.qty,
                     "precision": e.precision} for e in fwd],
        "possible_items": [{"item_id": k, "part_number": pitems[k].part_number if k in pitems else None, "edges": n}
                           for k, n in sorted(possible.items()) if k in pitems and pitems[k].lot_controlled]}
    # ---------------------------------------------------------------- equipment (lines and gauges used)
    uses: dict[str, str] = {}                 # equipment id -> use date (last)
    for o in ops_rows:
        if o.line_id and o.actual_start is not None:
            for eq in s.execute(select(QaEquipmentRow).where(QaEquipmentRow.line_id == o.line_id)).scalars():
                d = _aware(o.actual_start).date().isoformat()
                uses[eq.id] = max(uses.get(eq.id, d), d)
    ilots_q = select(QaInspectionLotRow).where(QaInspectionLotRow.status != "cancelled",
                                               (QaInspectionLotRow.wo_id.in_(wo_ids)) |
                                               (QaInspectionLotRow.lot_id.in_(lot_ids or ["-"])))
    ilots = list(s.execute(ilots_q.order_by(QaInspectionLotRow.number)).scalars())
    results = list(s.execute(select(QaResultRow).where(QaResultRow.inspection_lot_id.in_(
        [x.id for x in ilots] or ["-"])).order_by(QaResultRow.entered_at, QaResultRow.id)).scalars())
    for r in results:
        if r.equipment_id:
            d = _aware(r.entered_at).date().isoformat()
            uses[r.equipment_id] = max(uses.get(r.equipment_id, d), d)
    equipment = []
    for eq in s.execute(select(QaEquipmentRow).where(QaEquipmentRow.id.in_(list(uses) or ["-"]))
                        .order_by(QaEquipmentRow.code)).scalars():
        ud = date.fromisoformat(uses[eq.id])
        cal = s.execute(select(QaCalibrationRow).where(QaCalibrationRow.equipment_id == eq.id,
                                                       QaCalibrationRow.performed_on <= ud)
                        .order_by(QaCalibrationRow.performed_on.desc())).scalars().first()
        valid = True
        if eq.calibration_required:
            due = cal.next_due_on if cal is not None and cal.next_due_on else eq.due_on
            from datetime import timedelta

            valid = (cal is not None and cal.result != "fail" and due is not None
                     and ud <= due + timedelta(days=eq.grace_days or 0))
        if eq.failed_on is not None and eq.failed_on <= ud and (cal is None or cal.performed_on < eq.failed_on):
            valid = False
        equipment.append({"id": eq.id, "code": eq.code, "name": eq.name, "use_date": ud.isoformat(),
                          "calibration_due": _iso(cal.next_due_on if cal is not None else eq.due_on),
                          "certificate": cal.certificate_ref if cal is not None else None, "valid": bool(valid)})
    # ---------------------------------------------------------------- inspections
    plans = {p.id: p for p in s.execute(select(QaInspectionPlanRow).where(QaInspectionPlanRow.id.in_(
        {x.plan_id for x in ilots} or {"-"}))).scalars()}
    nres: dict[str, list[Any]] = {}
    for r in results:
        nres.setdefault(r.inspection_lot_id, []).append(r)
    sigs = {}
    for rid, n in s.execute(select(EsigSignatureRow.record_id, EsigSignatureRow.id).where(
            EsigSignatureRow.record_type == "inspection_lot", EsigSignatureRow.status == "valid",
            EsigSignatureRow.record_id.in_([x.id for x in ilots] or ["-"]))).all():
        sigs[rid] = sigs.get(rid, 0) + 1
    ilot_num = {x.id: x.number for x in ilots}
    inspections = {
        "lots": [{"id": x.id, "number": x.number, "scope": x.scope, "plan": plans[x.plan_id].number
                  if x.plan_id in plans else None, "plan_version": x.plan_version, "status": x.status,
                  "decision": x.decision, "lot_size": x.lot_size, "sampling": x.sampling,
                  "results": sum(1 for r in nres.get(x.id, []) if not r.superseded),
                  "defects": sum(int(r.defects or 0) for r in nres.get(x.id, []) if not r.superseded),
                  "signatures": sigs.get(x.id, 0)} for x in ilots],
        "corrections": [{"id": r.id, "lot_number": ilot_num.get(r.inspection_lot_id),
                         "corrects_result_id": r.corrects_result_id, "reason": r.reason} for r in results
                        if r.corrects_result_id]}
    final_plan = s.execute(select(QaInspectionPlanRow.id).where(
        QaInspectionPlanRow.item_id == item.id, QaInspectionPlanRow.scope == "final",
        QaInspectionPlanRow.status == "approved").limit(1)).first() is not None
    inspections["final_plan"] = final_plan
    # ---------------------------------------------------------------- nonconformance, deviations
    ncr_q = select(QaNcrRow).where(QaNcrRow.status != "cancelled", (QaNcrRow.wo_id.in_(wo_ids)) |
                                   (QaNcrRow.lot_id.in_(lot_ids or ["-"])))
    ncrs = list(s.execute(ncr_q.order_by(QaNcrRow.number)).scalars())
    disp = {}
    for d in s.execute(select(QaNcrDispositionRow).where(QaNcrDispositionRow.ncr_id.in_(
            [n.id for n in ncrs] or ["-"])).order_by(QaNcrDispositionRow.line_no)).scalars():
        disp.setdefault(d.ncr_id, []).append({"kind": d.kind, "qty": d.qty,
                                              "implemented": d.implemented_at is not None})
    rdates = [_aware(t.created_at).date() for t in receipts]
    devs = []
    for d in s.execute(select(QaDeviationRow).where(QaDeviationRow.status.in_(("draft", "approved", "closed")))
                       .order_by(QaDeviationRow.number)).scalars():
        sc = d.scope or {}
        hit = item.id in (sc.get("item_ids") or []) or set(lot_ids) & set(sc.get("lot_ids") or []) or \
            set(wo_ids) & set(sc.get("wo_ids") or [])
        if not hit:
            continue
        used = deviation_used_qty(s, d)
        ok, issue = scope_check(sc, item.id, lot_ids, wo_ids, rdates, used)
        devs.append({"id": d.id, "number": d.number, "kind": d.kind, "status": d.status, "title": d.title,
                     "in_scope": ok, "scope_issue": issue, "used_qty": used, "max_qty": sc.get("max_qty")})
    nonconformance = {"ncrs": [{"id": n.id, "number": n.number, "title": n.title, "status": n.status,
                                "severity": n.severity, "qty_nc": n.qty_nc, "dispositions": disp.get(n.id, [])}
                               for n in ncrs], "deviations": devs}
    # ---------------------------------------------------------------- sterilisation
    mq = select(MfgSterLoadMemberRow).where((MfgSterLoadMemberRow.wo_id.in_(wo_ids)) |
                                            (MfgSterLoadMemberRow.lot_id.in_(lot_ids or ["-"])))
    members = list(s.execute(mq).scalars())
    loads = list(s.execute(select(MfgSterLoadRow).where(MfgSterLoadRow.id.in_(
        {m.load_id for m in members} or {"-"}), MfgSterLoadRow.status != "cancelled")
        .order_by(MfgSterLoadRow.number)).scalars())
    lot_holds = list(s.execute(select(MfgLotHoldRow).where(MfgLotHoldRow.lot_id.in_(lot_ids or ["-"]))
                               .order_by(MfgLotHoldRow.placed_at, MfgLotHoldRow.id)).scalars())
    ster_open = any(h.source == "sterility" and h.released_at is None for h in lot_holds)
    sig_names = {r.id: f"{r.meaning} by {r.signer_legal_name}" for r in s.execute(select(EsigSignatureRow).where(
        EsigSignatureRow.id.in_([x.release_signature_id for x in loads if x.release_signature_id] +
                                [h.release_signature_id for h in lot_holds if h.release_signature_id] or ["-"])))
        .scalars()}
    chambers = {ln.id: ln.code for ln in lines.values()}
    ster = {"required": cycle is not None, "cycle_code": cycle, "hold_open": ster_open,
            "loads": [{"id": x.id, "number": x.number, "chamber": chambers.get(x.chamber_line_id),
                       "cycle_code": x.cycle_code, "status": x.status, "planned_start": _iso(x.planned_start),
                       "planned_end": _iso(x.planned_end), "actual_start": _iso(x.actual_start),
                       "actual_end": _iso(x.actual_end), "aeration_end": _iso(x.actual_aeration_end),
                       "release_signature": sig_names.get(x.release_signature_id or ""), "ncr_id": x.ncr_id,
                       "co_lots": sorted({lot_codes_of(s, m.lot_id) for m in s.execute(select(
                           MfgSterLoadMemberRow).where(MfgSterLoadMemberRow.load_id == x.id)).scalars()
                           if m.lot_id and m.lot_id not in lot_ids} - {None})} for x in loads]}
    # ---------------------------------------------------------------- labels
    tpl = {t.id: t for t in s.execute(select(LblTemplateRow)).scalars()}
    jobs = list(s.execute(select(LblPrintJobRow).where(LblPrintJobRow.lot_id.in_(lot_ids or ["-"]))
                          .order_by(LblPrintJobRow.number)).scalars())
    from ..api.mfg.db_models_m10 import LblPrintEventRow

    labels = {"jobs": []}
    for j in jobs:
        evs = list(s.execute(select(LblPrintEventRow).where(LblPrintEventRow.job_id == j.id,
                                                            LblPrintEventRow.kind == "verify")).scalars())
        t = tpl.get(j.template_id)
        labels["jobs"].append({
            "id": j.id, "number": j.number, "template": t.code if t else None,
            "template_version": t.version if t else None, "gtin": (j.data or {}).get("udi.gtin"),
            "status": j.status, "totals": j.totals, "explanation": j.recon_explanation,
            "verify": {"first": any(e.position == "first" and e.result == "match" for e in evs),
                       "last": any(e.position == "last" and e.result == "match" for e in evs),
                       "mismatches": sum(1 for e in evs if e.result == "mismatch")}})
    # ---------------------------------------------------------------- serials, holds
    sl = serial_list(s, wo_ids)
    from .assemble import ranges

    serials = {"count": len(sl), "ranges": ranges(sl)[:500],
               "list_sha256": hashlib.sha256("\n".join(sl).encode("utf-8")).hexdigest()}
    holds = {"holds": [{"id": h.id, "source": h.source, "reason": h.reason, "placed_at": _iso(h.placed_at),
                        "released_at": _iso(h.released_at), "signature": sig_names.get(h.release_signature_id or "")}
                       for h in lot_holds if h.source != "dhr"]}
    header = {
        "plant": {"name": pl.name, "time_zone": getattr(pl, "time_zone", None)}, "item": item_ref,
        "subject_kind": subj.kind,
        "lot": {"id": subj.lot.id, "lot_code": subj.lot.lot_code, "expires_on": _iso(subj.lot.expires_on)}
        if subj.lot is not None else None,
        "wos": [{"id": w.id, "number": w.number, "qty": float(w.qty), "qty_completed": float(w.qty_completed),
                 "qty_scrapped": float(w.qty_scrapped), "status": w.status,
                 "release_override": w.release_override} for w in subj.wos],
        "item_revision": revision, "dis": dis,
        "qty_planned": round(sum(float(w.qty) for w in subj.wos), 6), "qty_received": qty_received,
        "qty_good": qty_received, "qty_started": round(started, 6),
        "qty_scrapped": round(sum(float(w.qty_scrapped) for w in subj.wos), 6),
        "first_start": _iso(min(starts)) if starts else None,
        "last_receipt": _iso(max(t.created_at for t in receipts)) if receipts else None,
        "expiry": _iso(subj.lot.expires_on) if subj.lot is not None else None, "sterile": cycle is not None,
        "dhr_required": dhr_required(s, item.id)}
    return {"header": header, "materials": {"lines": materials, "possible_edges": sum(possible.values())},
            "operations": {"operations": ops, "events_total": len(events)},
            "equipment": {"equipment": equipment}, "inspections": inspections, "nonconformance": nonconformance,
            "sterilisation": ster, "labels": labels, "serials": serials, "genealogy": genealogy, "holds": holds}


def lot_codes_of(s: Session, lot_id: str) -> str | None:
    from ..api.mfg.db_models_m2 import MfgLotRow

    lt = s.get(MfgLotRow, lot_id)
    return lt.lot_code if lt is not None else None


def deviation_used_qty(s: Session, d: Any) -> float:
    """Received quantity of the lots / WOs / items in the deviation's scope and window (4.4)."""
    from ..api.mfg.db_models_m2 import MfgInvTransactionRow

    sc = d.scope or {}
    q = select(MfgInvTransactionRow.qty, MfgInvTransactionRow.created_at).where(
        MfgInvTransactionRow.txn_type == "wo_receipt")
    conds = []
    if sc.get("lot_ids"):
        conds.append(MfgInvTransactionRow.lot_id.in_(sc["lot_ids"]))
    if sc.get("wo_ids"):
        conds.append(MfgInvTransactionRow.wo_id.in_(sc["wo_ids"]))
    if sc.get("item_ids") and not conds:
        conds.append(MfgInvTransactionRow.item_id.in_(sc["item_ids"]))
    if not conds:
        return 0.0
    from sqlalchemy import or_

    total = 0.0
    vf = date.fromisoformat(sc["valid_from"]) if sc.get("valid_from") else None
    vt = date.fromisoformat(sc["valid_to"]) if sc.get("valid_to") else None
    for qty, at in s.execute(q.where(or_(*conds))).all():
        d0 = _aware(at).date()
        if (vf is None or d0 >= vf) and (vt is None or d0 <= vt):
            total += float(qty)
    return round(total, 6)


__all__ = ["Subject", "deviation_used_qty", "dhr_required", "load", "resolve", "serial_list"]
