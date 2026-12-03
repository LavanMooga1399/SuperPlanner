"""UDI device records, GS1 parsing and GUDID / Health Canada export files (M10-DESIGN 7.1, 7.5)."""

from __future__ import annotations

from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ....esig import content as C
from ....udi import exports as X
from ....udi import gs1
from ....udi import gudid_rules as R
from ...context import AppContext
from ...db.models import new_id, utcnow
from ...errors import ApiError
from .. import repo
from ..db_models_m10 import LblPrintJobRow, LblTemplateRow, UdiDeviceRecordRow, UdiExportRow
from . import m10_examples
from .common import audit, check_version, read_tx, write_tx
from .m10common import file_out, number, rendition_bytes, rendition_ref

LOCKING_STATUSES = ("printed", "blocked", "reconciled")


def _content(r: UdiDeviceRecordRow) -> dict[str, Any]:
    return {"id": r.id, "packaging_id": r.packaging_id, "item_id": r.item_id, "gtin": r.gtin, "di_kind": r.di_kind,
            "qty_per_package": r.qty_per_package, "contains_gtin": r.contains_gtin, "pi_flags": r.pi_flags,
            "attrs": r.attrs, "commercial_distribution_date": r.commercial_distribution_date}


def _loader(s: Session, record_id: str, lock: bool) -> C.Loaded:
    r = repo.get_row(s, UdiDeviceRecordRow, record_id, what="UDI device record", lock=lock)
    return C.Loaded(r, _content(r), r.row_version, None, [("GTIN", r.gtin), ("Kind", r.di_kind)])


C.register("udi_device", _loader)


def gtin_locked(s: Session, udi_id: str) -> bool:
    return s.execute(select(LblPrintJobRow.id).where(LblPrintJobRow.udi_id == udi_id,
                                                     LblPrintJobRow.status.in_(LOCKING_STATUSES)).limit(1)
                     ).first() is not None


def _level(s: Session, packaging_id: str) -> Any:
    from ..db_models_m8 import MfgItemPackagingRow

    return repo.get_row(s, MfgItemPackagingRow, packaging_id, what="Packaging level")


def record(s: Session, r: UdiDeviceRecordRow) -> dict[str, Any]:
    from ..db_models import MfgItemRow
    from .qa_common import decorate

    it = s.get(MfgItemRow, r.item_id)
    pk = _level(s, r.packaging_id)
    rec = {"id": r.id, "packaging_id": r.packaging_id, "item_id": r.item_id,
           "item_part_number": it.part_number if it else None, "level": pk.level, "gtin": r.gtin,
           "gtin_locked": gtin_locked(s, r.id), "di_kind": r.di_kind, "qty_per_package": r.qty_per_package,
           "contains_gtin": r.contains_gtin, "pi_flags": r.pi_flags, "attrs": r.attrs, "status": r.status,
           "commercial_distribution_date": r.commercial_distribution_date, "row_version": r.row_version,
           "created_at": r.created_at, "updated_at": r.updated_at}
    out = decorate(s, rec, "udi_device", "udi_device", _content(r))
    out.pop("links", None)
    out.pop("attachments", None)
    return out


def list_devices(ctx: AppContext, item_id: str | None, status: str | None) -> dict[str, Any]:
    with read_tx(ctx) as s:
        q = select(UdiDeviceRecordRow)
        if item_id:
            q = q.where(UdiDeviceRecordRow.item_id == item_id)
        if status:
            q = q.where(UdiDeviceRecordRow.status == status)
        rows = s.execute(q.order_by(UdiDeviceRecordRow.item_id, UdiDeviceRecordRow.gtin)).scalars()
        return {"items": [record(s, r) for r in rows]}


def by_level(s: Session, item_id: str, level: str) -> UdiDeviceRecordRow | None:
    from ..db_models_m8 import MfgItemPackagingRow

    pk = s.execute(select(MfgItemPackagingRow).where(MfgItemPackagingRow.item_id == item_id,
                                                     MfgItemPackagingRow.level == level)).scalars().first()
    if pk is None:
        return None
    return s.execute(select(UdiDeviceRecordRow).where(UdiDeviceRecordRow.packaging_id == pk.id)).scalars().first()


def put_device(ctx: AppContext, a: Any, body: Any, if_match: str | None) -> dict[str, Any]:
    """Create or update the DI of a packaging level; the GTIN is locked once labels were printed
    (409 `UDI_GTIN_IN_USE`); any change of an approved record returns it to draft."""
    gtin = gs1.normalise(body.gtin)
    contains = gs1.normalise(body.contains_gtin) if body.contains_gtin else None
    with write_tx(ctx, lock=False) as (s, _):
        pk = _level(s, body.packaging_id)
        r = s.execute(select(UdiDeviceRecordRow).where(UdiDeviceRecordRow.packaging_id == pk.id)
                      .with_for_update()).scalars().first()
        clash = s.execute(select(UdiDeviceRecordRow.id).where(UdiDeviceRecordRow.gtin == gtin,
                                                              UdiDeviceRecordRow.packaging_id != pk.id)).first()
        if clash:
            raise ApiError(409, "MFG_DUPLICATE", f"GTIN {gtin} is already the DI of another packaging level.",
                           {"gtin": gtin, "existing_id": clash[0]})
        vals = {"gtin": gtin, "di_kind": body.di_kind, "qty_per_package": body.qty_per_package,
                "contains_gtin": contains, "pi_flags": body.pi_flags.model_dump(mode="json"),
                "attrs": body.attrs.model_dump(mode="json"),
                "commercial_distribution_date": body.commercial_distribution_date}
        now = utcnow()
        if r is None:
            r = UdiDeviceRecordRow(id=new_id("udi_"), packaging_id=pk.id, item_id=pk.item_id, status="draft",
                                   row_version=1, created_at=now, updated_at=now, **vals)
            s.add(r)
            s.flush()
            audit(s, "udi_device", r.id, "create", {"gtin": gtin})
        else:
            if if_match is not None:
                check_version(r, if_match)
            if r.gtin != gtin and gtin_locked(s, r.id):
                raise ApiError(409, "UDI_GTIN_IN_USE", f"GTIN {r.gtin} is on printed labels and cannot change; "
                               "create a new packaging level instead.", {"gtin": r.gtin})
            before = _content(r)
            changed = any(getattr(r, k) != v for k, v in vals.items())
            for k, v in vals.items():
                setattr(r, k, v)
            if changed:
                if r.status == "approved":
                    r.status = "draft"
                r.row_version += 1
                r.updated_at = now
                s.flush()
                audit(s, "udi_device", r.id, "update", {"version": r.row_version}, before=before, after=_content(r))
        if pk.gtin != gtin:
            pk.gtin = gtin
            pk.row_version += 1
        s.flush()
        return record(s, r)


def parse(code: str) -> dict[str, Any]:
    return gs1.parse(code)


def approve_device(ctx: AppContext, a: Any, udi_id: str, body: Any) -> dict[str, Any]:
    from ...audit_diff import audit_regulated
    from . import esig

    with read_tx(ctx) as s:
        r = repo.get_row(s, UdiDeviceRecordRow, udi_id, what="UDI device record")
        if r.status != "draft":
            raise ApiError(409, "MFG_INVALID_STATE", f"A {r.status} device record cannot be approved.",
                           {"status": r.status})
    auth = esig.authenticate(ctx, a, "udi_device", "approve", body.signature)
    with write_tx(ctx, lock=False) as (s, _):
        r = repo.get_row(s, UdiDeviceRecordRow, udi_id, what="UDI device record", lock=True)
        if r.status != "draft":
            raise ApiError(409, "MFG_INVALID_STATE", f"A {r.status} device record cannot be approved.",
                           {"status": r.status})
        out = esig.sign(s, a, auth, "udi_device", r.id, "approve", body.signature)
        if out.pending is not None:
            return out.pending
        r.status = "approved"
        r.row_version += 1
        r.updated_at = utcnow()
        s.flush()
        audit_regulated(s, "udi_device", r.id, "approve", reason=body.signature.comment if body.signature else
                        "approved", record_version=r.row_version,
                        signature_id=out.signature_ids[-1] if out.signature_ids else None)
        return record(s, r)


# ---------------------------------------------------------------- exports (7.5)

def export_record(s: Session, r: UdiExportRow) -> dict[str, Any]:
    from ..db_models_m10 import DocRenditionRow

    rend = s.get(DocRenditionRow, r.rendition_id) if r.rendition_id else None
    return {"id": r.id, "number": r.number, "kind": r.kind, "params": r.params, "status": r.status,
            "rule_version": r.rule_version, "result": r.result, "rendition": rendition_ref(rend),
            "row_version": r.row_version, "created_at": r.created_at}


def list_exports(ctx: AppContext, limit: int, offset: int) -> dict[str, Any]:
    with read_tx(ctx) as s:
        total = s.execute(select(func.count()).select_from(UdiExportRow)).scalar() or 0
        rows = s.execute(select(UdiExportRow).order_by(UdiExportRow.created_at.desc(), UdiExportRow.id.desc())
                         .limit(limit).offset(offset)).scalars()
        return {"items": [export_record(s, r) for r in rows], "total": total, "limit": limit, "offset": offset}


def create_export(ctx: AppContext, a: Any, body: Any) -> dict[str, Any]:
    from ....integration.jobs import new_run

    with write_tx(ctx, lock=False) as (s, _):
        now = utcnow()
        r = UdiExportRow(id=new_id("uex_"), number=number(s, "UX", UdiExportRow), kind=body.kind,
                         params=body.model_dump(mode="json"), status="queued",
                         rule_version=R.RULE_VERSION if body.kind == "gudid" else R.HC_RULE_VERSION, result=None,
                         rendition_id=None, row_version=1, created_at=now, updated_at=now)
        s.add(r)
        s.flush()
        audit(s, "udi_export", r.id, "create", r.params)
        _rid, job = new_run(s, ctx, "udi_export", r.owner_id, {"export_id": r.id, "actor": a.user_id})
        rec = export_record(s, r)
    ctx.jobs.dispatch(job)
    return rec


def get_export(ctx: AppContext, udi_export_id: str) -> dict[str, Any]:
    with read_tx(ctx) as s:
        return export_record(s, repo.get_row(s, UdiExportRow, udi_export_id, what="UDI export"))


def download_export(ctx: AppContext, a: Any, udi_export_id: str) -> tuple[bytes, str, str]:
    from ..db_models_m10 import DocRenditionRow

    with write_tx(ctx, lock=False) as (s, _):
        r = repo.get_row(s, UdiExportRow, udi_export_id, what="UDI export")
        rend = s.get(DocRenditionRow, r.rendition_id) if r.rendition_id else None
        if rend is None:
            raise ApiError(409, "MFG_INVALID_STATE", "The export file is not ready.", {"status": r.status})
        audit(s, "udi_export", r.id, "download", {"filename": rend.filename}, reason="download")
        return file_out(rendition_bytes(rend), rend.filename, (r.params or {}).get("format", "csv"))


def _template_ais(s: Session, item_id: str, level: str) -> list[dict[str, Any]]:
    """Approved templates assigned to the item/level with the AIs their barcodes encode."""
    from ..db_models_m10 import LblAssignmentRow

    out = []
    codes = {x.template_code for x in s.execute(select(LblAssignmentRow).where(
        LblAssignmentRow.item_id == item_id, LblAssignmentRow.level == level)).scalars()}
    for code in sorted(codes):
        t = s.execute(select(LblTemplateRow).where(LblTemplateRow.code == code, LblTemplateRow.status == "approved")
                      .order_by(LblTemplateRow.version.desc())).scalars().first()
        if t is None:
            continue
        ais: set[str] = set()
        for el in t.elements or []:
            if el.get("kind") == "barcode":
                ais |= set((el.get("barcode") or {}).get("ais") or [])
        out.append({"code": t.code, "version": t.version, "ais": ais})
    return out


def export_rows(s: Session, item_ids: list[str] | None) -> list[dict[str, Any]]:
    from ..db_models import MfgItemRow

    q = select(UdiDeviceRecordRow).where(UdiDeviceRecordRow.status == "approved")
    if item_ids:
        q = q.where(UdiDeviceRecordRow.item_id.in_(item_ids))
    rows = []
    for r in s.execute(q.order_by(UdiDeviceRecordRow.gtin)).scalars():
        it = s.get(MfgItemRow, r.item_id)
        lvl = _level(s, r.packaging_id).level
        rows.append({**_content(r), "status": r.status, "level": lvl, "item_name": (it.description or it.part_number) if it else "",
                     "item_part_number": it.part_number if it else "",
                     "commercial_distribution_date": str(r.commercial_distribution_date or ""),
                     "templates": _template_ais(s, r.item_id, lvl)})
    return rows


def build_export(kind: str, fmt: str, rows: list[dict[str, Any]]) -> tuple[bytes, dict[str, Any]]:
    if kind == "gudid":
        errors, warnings = R.gudid_check(rows)
        out_rows, cols, rv = [R.gudid_row(r) for r in rows], R.GUDID_COLUMNS, R.RULE_VERSION
    else:
        out_rows, errors = R.hc_rows(rows)
        warnings, cols, rv = [], R.HC_COLUMNS, R.HC_RULE_VERSION
    result = {"rows": len(out_rows), "errors": errors, "warnings": warnings}
    data = X.write(fmt, cols, out_rows, {"rule_version": rv, "kind": kind, "errors": errors, "warnings": warnings})
    return data, result


def export_job_body(ctx: AppContext, info: dict[str, Any]) -> dict[str, Any]:
    from .m10common import store_rendition

    p = info.get("params") or {}
    with write_tx(ctx, lock=False) as (s, _):
        r = repo.get_row(s, UdiExportRow, p["export_id"], what="UDI export", lock=True)
        r.status = "running"
        prm = r.params or {}
        fmt = prm.get("format", "csv")
        data, result = build_export(r.kind, fmt, export_rows(s, prm.get("item_ids")))
        rend = store_rendition(s, ctx.settings, entity_type="udi_export", entity_id=r.id, entity_version=1,
                               kind=fmt, filename=f"{r.number}-{r.kind}.{fmt}", data=data,
                               actor=p.get("actor") or "system", meta={"rule_version": r.rule_version})
        r.rendition_id, r.result, r.status = rend.id, result, "completed"
        r.row_version += 1
        r.updated_at = utcnow()
        return {"export_id": r.id, "rows": result["rows"], "errors": len(result["errors"])}


__getattr__ = m10_examples.module_getattr(__name__)
