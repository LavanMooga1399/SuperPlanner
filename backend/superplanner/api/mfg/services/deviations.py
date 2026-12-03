"""Deviations (M10-DESIGN 4.4): planned deviations approved (signed `deviation.approve`) before use, unplanned ones
created from a DHR exception or an NCR; scope by item / lot / WO, date window and max qty (counted from receipts);
close with an outcome. System of record switch as CAPA (`deviation_sor`: external = reference only)."""

from __future__ import annotations

from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ....dhr.load import deviation_used_qty
from ....esig import content as C
from ....qa.deviation import risk_score
from ...context import AppContext
from ...db.models import new_id, utcnow
from ...errors import ApiError
from .. import repo
from ..db_models_m10 import QaDeviationRow
from . import m10_examples
from .common import check_version, read_tx, write_tx
from .m10common import number


def _content(r: QaDeviationRow) -> dict[str, Any]:
    return {"id": r.id, "number": r.number, "kind": r.kind, "title": r.title, "description": r.description,
            "scope": r.scope, "risk": r.risk, "ncr_id": r.ncr_id, "capa_id": r.capa_id, "status": r.status}


def _loader(s: Session, record_id: str, lock: bool) -> C.Loaded:
    r = repo.get_row(s, QaDeviationRow, record_id, what="Deviation", lock=lock)
    return C.Loaded(r, _content(r), r.row_version, r.author_id, [("Deviation", r.number), ("Title", r.title),
                                                                  ("Kind", r.kind)])


C.register("deviation", _loader)


def _sor(s: Session) -> str:
    from .qa_common import settings_of

    return settings_of(s).deviation_sor


def record(s: Session, r: QaDeviationRow) -> dict[str, Any]:
    from .qa_common import decorate

    rec = {"id": r.id, "number": r.number, "kind": r.kind, "title": r.title, "description": r.description,
           "scope": r.scope, "risk": r.risk, "risk_score": risk_score(r.risk or {}), "status": r.status,
           "ncr_id": r.ncr_id, "capa_id": r.capa_id, "author_id": r.author_id, "approved_at": r.approved_at,
           "closed_at": r.closed_at, "outcome": r.outcome, "external_ref": r.external_ref, "sor": _sor(s),
           "used_qty": deviation_used_qty(s, r), "row_version": r.row_version, "created_at": r.created_at,
           "updated_at": r.updated_at}
    return decorate(s, rec, "deviation", "deviation", _content(r))


def _check(s: Session, body: Any) -> None:
    from ..db_models import MfgItemRow
    from ..db_models_m2 import MfgLotRow, MfgWorkOrderRow
    from ..db_models_m7 import QaCapaRow, QaNcrRow
    from .common import unknown_ref

    for k, model, ids in (("item_ids", MfgItemRow, body.scope.item_ids), ("lot_ids", MfgLotRow, body.scope.lot_ids),
                          ("wo_ids", MfgWorkOrderRow, body.scope.wo_ids)):
        found = set(s.execute(select(model.id).where(model.id.in_(ids or ["-"]))).scalars())
        for i in ids:
            if i not in found:
                raise unknown_ref(["body", "scope", k], i)
    if body.ncr_id and s.get(QaNcrRow, body.ncr_id) is None:
        raise unknown_ref(["body", "ncr_id"], body.ncr_id, "NCR")
    if body.capa_id and s.get(QaCapaRow, body.capa_id) is None:
        raise unknown_ref(["body", "capa_id"], body.capa_id, "CAPA")


def list_deviations(ctx: AppContext, status: str | None, kind: str | None, item_id: str | None, lot_id: str | None,
                    limit: int, offset: int) -> dict[str, Any]:
    conds: list[Any] = []
    if status:
        conds.append(QaDeviationRow.status.in_(status.split(",")))
    if kind:
        conds.append(QaDeviationRow.kind == kind)
    with read_tx(ctx) as s:
        rows = list(s.execute(select(QaDeviationRow).where(*conds).order_by(QaDeviationRow.number.desc()))
                    .scalars())
        if item_id:
            rows = [r for r in rows if item_id in ((r.scope or {}).get("item_ids") or [])]
        if lot_id:
            rows = [r for r in rows if lot_id in ((r.scope or {}).get("lot_ids") or [])]
        page = rows[offset:offset + limit]
        return {"items": [record(s, r) for r in page], "total": len(rows), "limit": limit, "offset": offset}


def create(ctx: AppContext, a: Any, body: Any) -> dict[str, Any]:
    from .common import audit

    with write_tx(ctx) as (s, _):
        _check(s, body)
        now = utcnow()
        r = QaDeviationRow(id=new_id("dev_"), number=number(s, "DEV", QaDeviationRow), kind=body.kind,
                           title=body.title, description=body.description, scope=body.scope.model_dump(mode="json"),
                           risk=body.risk.model_dump(mode="json"), status="draft", ncr_id=body.ncr_id,
                           capa_id=body.capa_id, author_id=a.user_id, approved_at=None, closed_at=None, outcome=None,
                           external_ref=body.external_ref, row_version=1, created_at=now, updated_at=now)
        s.add(r)
        s.flush()
        audit(s, "deviation", r.id, "create", {"number": r.number, "kind": r.kind})
        if body.ncr_id:
            from .qa_common import add_link

            add_link(s, "deviation", r.id, "ncr", body.ncr_id, a.user_id)
        if body.from_exception_id:
            _from_exception(s, a, r, body.from_exception_id)
        return record(s, r)


def _from_exception(s: Session, a: Any, dev: QaDeviationRow, xid: str) -> None:
    """An unplanned deviation created from a DHR exception dispositions that exception `deviation`."""
    from ..db_models_m10 import DhrExceptionRow, DhrRecordRow
    from .dhr import _counts, _exceptions

    x = s.get(DhrExceptionRow, xid)
    if x is None:
        raise ApiError(404, "NOT_FOUND", "Exception not found.", {"id": xid})
    rec = s.get(DhrRecordRow, x.record_id)
    if rec is None or rec.status not in ("assembled", "in_review") or rec.superseded_by_id is not None:
        raise ApiError(409, "MFG_INVALID_STATE", "The record of this exception is not open for review.", {})
    if x.code not in (
            "DHR_DEVIATION", "DHR_OVERRIDE", "DHR_TIME_WINDOW", "DHR_QTY_BALANCE"):
        raise ApiError(422, "DHR_DISPOSITION", f"{x.code} cannot be dispositioned with a deviation.", {})
    sc = dict(dev.scope or {})
    if rec.lot_id and rec.lot_id not in (sc.get("lot_ids") or []):
        sc["lot_ids"] = list(sc.get("lot_ids") or []) + [rec.lot_id]
    dev.scope = sc
    x.disposition, x.disposition_ref, x.reviewed_by, x.reviewed_at = "deviation", dev.id, a.user_id, utcnow()
    x.row_version += 1
    rec.status = "in_review"
    rec.counts = _counts(_exceptions(s, rec.id))
    rec.row_version += 1
    from .qa_common import add_link

    add_link(s, "dhr", rec.id, "deviation", dev.id, a.user_id)


def get(ctx: AppContext, deviation_id: str) -> dict[str, Any]:
    with read_tx(ctx) as s:
        return record(s, repo.get_row(s, QaDeviationRow, deviation_id, what="Deviation"))


def update(ctx: AppContext, a: Any, deviation_id: str, body: Any, if_match: str | None) -> dict[str, Any]:
    from ...audit_diff import audit_regulated
    from . import esig

    with write_tx(ctx) as (s, _):
        r = repo.get_row(s, QaDeviationRow, deviation_id, what="Deviation", lock=True)
        check_version(r, if_match)
        if r.status != "draft":
            raise esig.locked_error(f"Deviation {r.number}")
        _check(s, body)
        before = _content(r)
        r.kind, r.title, r.description = body.kind, body.title, body.description
        r.scope, r.risk = body.scope.model_dump(mode="json"), body.risk.model_dump(mode="json")
        r.ncr_id, r.capa_id, r.external_ref = body.ncr_id, body.capa_id, body.external_ref
        r.row_version += 1
        r.updated_at = utcnow()
        esig.supersede_pending(s, "deviation", r.id, r.row_version - 1)
        s.flush()
        audit_regulated(s, "deviation", r.id, "update", before=before, after=_content(r),
                        record_version=r.row_version)
        return record(s, r)


def approve(ctx: AppContext, a: Any, deviation_id: str, body: Any) -> dict[str, Any]:
    from ...audit_diff import audit_regulated
    from . import esig

    with read_tx(ctx) as s:
        r = repo.get_row(s, QaDeviationRow, deviation_id, what="Deviation")
        if r.status != "draft":
            raise ApiError(409, "MFG_INVALID_STATE", f"A {r.status} deviation cannot be approved.",
                           {"status": r.status})
    auth = esig.authenticate(ctx, a, "deviation", "approve", body.signature)
    with write_tx(ctx) as (s, _):
        r = repo.get_row(s, QaDeviationRow, deviation_id, what="Deviation", lock=True)
        if r.status != "draft":
            raise ApiError(409, "MFG_INVALID_STATE", f"A {r.status} deviation cannot be approved.",
                           {"status": r.status})
        out = esig.sign(s, a, auth, "deviation", r.id, "approve", body.signature)
        if out.pending is not None:
            return out.pending
        before = _content(r)
        r.status, r.approved_at = "approved", utcnow()
        r.row_version += 1
        r.updated_at = r.approved_at
        s.flush()
        audit_regulated(s, "deviation", r.id, "approve", before=before, after=_content(r),
                        reason=body.signature.comment if body.signature else "approved",
                        record_version=r.row_version, signature_id=out.signature_ids[-1] if out.signature_ids
                        else None)
        _touch_scope(s, r)
        return record(s, r)


def _touch_scope(s: Session, r: QaDeviationRow) -> None:
    from .dhr import touch

    sc = r.scope or {}
    touch(s, wo_ids=list(sc.get("wo_ids") or []), lot_ids=list(sc.get("lot_ids") or []),
          reason=f"deviation {r.number} {r.status}")


def close(ctx: AppContext, a: Any, deviation_id: str, body: Any, if_match: str | None) -> dict[str, Any]:
    from ...audit_diff import audit_regulated

    with write_tx(ctx) as (s, _):
        r = repo.get_row(s, QaDeviationRow, deviation_id, what="Deviation", lock=True)
        check_version(r, if_match)
        target = "cancelled" if body.cancel else "closed"
        allowed = ("draft",) if body.cancel else ("approved",)
        if r.status not in allowed:
            raise ApiError(409, "MFG_INVALID_STATE", f"A {r.status} deviation cannot be {target}.",
                           {"status": r.status})
        before = _content(r)
        r.status, r.outcome, r.closed_at = target, body.outcome, utcnow()
        r.row_version += 1
        r.updated_at = r.closed_at
        s.flush()
        audit_regulated(s, "deviation", r.id, "close" if target == "closed" else "cancel", before=before,
                        after=_content(r), reason=body.outcome, record_version=r.row_version)
        return record(s, r)


def count_open(s: Session) -> int:
    return int(s.execute(select(func.count()).select_from(QaDeviationRow).where(
        QaDeviationRow.status.in_(("draft", "approved")))).scalar() or 0)


__getattr__ = m10_examples.module_getattr(__name__)
