"""Label templates under ECO, assignments, printers, print jobs, reconciliation and verification (M10-DESIGN 7)."""

from __future__ import annotations

import hashlib
import ipaddress
import socket
from datetime import date
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ....esig import content as C
from ....udi import gs1
from ....udi import labels as L
from ....udi import recon as RC
from ....udi import zpl as Z
from ...context import AppContext
from ...db.models import new_id, utcnow
from ...errors import ApiError
from .. import repo
from ..db_models_m10 import (LblAssignmentRow, LblPrinterRow, LblPrintEventRow, LblPrintJobRow, LblTemplateRow,
                             UdiDeviceRecordRow)
from . import m10_examples
from .common import audit, check_version, read_tx, write_tx
from .m10common import file_out, number

UNBLOCK_ROLES = {"supervisor", "qa_engineer", "qa_approver", "plant_admin", "owner"}


def _now() -> Any:
    return utcnow()


def _bump(r: Any) -> None:
    r.row_version += 1
    r.updated_at = _now()


# ---------------------------------------------------------------- templates (7.2)

def _tdict(t: LblTemplateRow) -> dict[str, Any]:
    return {"code": t.code, "name": t.name, "level": t.level, "width_mm": t.width_mm, "height_mm": t.height_mm,
            "dpi": t.dpi, "languages": list(t.languages or ["en"]), "elements": list(t.elements or [])}


def template_record(s: Session, t: LblTemplateRow) -> dict[str, Any]:
    from ..db_models_m5 import MfgChangeRequestRow

    eco = s.get(MfgChangeRequestRow, t.eco_id) if t.eco_id else None
    try:
        issues = L.validate(_tdict(t))
    except ApiError as exc:
        issues = [{"code": exc.code, "message": exc.message, **exc.details}]
    return {**_tdict(t), "id": t.id, "version": t.version, "status": t.status, "eco_id": t.eco_id,
            "eco_number": eco.number if eco else None, "approved_at": t.approved_at, "supersedes_id": t.supersedes_id,
            "issues": issues, "row_version": t.row_version, "created_at": t.created_at, "updated_at": t.updated_at}


def list_templates(ctx: AppContext, code: str | None, status: str | None, limit: int, offset: int) -> dict[str, Any]:
    with read_tx(ctx) as s:
        q = select(LblTemplateRow)
        if code:
            q = q.where(LblTemplateRow.code == code)
        if status:
            q = q.where(LblTemplateRow.status == status)
        total = s.execute(select(func.count()).select_from(q.subquery())).scalar() or 0
        rows = s.execute(q.order_by(LblTemplateRow.code, LblTemplateRow.version.desc()).limit(limit).offset(offset)
                         ).scalars()
        return {"items": [template_record(s, t) for t in rows], "total": total, "limit": limit, "offset": offset}


def _body_dict(body: Any) -> dict[str, Any]:
    d = body.model_dump(mode="json")
    d["elements"] = [{k: v for k, v in el.items()} for el in d.get("elements") or []]
    return d


def create_template(ctx: AppContext, a: Any, body: Any) -> dict[str, Any]:
    d = _body_dict(body)
    L.validate(d)
    with write_tx(ctx, lock=False) as (s, _):
        if s.execute(select(LblTemplateRow.id).where(LblTemplateRow.code == body.code)).first():
            raise ApiError(409, "MFG_DUPLICATE", f"Template {body.code} exists; create a new version of it.",
                           {"code": body.code})
        now = _now()
        t = LblTemplateRow(id=new_id("lbt_"), version=1, status="draft", eco_id=None, approved_at=None,
                           supersedes_id=None, row_version=1, created_at=now, updated_at=now, **d)
        s.add(t)
        s.flush()
        audit(s, "label_template", t.id, "create", {"code": t.code, "version": 1})
        return template_record(s, t)


def get_template(ctx: AppContext, label_template_id: str) -> dict[str, Any]:
    with read_tx(ctx) as s:
        return template_record(s, repo.get_row(s, LblTemplateRow, label_template_id, what="Label template"))


def update_template(ctx: AppContext, a: Any, label_template_id: str, body: Any, if_match: str | None
                    ) -> dict[str, Any]:
    d = _body_dict(body)
    L.validate(d)
    with write_tx(ctx, lock=False) as (s, _):
        t = repo.get_row(s, LblTemplateRow, label_template_id, what="Label template", lock=True)
        check_version(t, if_match)
        if t.status != "draft":
            raise ApiError(409, "MFG_INVALID_STATE", f"A {t.status} template version cannot be edited; create a new "
                           "version.", {"status": t.status})
        if d["code"] != t.code:
            raise ApiError(422, "VALIDATION_ERROR", "The template code cannot change.",
                           {"errors": [{"loc": ["body", "code"], "msg": "immutable", "type": "value_error"}]})
        before = _tdict(t)
        for k, v in d.items():
            setattr(t, k, v)
        _bump(t)
        s.flush()
        audit(s, "label_template", t.id, "update", {"version": t.row_version}, before=before, after=_tdict(t))
        return template_record(s, t)


def new_version(ctx: AppContext, a: Any, label_template_id: str) -> dict[str, Any]:
    with write_tx(ctx, lock=False) as (s, _):
        src = repo.get_row(s, LblTemplateRow, label_template_id, what="Label template")
        open_ = s.execute(select(LblTemplateRow).where(LblTemplateRow.code == src.code,
                                                       LblTemplateRow.status.in_(("draft", "in_change")))
                          ).scalars().first()
        if open_ is not None:
            raise ApiError(409, "MFG_INVALID_STATE", f"Version {open_.version} of {src.code} is still {open_.status}.",
                           {"id": open_.id, "status": open_.status})
        top = s.execute(select(func.max(LblTemplateRow.version)).where(LblTemplateRow.code == src.code)).scalar()
        now = _now()
        t = LblTemplateRow(id=new_id("lbt_"), version=int(top or 0) + 1, status="draft", eco_id=None,
                           approved_at=None, supersedes_id=None, row_version=1, created_at=now, updated_at=now,
                           **_tdict(src))
        s.add(t)
        s.flush()
        audit(s, "label_template", t.id, "create", {"code": t.code, "version": t.version, "from": src.id})
        return template_record(s, t)


def _real_data(s: Session, item_id: str | None, lot_id: str | None, level: str | None) -> dict[str, Any]:
    from ..db_models import MfgItemRow
    from ..db_models_m2 import MfgLotRow
    from .m2util import plant
    from .udi import by_level

    d: dict[str, Any] = {}
    if item_id:
        it = repo.get_row(s, MfgItemRow, item_id, what="Item")
        d.update({"item.name": it.description or it.part_number, "item.part_number": it.part_number,
                  "item.description": it.description or ""})
        u = by_level(s, item_id, level) if level else None
        if u is not None:
            a = u.attrs or {}
            d.update({"udi.gtin": u.gtin, "udi.brand": a.get("brand", ""), "udi.catalog_no": a.get("catalog_no", ""),
                      "udi.qty_per_package": str(u.qty_per_package)})
            d["_expiry_required"] = bool((u.pi_flags or {}).get("expiry"))
    if lot_id:
        lot = repo.get_row(s, MfgLotRow, lot_id, what="Lot")
        d.update({"lot.number": lot.lot_code, "lot.expiry": lot.expires_on.isoformat() if lot.expires_on else None,
                  "lot.mfg_date": lot.received_on.isoformat() if lot.received_on else None})
    p = plant(s)
    d.update({"plant.name": p.name, "plant.address": str((p.attributes or {}).get("address") or "")})
    return d


def preview_svg(ctx: AppContext, label_template_id: str, item_id: str | None, lot_id: str | None,
                lang: str | None) -> str:
    with read_tx(ctx) as s:
        t = repo.get_row(s, LblTemplateRow, label_template_id, what="Label template")
        data = {**L.SAMPLE, **{k: v for k, v in _real_data(s, item_id, lot_id, t.level).items() if v is not None}}
        data.pop("_expiry_required", None)
        return L.svg(_tdict(t), data, specimen=True, lang=lang)


# ---------------------------------------------------------------- ECO integration (7.2)

def eco_add(s: Session, r: Any, inp: Any) -> None:
    from ..db_models_m5 import MfgChangeRequestItemRow, MfgChangeRequestRow

    t = repo.get_row(s, LblTemplateRow, inp.doc_id, what="Label template", lock=True)
    if t.status != "draft":
        if t.status == "in_change" and t.eco_id and t.eco_id != r.id:
            other = s.get(MfgChangeRequestRow, t.eco_id)
            raise ApiError(409, "ECO_DOC_LOCKED", f"This template version is already part of "
                           f"{other.number if other else t.eco_id}.", {"cr_id": t.eco_id})
        raise ApiError(422, "VALIDATION_ERROR", f"Only draft templates can be part of a change request (it is "
                       f"{t.status}).", {"errors": [{"loc": ["body", "doc_id"], "msg": "not a draft",
                                                     "type": "value_error"}]})
    L.validate(_tdict(t))
    if s.execute(select(MfgChangeRequestItemRow.id).where(MfgChangeRequestItemRow.cr_id == r.id,
                                                          MfgChangeRequestItemRow.doc_id == t.id)).first():
        raise ApiError(409, "MFG_DUPLICATE", "This document is already part of the change request.", {"doc_id": t.id})
    sup = s.execute(select(LblTemplateRow.id).where(LblTemplateRow.code == t.code, LblTemplateRow.status == "approved")
                    .order_by(LblTemplateRow.version.desc())).scalars().first()
    s.add(MfgChangeRequestItemRow(id=new_id("eci_"), cr_id=r.id, doc_type="label", doc_id=t.id,
                                  supersedes_doc_id=inp.supersedes_doc_id or sup,
                                  disposition=inp.disposition.model_dump()))
    t.status, t.eco_id = "in_change", r.id
    _bump(t)


def eco_unlock(s: Session, r: Any, item: Any) -> None:
    t = s.get(LblTemplateRow, item.doc_id)
    if t is not None and t.status == "in_change" and t.eco_id == r.id:
        t.status, t.eco_id = "draft", None
        _bump(t)


def eco_implement(s: Session, r: Any, item: Any, eff: date | None) -> dict[str, Any]:
    t = s.get(LblTemplateRow, item.doc_id, with_for_update=True)
    if t is None or t.status != "in_change" or t.eco_id != r.id:
        raise ApiError(409, "MFG_INVALID_STATE", "The template version is no longer part of this change request.",
                       {"doc_id": item.doc_id})
    prev = list(s.execute(select(LblTemplateRow).where(LblTemplateRow.code == t.code,
                                                       LblTemplateRow.status == "approved",
                                                       LblTemplateRow.id != t.id)).scalars())
    for p in prev:
        p.status = "obsolete"
        _bump(p)
    t.status, t.approved_at = "approved", _now()
    t.supersedes_id = item.supersedes_doc_id or (prev[0].id if prev else None)
    _bump(t)
    audit(s, "label_template", t.id, "approve", {"eco": r.number, "superseded": [p.id for p in prev]},
          reason=f"implemented by {r.number}")
    return {"doc_type": "label", "doc_id": t.id, "superseded": [p.id for p in prev]}


def effective_template(s: Session, code: str, today: date) -> LblTemplateRow | None:
    """The approved version in force today: ECO effectivity date (when set) decides between a new version and the
    one it superseded (an `obsolete` version stays in force until the new one's date)."""
    from ..db_models_m5 import MfgChangeRequestRow

    rows = s.execute(select(LblTemplateRow).where(LblTemplateRow.code == code,
                                                  LblTemplateRow.status.in_(("approved", "obsolete")),
                                                  LblTemplateRow.approved_at.is_not(None))
                     .order_by(LblTemplateRow.version.desc())).scalars()
    for t in rows:
        eco = s.get(MfgChangeRequestRow, t.eco_id) if t.eco_id else None
        d = (eco.effectivity or {}).get("date") if eco is not None else None
        if d and date.fromisoformat(str(d)) > today:
            continue
        return t
    return None


# ---------------------------------------------------------------- assignments and printers

def _assignment(a: LblAssignmentRow) -> dict[str, Any]:
    return {"item_id": a.item_id, "level": a.level, "customer": a.customer, "template_code": a.template_code}


def list_assignments(ctx: AppContext, item_id: str | None) -> dict[str, Any]:
    with read_tx(ctx) as s:
        q = select(LblAssignmentRow)
        if item_id:
            q = q.where(LblAssignmentRow.item_id == item_id)
        rows = s.execute(q.order_by(LblAssignmentRow.item_id, LblAssignmentRow.level,
                                    LblAssignmentRow.customer.nulls_first())).scalars()
        return {"items": [_assignment(x) for x in rows]}


def put_assignments(ctx: AppContext, a: Any, body: Any) -> dict[str, Any]:
    """Replace the assignments of every item named in the body."""
    from ..db_models import MfgItemRow

    with write_tx(ctx, lock=False) as (s, _):
        items = sorted({r.item_id for r in body.rows})
        for i in items:
            repo.get_row(s, MfgItemRow, i, what="Item")
        keys = set()
        for r in body.rows:
            k = (r.item_id, r.level, r.customer or None)
            if k in keys:
                raise ApiError(422, "VALIDATION_ERROR", "Duplicate assignment row.",
                               {"errors": [{"loc": ["body", "rows"], "msg": f"duplicate {k}", "type": "value_error"}]})
            keys.add(k)
        for old in s.execute(select(LblAssignmentRow).where(LblAssignmentRow.item_id.in_(items or ["-"]))).scalars():
            s.delete(old)
        s.flush()
        now = _now()
        for r in body.rows:
            s.add(LblAssignmentRow(id=new_id("lba_"), item_id=r.item_id, level=r.level, customer=r.customer or None,
                                   template_code=r.template_code, row_version=1, created_at=now, updated_at=now))
        s.flush()
        audit(s, "label_assignment", None, "update", {"items": items, "rows": len(body.rows)}, reason="assignments")
        rows = s.execute(select(LblAssignmentRow).where(LblAssignmentRow.item_id.in_(items or ["-"]))
                         .order_by(LblAssignmentRow.item_id, LblAssignmentRow.level)).scalars()
        return {"items": [_assignment(x) for x in rows]}


def _printer(p: LblPrinterRow) -> dict[str, Any]:
    return {"id": p.id, "code": p.code, "name": p.name, "kind": p.kind, "host": p.host, "port": p.port, "dpi": p.dpi,
            "line_id": p.line_id, "active": p.active, "row_version": p.row_version, "created_at": p.created_at,
            "updated_at": p.updated_at}


def list_printers(ctx: AppContext) -> dict[str, Any]:
    with read_tx(ctx) as s:
        return {"items": [_printer(p) for p in s.execute(select(LblPrinterRow).order_by(LblPrinterRow.code))
                          .scalars()]}


def create_printer(ctx: AppContext, a: Any, body: Any) -> dict[str, Any]:
    with write_tx(ctx, lock=False) as (s, _):
        if s.execute(select(LblPrinterRow.id).where(LblPrinterRow.code == body.code)).first():
            raise ApiError(409, "MFG_DUPLICATE", f"Printer {body.code} exists.", {"code": body.code})
        now = _now()
        p = LblPrinterRow(id=new_id("lpr_"), row_version=1, created_at=now, updated_at=now,
                          **body.model_dump(mode="json"))
        s.add(p)
        s.flush()
        audit(s, "printer", p.id, "create", {"code": p.code})
        return _printer(p)


def update_printer(ctx: AppContext, a: Any, printer_id: str, body: Any, if_match: str | None) -> dict[str, Any]:
    with write_tx(ctx, lock=False) as (s, _):
        p = repo.get_row(s, LblPrinterRow, printer_id, what="Printer", lock=True)
        check_version(p, if_match)
        before = _printer(p)
        for k, v in body.model_dump(mode="json").items():
            setattr(p, k, v)
        _bump(p)
        s.flush()
        audit(s, "printer", p.id, "update", {"version": p.row_version}, before=before, after=_printer(p))
        return _printer(p)


# ---------------------------------------------------------------- print jobs (7.3, 7.4)

def _events(s: Session, job_id: str) -> list[LblPrintEventRow]:
    return list(s.execute(select(LblPrintEventRow).where(LblPrintEventRow.job_id == job_id)
                          .order_by(LblPrintEventRow.at, LblPrintEventRow.id)).scalars())


def _ev(e: LblPrintEventRow) -> dict[str, Any]:
    return {"id": e.id, "job_id": e.job_id, "kind": e.kind, "qty": e.qty, "serials": e.serials,
            "position": e.position, "scan": e.scan, "result": e.result, "mismatch": e.mismatch, "reason": e.reason,
            "actor_id": e.actor_id, "at": e.at, "client_event_id": e.client_event_id or e.id}


def _job_content(j: LblPrintJobRow) -> dict[str, Any]:
    return {"id": j.id, "number": j.number, "data_sha256": j.data_sha256, "qty": j.qty, "status": j.status,
            "totals": j.totals, "explanation": j.recon_explanation}


def _loader(s: Session, record_id: str, lock: bool) -> C.Loaded:
    j = repo.get_row(s, LblPrintJobRow, record_id, what="Print job", lock=lock)
    return C.Loaded(j, _job_content(j), j.row_version, None, [("Print job", j.number),
                                                               ("Difference", str((j.totals or {}).get("diff")))])


C.register("label_job", _loader)


def job_record(s: Session, j: LblPrintJobRow) -> dict[str, Any]:
    from ..db_models import MfgItemRow
    from ..db_models_m2 import MfgLotRow
    from . import esig

    evs = _events(s, j.id)
    t = s.get(LblTemplateRow, j.template_id)
    it = s.get(MfgItemRow, j.item_id)
    lot = s.get(MfgLotRow, j.lot_id)
    u = s.get(UdiDeviceRecordRow, j.udi_id)
    d = dict(j.data or {})
    return {"id": j.id, "number": j.number, "item_id": j.item_id, "item_part_number": it.part_number if it else None,
            "level": j.level, "udi_id": j.udi_id, "gtin": u.gtin if u else d.get("udi.gtin"), "lot_id": j.lot_id,
            "lot_code": lot.lot_code if lot else None, "wo_id": j.wo_id, "template_id": j.template_id,
            "template_code": t.code if t else "", "template_version": t.version if t else 0, "qty": j.qty,
            "serials": j.serials, "data": d, "data_sha256": j.data_sha256, "element_string": d.get("_element", ""),
            "hri": d.get("udi.hri", ""), "output": j.output, "target": j.target, "printer_id": j.printer_id,
            "status": j.status, "totals": j.totals, "recon_explanation": j.recon_explanation,
            "reconciled_at": j.reconciled_at, "verify": RC.verify_state([_ev(e) for e in evs]),
            "events": [_ev(e) for e in evs], "signatures": esig.manifests(s, "label_job", j.id),
            "row_version": j.row_version, "created_at": j.created_at, "updated_at": j.updated_at}


def list_jobs(ctx: AppContext, lot_id: str | None, wo_id: str | None, status: str | None, limit: int, offset: int
              ) -> dict[str, Any]:
    with read_tx(ctx) as s:
        q = select(LblPrintJobRow)
        if lot_id:
            q = q.where(LblPrintJobRow.lot_id == lot_id)
        if wo_id:
            q = q.where(LblPrintJobRow.wo_id == wo_id)
        if status:
            q = q.where(LblPrintJobRow.status == status)
        total = s.execute(select(func.count()).select_from(q.subquery())).scalar() or 0
        rows = s.execute(q.order_by(LblPrintJobRow.created_at.desc(), LblPrintJobRow.id.desc()).limit(limit)
                         .offset(offset)).scalars()
        return {"items": [job_record(s, j) for j in rows], "total": total, "limit": limit, "offset": offset}


def _template_for(s: Session, item_id: str, level: str, customer: str | None) -> LblTemplateRow:
    from .m2util import today

    rows = list(s.execute(select(LblAssignmentRow).where(LblAssignmentRow.item_id == item_id,
                                                         LblAssignmentRow.level == level)).scalars())
    pick = next((x for x in rows if customer and x.customer == customer), None) or \
        next((x for x in rows if not x.customer), None)
    t = effective_template(s, pick.template_code, today(s)) if pick else None
    if t is None:
        raise ApiError(422, "LBL_NO_APPROVED_TEMPLATE", "No approved label template is assigned to this item and "
                       "level (effective today).", {"item_id": item_id, "level": level, "customer": customer,
                                                    "template_code": pick.template_code if pick else None})
    return t


def _check_modules(t: dict[str, Any], dpi: int) -> None:
    L.validate({**t}, dpi)


def create_job(ctx: AppContext, a: Any, body: Any) -> dict[str, Any]:
    from ..db_models_m2 import MfgLotRow
    from ..db_models_m4 import MfgUnitSerialRow
    from ..db_models_m7 import QaInspectionLotRow
    from .udi import by_level

    with write_tx(ctx, lock=False) as (s, _):
        lot = repo.get_row(s, MfgLotRow, body.lot_id, what="Lot")
        if lot.item_id != body.item_id:
            raise ApiError(422, "VALIDATION_ERROR", "The lot is of another item.",
                           {"errors": [{"loc": ["body", "lot_id"], "msg": "other item", "type": "value_error"}]})
        if s.execute(select(QaInspectionLotRow.id).where(QaInspectionLotRow.lot_id == lot.id,
                                                         QaInspectionLotRow.decision == "reject")).first():
            raise ApiError(409, "LBL_LOT_REJECTED", f"Lot {lot.lot_code} was rejected; no labels are issued.",
                           {"lot_id": lot.id})
        u = by_level(s, body.item_id, body.level)
        if u is None or u.status != "approved":
            raise ApiError(422, "UDI_NOT_APPROVED", "The device identifier of this packaging level is not approved.",
                           {"item_id": body.item_id, "level": body.level, "status": u.status if u else None})
        t = _template_for(s, body.item_id, body.level, body.customer)
        printer = None
        if body.target == "printer":
            printer = repo.get_row(s, LblPrinterRow, body.printer_id, what="Printer")
            if not printer.active or printer.kind != "zpl_raw":
                raise ApiError(422, "VALIDATION_ERROR", "The printer is not an active ZPL printer.",
                               {"errors": [{"loc": ["body", "printer_id"], "msg": "not usable",
                                            "type": "value_error"}]})
        td = _tdict(t)
        _check_modules(td, printer.dpi if printer else t.dpi)
        pi = u.pi_flags or {}
        serials = None
        qty = body.qty
        if pi.get("serial"):
            if not body.wo_id:
                raise ApiError(422, "VALIDATION_ERROR", "Serialized devices print from a work order's serials.",
                               {"errors": [{"loc": ["body", "wo_id"], "msg": "required", "type": "value_error"}]})
            serials = sorted(s.execute(select(MfgUnitSerialRow.serial).where(MfgUnitSerialRow.wo_id == body.wo_id))
                             .scalars())
            if not serials:
                raise ApiError(422, "VALIDATION_ERROR", "The work order has no serials.", {"wo_id": body.wo_id})
            qty = len(serials)
        data = {k: v for k, v in _real_data(s, body.item_id, lot.id, body.level).items() if v is not None}
        data["_expiry_required"] = bool(pi.get("expiry"))
        ais = sorted({ai for el in td["elements"] if el["kind"] == "barcode" for ai in el["barcode"]["ais"]}) or \
            ["01", "17", "10"]
        vals = L.ai_values({**data, "serial": serials[0] if serials else None}, ais,
                           expiry_required=bool(pi.get("expiry")))
        if pi.get("expiry") and not data.get("lot.expiry"):
            raise ApiError(422, "UDI_EXPIRY_MISSING", "The lot has no expiry date but the device label needs one.",
                           {"lot_id": lot.id})
        data["udi.hri"] = gs1.hri(vals)
        data["_element"] = gs1.element_string(vals)
        data["_ais"] = ais
        data_sha = hashlib.sha256(C.canonical({"data": data, "serials": serials,
                                               "template": t.id}).encode()).hexdigest()
        now = _now()
        j = LblPrintJobRow(id=new_id("lpj_"), number=number(s, "LP", LblPrintJobRow), item_id=body.item_id,
                           level=body.level, udi_id=u.id, lot_id=lot.id, wo_id=body.wo_id, template_id=t.id, qty=qty,
                           serials=serials, data=data, data_sha256=data_sha, output=body.output, target=body.target,
                           printer_id=body.printer_id, status="issued", totals=RC.totals(qty, []),
                           recon_explanation=None, reconciled_at=None, row_version=1, created_at=now, updated_at=now)
        s.add(j)
        s.flush()
        _add_event(s, j, a.user_id, "issued", qty, client_event_id=f"{j.id}:issued")
        audit(s, "print_job", j.id, "create", {"number": j.number, "qty": qty, "template": f"{t.code} v{t.version}"})
        _touch(s, j)
        return job_record(s, j)


def get_job(ctx: AppContext, print_job_id: str) -> dict[str, Any]:
    with read_tx(ctx) as s:
        return job_record(s, repo.get_row(s, LblPrintJobRow, print_job_id, what="Print job"))


def _add_event(s: Session, j: LblPrintJobRow, actor: str, kind: str, qty: int, *, client_event_id: str,
               **kw: Any) -> LblPrintEventRow:
    e = LblPrintEventRow(id=new_id("lpe_"), job_id=j.id, kind=kind, qty=qty, serials=kw.get("serials"),
                         position=kw.get("position"), scan=kw.get("scan"), result=kw.get("result"),
                         mismatch=kw.get("mismatch"), reason=kw.get("reason"), actor_id=actor, at=_now(),
                         client_event_id=client_event_id)
    s.add(e)
    s.flush()
    j.totals = RC.totals(j.qty, [_ev(x) for x in _events(s, j.id) if x.kind != "issued"])
    return e


def _touch(s: Session, j: LblPrintJobRow) -> None:
    from .dhr import touch

    touch(s, lot_ids=[j.lot_id], reason=f"label job {j.number}")


def _labels_of(j: LblPrintJobRow, qty: int | None = None) -> list[tuple[dict[str, Any], int]]:
    base = {k: v for k, v in (j.data or {}).items()}
    if j.serials:
        sel = j.serials[:qty] if qty else j.serials
        return [({**base, "serial": sn}, 1) for sn in sel]
    return [(base, qty or j.qty)]


def render_output(s: Session, j: LblPrintJobRow, qty: int | None = None, dpi: int | None = None) -> tuple[bytes, str]:
    t = s.get(LblTemplateRow, j.template_id)
    td = _tdict(t)
    labels = _labels_of(j, qty)
    if j.output == "zpl":
        return Z.job(td, labels, dpi or t.dpi).encode("utf-8"), "zpl"
    pages = [d for d, _n in labels]                       # copies of one data set: printer quantity
    data, _w = L.pdf(td, pages, title=f"{j.number} labels", created_at=j.created_at, content_sha256=j.data_sha256)
    return data, "pdf"


def output(ctx: AppContext, a: Any, print_job_id: str, reprint_reason: str | None, qty: int | None
           ) -> tuple[bytes, str, str]:
    """First output: the file (the operator confirms the printed count with a `printed` event; printer targets are
    sent by the `label_send` job). After printing, an output is a reprint: reason required, `reprint` event."""
    from ....integration.jobs import new_run

    job = None
    with write_tx(ctx, lock=False) as (s, _):
        j = repo.get_row(s, LblPrintJobRow, print_job_id, what="Print job", lock=True)
        if j.status == "blocked":
            raise ApiError(409, "LBL_JOB_BLOCKED", "A verification mismatch blocks this job until a supervisor "
                           "unblocks it.", {"status": j.status})
        if j.status in ("void", "reconciled"):
            raise ApiError(409, "MFG_INVALID_STATE", f"A {j.status} job prints nothing.", {"status": j.status})
        reprint = j.status == "printed"
        if reprint:
            if not reprint_reason:
                raise ApiError(422, "VALIDATION_ERROR", "A reprint needs a reason.",
                               {"errors": [{"loc": ["query", "reprint_reason"], "msg": "required",
                                            "type": "value_error"}]})
            n = qty or j.qty
            _add_event(s, j, a.user_id, "reprint", n, reason=reprint_reason,
                       client_event_id=f"rp:{new_id('')}")
            _bump(j)
        printer = s.get(LblPrinterRow, j.printer_id) if j.printer_id else None
        data, kind = render_output(s, j, qty if reprint else None, printer.dpi if printer else None)
        audit(s, "print_job", j.id, "reprint" if reprint else "output", {"qty": qty, "reason": reprint_reason,
                                                                         "format": kind}, reason=reprint_reason or
              "output")
        if j.target == "printer" and not reprint:
            _rid, job = new_run(s, ctx, "label_send", j.owner_id, {"job_id": j.id, "actor": a.user_id})
        if reprint:
            _touch(s, j)
        name = f"{j.number}{'-reprint' if reprint else ''}.{kind}"
    if job is not None:
        ctx.jobs.dispatch(job)
    return file_out(data, name, kind)


def _get_event(s: Session, cid: str) -> LblPrintEventRow | None:
    return s.execute(select(LblPrintEventRow).where(LblPrintEventRow.client_event_id == cid)).scalars().first()


def add_event(ctx: AppContext, a: Any, print_job_id: str, body: Any) -> dict[str, Any]:
    with write_tx(ctx, lock=False) as (s, _):
        j = repo.get_row(s, LblPrintJobRow, print_job_id, what="Print job", lock=True)
        prior = _get_event(s, body.client_event_id)
        if prior is not None:                                 # idempotent replay
            return job_record(s, j)
        if j.status in ("void", "reconciled"):
            raise ApiError(409, "MFG_INVALID_STATE", f"A {j.status} job takes no events.", {"status": j.status})
        k = body.kind
        if k == "unblock":
            roles = set(getattr(a.p, "roles", []) or [])
            if not (getattr(a.p, "is_owner", False) or roles & UNBLOCK_ROLES):
                raise ApiError(403, "FORBIDDEN", "A supervisor unblocks a job.", {})
            if j.status != "blocked":
                raise ApiError(409, "MFG_INVALID_STATE", "The job is not blocked.", {"status": j.status})
            if not body.reason:
                raise ApiError(422, "VALIDATION_ERROR", "Unblocking needs a reason (wrong labels destroyed).",
                               {"errors": [{"loc": ["body", "reason"], "msg": "required", "type": "value_error"}]})
            prev = [e for e in _events(s, j.id) if e.kind in ("printed", "reprint")]
            j.status = "printed" if prev else "issued"
        else:
            if j.status == "blocked" and k in ("printed", "reprint"):
                raise ApiError(409, "LBL_JOB_BLOCKED", "A verification mismatch blocks this job.", {})
            if k == "reprint" and not body.reason:
                raise ApiError(422, "VALIDATION_ERROR", "A reprint needs a reason.",
                               {"errors": [{"loc": ["body", "reason"], "msg": "required", "type": "value_error"}]})
            if k == "printed" and j.status == "issued":
                j.status = "printed"
            elif k in ("used", "destroyed", "retained", "reprint") and j.status == "issued":
                raise ApiError(409, "MFG_INVALID_STATE", "Confirm the printed count first.", {"status": j.status})
        _add_event(s, j, a.user_id, k, body.qty, serials=body.serials, reason=body.reason,
                   client_event_id=body.client_event_id)
        _bump(j)
        s.flush()
        audit(s, "print_job", j.id, k, {"qty": body.qty, "reason": body.reason}, reason=body.reason or k)
        _touch(s, j)
        return job_record(s, j)


def verify(ctx: AppContext, a: Any, print_job_id: str, body: Any) -> dict[str, Any]:
    with write_tx(ctx, lock=False) as (s, _):
        j = repo.get_row(s, LblPrintJobRow, print_job_id, what="Print job", lock=True)
        prior = _get_event(s, body.client_event_id)
        parsed = gs1.parse(body.scan)
        if prior is None:
            if j.status in ("void", "issued", "reconciled"):     # a signed reconciliation is never reopened
                raise ApiError(409, "MFG_INVALID_STATE", f"A {j.status} job cannot be verified.", {"status": j.status})
            diff = RC.compare(parsed, j.data or {}, j.serials)
            res = "mismatch" if diff else "match"
            _add_event(s, j, a.user_id, "verify", 0, position=body.position, scan=body.scan[:400], result=res,
                       mismatch=diff or None, client_event_id=body.client_event_id)
            if diff:
                j.status = "blocked"
            _bump(j)
            s.flush()
            audit(s, "print_job", j.id, "verify", {"position": body.position, "result": res}, reason="verify")
            if diff:
                _touch(s, j)
        else:
            res, diff = prior.result or "match", prior.mismatch or {}
        return {"result": res, "mismatch": diff, "parsed": parsed, "job": job_record(s, j)}


def reconcile(ctx: AppContext, a: Any, print_job_id: str, body: Any) -> dict[str, Any]:
    from ...audit_diff import audit_regulated
    from . import esig
    from .qa_common import settings_of

    def checks(s: Session) -> tuple[LblPrintJobRow, bool]:
        j = repo.get_row(s, LblPrintJobRow, print_job_id, what="Print job", lock=True)
        if j.status == "blocked":
            raise ApiError(409, "LBL_JOB_BLOCKED", "A verification mismatch blocks this job.", {})
        if j.status != "printed":
            raise ApiError(409, "MFG_INVALID_STATE", f"A {j.status} job cannot be reconciled.", {"status": j.status})
        st = settings_of(s)
        v = RC.verify_state([_ev(e) for e in _events(s, j.id)])
        if st.label_verify_first_last and not (v["first"] and v["last"]):
            missing = [p for p in ("first", "last") if not v[p]]
            raise ApiError(409, "LBL_VERIFY_REQUIRED", f"Scan the {' and '.join(missing)} label(s) first.",
                           {"missing": missing})
        over = abs(int((j.totals or {}).get("diff", 0))) > st.label_recon_tolerance
        if over and not (body.explanation or "").strip():
            raise ApiError(422, "LBL_RECON_EXPLANATION", "The difference needs an explanation and a signature.",
                           {"diff": (j.totals or {}).get("diff")})
        return j, over

    with read_tx(ctx) as s:
        _j, over = checks(s)
    auth = esig.authenticate(ctx, a, "label_job", "reconcile", body.signature, force=over)
    with write_tx(ctx, lock=False) as (s, _):
        j, over = checks(s)
        out = esig.sign(s, a, auth, "label_job", j.id, "reconcile", body.signature, force=over,
                        params={"diff": (j.totals or {}).get("diff"), "explanation": body.explanation})
        if out.pending is not None:
            return out.pending
        j.status, j.reconciled_at = "reconciled", _now()
        j.recon_explanation = (body.explanation or None) if body.explanation else None
        _bump(j)
        s.flush()
        audit_regulated(s, "print_job", j.id, "reconcile", reason=body.explanation or "reconciled",
                        record_version=j.row_version, details={"totals": j.totals},
                        signature_id=out.signature_ids[-1] if out.signature_ids else None)
        _touch(s, j)
        return job_record(s, j)


def void_job(ctx: AppContext, a: Any, print_job_id: str, body: Any) -> dict[str, Any]:
    with write_tx(ctx, lock=False) as (s, _):
        j = repo.get_row(s, LblPrintJobRow, print_job_id, what="Print job", lock=True)
        if j.status != "issued":
            raise ApiError(409, "MFG_INVALID_STATE", "Only a job that was not printed can be voided.",
                           {"status": j.status})
        j.status = "void"
        _bump(j)
        s.flush()
        audit(s, "print_job", j.id, "void", {"reason": body.reason}, reason=body.reason)
        _touch(s, j)
        return job_record(s, j)


# ---------------------------------------------------------------- label_send (worker)

def _check_host(host: str, allow_private: bool) -> list[str]:
    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise ApiError(422, "LBL_PRINTER_UNREACHABLE", f"Printer host {host!r} does not resolve.", {}) from exc
    ips = sorted({i[4][0] for i in infos})
    if not allow_private:
        bad = [ip for ip in ips if not ipaddress.ip_address(ip).is_global]
        if bad:
            raise ApiError(422, "INT_URL_NOT_ALLOWED", "Printers on private addresses need "
                           "INTEGRATION_ALLOW_PRIVATE_TARGETS.", {"addresses": bad})
    return ips


def send_job_body(ctx: AppContext, info: dict[str, Any]) -> dict[str, Any]:
    """Write the job's ZPL to host:port (raw 9100); success records `printed` with the job quantity."""
    p = info.get("params") or {}
    with read_tx(ctx) as s:
        j = repo.get_row(s, LblPrintJobRow, p["job_id"], what="Print job")
        pr = repo.get_row(s, LblPrinterRow, j.printer_id, what="Printer")
        data, _k = render_output(s, j, None, pr.dpi)
        host, port = pr.host, pr.port
    ips = _check_host(host, bool(ctx.settings.integration_allow_private_targets))
    with socket.create_connection((ips[0], port), timeout=10) as sock:
        sock.sendall(data)
    with write_tx(ctx, lock=False) as (s, _):
        j = repo.get_row(s, LblPrintJobRow, p["job_id"], what="Print job", lock=True)
        if j.status == "issued":
            _add_event(s, j, p.get("actor") or "system", "printed", j.qty, client_event_id=f"{j.id}:sent")
            j.status = "printed"
            _bump(j)
            _touch(s, j)
    return {"job_id": p["job_id"], "bytes": len(data), "printer": host}


__getattr__ = m10_examples.module_getattr(__name__)
