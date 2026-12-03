"""Customer quality agreements, certificates of analysis and batch packs (M10-DESIGN 6).

Agreements are versioned and signed (`customer_agreement.approve`). A CoA needs the lot's DHR released (409
`COA_DHR_NOT_RELEASED`) and every reported characteristic conforming to the customer (else plan) spec (409
`COA_OUT_OF_SPEC`); it is signed (`coa.approve`) and frozen as a PDF rendition. CoC and sterilisation certificates
are generated from the DHR. Batch packs (job `batch_pack`) zip the agreement's documents per lot with
`manifest.json` (sha256 per file, record hashes, signatures) and `manifest.json.sha256`.
"""

from __future__ import annotations

import hashlib
import io
import json
import zipfile
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ....esig import content as C
from ....qa import coa as Q
from ...context import AppContext
from ...db.models import new_id, utcnow
from ...errors import ApiError
from .. import repo
from ..db_models_m10 import DhrRecordRow, DocRenditionRow, QaBatchPackRow, QaCoaRow, QaCustomerAgreementRow
from . import m10_examples
from .common import audit, check_version, read_tx, write_tx
from .m10common import file_out, number, rendition_bytes, rendition_ref, store_rendition


def _bump(r: Any) -> None:
    r.row_version += 1
    r.updated_at = utcnow()


# ---------------------------------------------------------------- agreements

def _ag_content(r: QaCustomerAgreementRow) -> dict[str, Any]:
    return {"id": r.id, "number": r.number, "version": r.version, "customer": r.customer, "title": r.title,
            "external_ref": r.external_ref, "item_ids": list(r.item_ids or []), "coa": r.coa, "pack": r.pack,
            "effective_from": r.effective_from, "status": r.status}


def _ag_loader(s: Session, record_id: str, lock: bool) -> C.Loaded:
    r = repo.get_row(s, QaCustomerAgreementRow, record_id, what="Customer agreement", lock=lock)
    return C.Loaded(r, _ag_content(r), r.row_version, None, [("Agreement", f"{r.number} v{r.version}"),
                                                             ("Customer", r.customer)])


C.register("customer_agreement", _ag_loader)


def agreement_record(s: Session, r: QaCustomerAgreementRow) -> dict[str, Any]:
    from . import esig

    return {**{k: v for k, v in _ag_content(r).items()}, "supersedes_id": r.supersedes_id,
            "signatures": esig.manifests(s, "customer_agreement", r.id), "row_version": r.row_version,
            "created_at": r.created_at, "updated_at": r.updated_at}


def list_agreements(ctx: AppContext, customer: str | None, status: str | None, limit: int, offset: int
                    ) -> dict[str, Any]:
    with read_tx(ctx) as s:
        q = select(QaCustomerAgreementRow)
        if customer:
            q = q.where(QaCustomerAgreementRow.customer.ilike(f"%{customer}%"))
        if status:
            q = q.where(QaCustomerAgreementRow.status.in_(status.split(",")))
        total = s.execute(select(func.count()).select_from(q.subquery())).scalar() or 0
        rows = s.execute(q.order_by(QaCustomerAgreementRow.number, QaCustomerAgreementRow.version.desc())
                         .limit(limit).offset(offset)).scalars()
        return {"items": [agreement_record(s, r) for r in rows], "total": total, "limit": limit, "offset": offset}


def _ag_vals(body: Any) -> dict[str, Any]:
    d = body.model_dump(mode="json")
    from datetime import date as _d

    return {"customer": d["customer"], "title": d["title"], "external_ref": d["external_ref"],
            "item_ids": d["item_ids"], "coa": d["coa"], "pack": d["pack"],
            "effective_from": _d.fromisoformat(d["effective_from"]) if d.get("effective_from") else None}


def create_agreement(ctx: AppContext, a: Any, body: Any) -> dict[str, Any]:
    from ..db_models import MfgItemRow

    with write_tx(ctx, lock=False) as (s, _):
        for i in body.item_ids:
            repo.get_row(s, MfgItemRow, i, what="Item")
        now = utcnow()
        r = QaCustomerAgreementRow(id=new_id("cqa_"), number=number(s, "QAAG", QaCustomerAgreementRow), version=1,
                                   status="draft", supersedes_id=None, row_version=1, created_at=now,
                                   updated_at=now, **_ag_vals(body))
        s.add(r)
        s.flush()
        audit(s, "customer_agreement", r.id, "create", {"number": r.number})
        return agreement_record(s, r)


def get_agreement(ctx: AppContext, agreement_id: str) -> dict[str, Any]:
    with read_tx(ctx) as s:
        return agreement_record(s, repo.get_row(s, QaCustomerAgreementRow, agreement_id, what="Customer agreement"))


def update_agreement(ctx: AppContext, a: Any, agreement_id: str, body: Any, if_match: str | None) -> dict[str, Any]:
    with write_tx(ctx, lock=False) as (s, _):
        r = repo.get_row(s, QaCustomerAgreementRow, agreement_id, what="Customer agreement", lock=True)
        check_version(r, if_match)
        if r.status != "draft":
            raise ApiError(409, "MFG_INVALID_STATE", f"A {r.status} agreement cannot be edited; create a new "
                           "version.", {"status": r.status})
        before = _ag_content(r)
        for k, v in _ag_vals(body).items():
            setattr(r, k, v)
        _bump(r)
        s.flush()
        audit(s, "customer_agreement", r.id, "update", {"version": r.row_version}, before=before,
              after=_ag_content(r))
        return agreement_record(s, r)


def approve_agreement(ctx: AppContext, a: Any, agreement_id: str, body: Any) -> dict[str, Any]:
    from ...audit_diff import audit_regulated
    from . import esig

    def check(r: QaCustomerAgreementRow) -> None:
        if r.status != "draft":
            raise ApiError(409, "MFG_INVALID_STATE", f"A {r.status} agreement cannot be approved.",
                           {"status": r.status})

    with read_tx(ctx) as s:
        check(repo.get_row(s, QaCustomerAgreementRow, agreement_id, what="Customer agreement"))
    auth = esig.authenticate(ctx, a, "customer_agreement", "approve", body.signature)
    with write_tx(ctx, lock=False) as (s, _):
        r = repo.get_row(s, QaCustomerAgreementRow, agreement_id, what="Customer agreement", lock=True)
        check(r)
        out = esig.sign(s, a, auth, "customer_agreement", r.id, "approve", body.signature)
        if out.pending is not None:
            return out.pending
        for old in s.execute(select(QaCustomerAgreementRow).where(
                QaCustomerAgreementRow.number == r.number, QaCustomerAgreementRow.status == "approved",
                QaCustomerAgreementRow.id != r.id)).scalars():
            old.status = "obsolete"
            _bump(old)
        r.status = "approved"
        _bump(r)
        s.flush()
        audit_regulated(s, "customer_agreement", r.id, "approve", reason=body.signature.comment if body.signature
                        else "approved", record_version=r.row_version,
                        signature_id=out.signature_ids[-1] if out.signature_ids else None)
        return agreement_record(s, r)


def new_agreement_version(ctx: AppContext, a: Any, agreement_id: str) -> dict[str, Any]:
    with write_tx(ctx, lock=False) as (s, _):
        src = repo.get_row(s, QaCustomerAgreementRow, agreement_id, what="Customer agreement")
        if s.execute(select(QaCustomerAgreementRow.id).where(QaCustomerAgreementRow.number == src.number,
                                                             QaCustomerAgreementRow.status == "draft")).first():
            raise ApiError(409, "MFG_INVALID_STATE", "A draft version of this agreement exists.", {})
        top = s.execute(select(func.max(QaCustomerAgreementRow.version)).where(
            QaCustomerAgreementRow.number == src.number)).scalar() or 0
        now = utcnow()
        r = QaCustomerAgreementRow(id=new_id("cqa_"), number=src.number, version=int(top) + 1, status="draft",
                                   supersedes_id=src.id, row_version=1, created_at=now, updated_at=now,
                                   customer=src.customer, title=src.title, external_ref=src.external_ref,
                                   item_ids=list(src.item_ids or []), coa=dict(src.coa or {}),
                                   pack=dict(src.pack or {}), effective_from=src.effective_from)
        s.add(r)
        s.flush()
        audit(s, "customer_agreement", r.id, "create", {"number": r.number, "version": r.version})
        return agreement_record(s, r)


# ---------------------------------------------------------------- CoA

def released_dhr(s: Session, lot_id: str) -> DhrRecordRow:
    r = s.execute(select(DhrRecordRow).where(DhrRecordRow.lot_id == lot_id, DhrRecordRow.superseded_by_id.is_(None))
                  .order_by(DhrRecordRow.version.desc())).scalars().first()
    if r is None or r.status != "released":
        raise ApiError(409, "COA_DHR_NOT_RELEASED", "The lot's device history record is not released.",
                       {"lot_id": lot_id, "dhr_id": r.id if r else None, "status": r.status if r else None})
    return r


def _results(s: Session, lot_id: str, item_id: str) -> tuple[dict[str, dict[str, Any]], dict[str, list]]:
    from ..db_models_m7 import QaCharacteristicRow, QaInspectionLotRow, QaResultRow

    lots = list(s.execute(select(QaInspectionLotRow).where(QaInspectionLotRow.lot_id == lot_id,
                                                           QaInspectionLotRow.status != "cancelled")).scalars())
    final = [x for x in lots if x.scope == "final"] or lots
    specs: dict[str, dict[str, Any]] = {}
    results: dict[str, list] = {}
    for il in final:
        chars = {c.id: c for c in s.execute(select(QaCharacteristicRow).where(QaCharacteristicRow.plan_id ==
                                                                               il.plan_id)).scalars()}
        for c in chars.values():
            specs.setdefault(c.code, {"nominal": c.nominal, "lsl": c.lsl, "usl": c.usl, "unit": c.unit or ""})
        for r in s.execute(select(QaResultRow).where(QaResultRow.inspection_lot_id == il.id,
                                                     QaResultRow.superseded.is_(False))).scalars():
            c = chars.get(r.characteristic_id)
            if c is not None:
                results.setdefault(c.code, []).append({"value": r.value, "passed": r.passed, "defects": r.defects})
    return specs, results


def build_coa(s: Session, ag: QaCustomerAgreementRow, lot: Any, dhr: DhrRecordRow) -> dict[str, Any]:
    from .qa_common import item_ref

    chars = [c for c in (ag.coa or {}).get("characteristics") or [] if not c.get("item_id") or
             c["item_id"] == lot.item_id]
    specs, results = _results(s, lot.id, lot.item_id)
    lines = Q.lines(chars, specs, results)
    bad = [x for x in lines if not x["conforms"]]
    if bad:
        raise ApiError(409, "COA_OUT_OF_SPEC", f"{len(bad)} characteristic(s) do not conform to the "
                       f"specification; resolve by NCR / customer concession.",
                       {"lines": [{"code": x["code"], "result_text": x["result_text"], "spec": x["spec"],
                                   "spec_source": x["spec_source"]} for x in bad]})
    c = ag.coa or {}
    return {"lines": lines, "statement": c.get("statement", ""), "statement_fr": c.get("statement_fr", ""),
            "language": c.get("language", "en"), "customer": ag.customer,
            "agreement": {"number": ag.number, "version": ag.version},
            "lot": {"id": lot.id, "code": lot.lot_code, "expiry": lot.expires_on.isoformat() if lot.expires_on
                    else None},
            "item": item_ref(s, lot.item_id), "dhr": {"id": dhr.id, "number": dhr.number, "version": dhr.version,
                                                      "content_sha256": dhr.content_sha256}}


def _coa_content(r: QaCoaRow) -> dict[str, Any]:
    return {"id": r.id, "number": r.number, "content": r.content, "content_sha256": r.content_sha256,
            "status": r.status}


def _coa_loader(s: Session, record_id: str, lock: bool) -> C.Loaded:
    r = repo.get_row(s, QaCoaRow, record_id, what="Certificate of analysis", lock=lock)
    return C.Loaded(r, _coa_content(r), r.row_version, None, [("CoA", r.number), ("Customer", r.customer),
                                                              ("Lot", (r.content.get("lot") or {}).get("code"))])


C.register("coa", _coa_loader)


def coa_record(s: Session, r: QaCoaRow) -> dict[str, Any]:
    from . import esig

    ag = s.get(QaCustomerAgreementRow, r.agreement_id)
    rend = s.get(DocRenditionRow, r.rendition_id) if r.rendition_id else None
    c = r.content or {}
    return {"id": r.id, "number": r.number, "agreement_id": r.agreement_id,
            "agreement_number": ag.number if ag else None, "agreement_version": r.agreement_version,
            "lot_id": r.lot_id, "lot_code": (c.get("lot") or {}).get("code"),
            "item_id": (c.get("item") or {}).get("id"), "dhr_id": r.dhr_id,
            "dhr_number": (c.get("dhr") or {}).get("number"), "customer": r.customer,
            "demand_line_id": r.demand_line_id, "content": c, "content_sha256": r.content_sha256,
            "status": r.status, "void_reason": r.void_reason, "rendition": rendition_ref(rend),
            "signatures": esig.manifests(s, "coa", r.id), "row_version": r.row_version, "created_at": r.created_at,
            "updated_at": r.updated_at}


def list_coas(ctx: AppContext, lot_id: str | None, status: str | None, limit: int, offset: int) -> dict[str, Any]:
    with read_tx(ctx) as s:
        q = select(QaCoaRow)
        if lot_id:
            q = q.where(QaCoaRow.lot_id == lot_id)
        if status:
            q = q.where(QaCoaRow.status.in_(status.split(",")))
        total = s.execute(select(func.count()).select_from(q.subquery())).scalar() or 0
        rows = s.execute(q.order_by(QaCoaRow.created_at.desc(), QaCoaRow.id).limit(limit).offset(offset)).scalars()
        return {"items": [coa_record(s, r) for r in rows], "total": total, "limit": limit, "offset": offset}


def create_coa(ctx: AppContext, a: Any, body: Any) -> dict[str, Any]:
    from ..db_models_m2 import MfgLotRow

    with write_tx(ctx, lock=False) as (s, _):
        ag = repo.get_row(s, QaCustomerAgreementRow, body.agreement_id, what="Customer agreement")
        if ag.status != "approved":
            raise ApiError(409, "MFG_INVALID_STATE", "Certificates follow an approved agreement version.",
                           {"status": ag.status})
        lot = repo.get_row(s, MfgLotRow, body.lot_id, what="Lot")
        if ag.item_ids and lot.item_id not in ag.item_ids:
            raise ApiError(422, "VALIDATION_ERROR", "The lot's item is not part of the agreement.",
                           {"errors": [{"loc": ["body", "lot_id"], "msg": "item not covered", "type": "value_error"}]})
        dhr = released_dhr(s, lot.id)
        content = build_coa(s, ag, lot, dhr)
        now = utcnow()
        r = QaCoaRow(id=new_id("coa_"), number=number(s, "COA", QaCoaRow), agreement_id=ag.id,
                     agreement_version=ag.version, lot_id=lot.id, dhr_id=dhr.id, customer=ag.customer,
                     demand_line_id=body.demand_line_id, content=content, content_sha256=C.content_hash(content),
                     status="draft", rendition_id=None, void_reason=None, row_version=1, created_at=now,
                     updated_at=now)
        s.add(r)
        s.flush()
        audit(s, "coa", r.id, "create", {"number": r.number, "lot": lot.lot_code})
        return coa_record(s, r)


def get_coa(ctx: AppContext, coa_id: str) -> dict[str, Any]:
    with read_tx(ctx) as s:
        return coa_record(s, repo.get_row(s, QaCoaRow, coa_id, what="Certificate of analysis"))


def _coa_layout_rec(s: Session, r: QaCoaRow) -> dict[str, Any]:
    from . import esig

    c = r.content or {}
    lot = c.get("lot") or {}
    return {"number": r.number, "customer": r.customer, "item": c.get("item"), "lot_code": lot.get("code"),
            "expiry": lot.get("expiry"), "dhr_number": f"{(c.get('dhr') or {}).get('number')} v"
                                                         f"{(c.get('dhr') or {}).get('version')}",
            "lines": c.get("lines") or [], "statement": c.get("statement"),
            "signatures": esig.manifests(s, "coa", r.id)}


def render_coa(s: Session, r: QaCoaRow) -> tuple[bytes, list[dict[str, str]]]:
    from .dhr_render import render_kind

    return render_kind(s, "coa", _coa_layout_rec(s, r), number=r.number, version=None,
                       content_sha256=r.content_sha256, at=r.updated_at)


def approve_coa(ctx: AppContext, a: Any, coa_id: str, body: Any) -> dict[str, Any]:
    from ...audit_diff import audit_regulated
    from . import esig

    def check(r: QaCoaRow) -> None:
        if r.status != "draft":
            raise ApiError(409, "MFG_INVALID_STATE", f"A {r.status} certificate cannot be approved.",
                           {"status": r.status})

    with read_tx(ctx) as s:
        check(repo.get_row(s, QaCoaRow, coa_id, what="Certificate of analysis"))
    auth = esig.authenticate(ctx, a, "coa", "approve", body.signature)
    with write_tx(ctx, lock=False) as (s, _):
        r = repo.get_row(s, QaCoaRow, coa_id, what="Certificate of analysis", lock=True)
        check(r)
        released_dhr(s, r.lot_id)                       # still released (no post-release change since)
        out = esig.sign(s, a, auth, "coa", r.id, "approve", body.signature)
        if out.pending is not None:
            return out.pending
        r.status = "approved"
        _bump(r)
        s.flush()
        pdf, warnings = render_coa(s, r)
        rend = store_rendition(s, ctx.settings, entity_type="coa", entity_id=r.id, entity_version=r.row_version,
                               kind="pdf", filename=f"{r.number}.pdf", data=pdf, actor=a.user_id,
                               meta={"warnings": warnings})
        r.rendition_id = rend.id
        audit_regulated(s, "coa", r.id, "approve", reason=body.signature.comment if body.signature else "approved",
                        record_version=r.row_version,
                        signature_id=out.signature_ids[-1] if out.signature_ids else None)
        return coa_record(s, r)


def void_coa(ctx: AppContext, a: Any, coa_id: str, body: Any, if_match: str | None) -> dict[str, Any]:
    with write_tx(ctx, lock=False) as (s, _):
        r = repo.get_row(s, QaCoaRow, coa_id, what="Certificate of analysis", lock=True)
        if if_match is not None:
            check_version(r, if_match)
        if r.status == "void":
            raise ApiError(409, "MFG_INVALID_STATE", "The certificate is already void.", {})
        r.status, r.void_reason = "void", body.reason
        _bump(r)
        s.flush()
        audit(s, "coa", r.id, "void", {"reason": body.reason}, reason=body.reason)
        return coa_record(s, r)


def export_coa(ctx: AppContext, a: Any, coa_id: str, fmt: str) -> tuple[bytes, str, str]:
    with write_tx(ctx, lock=False) as (s, _):
        r = repo.get_row(s, QaCoaRow, coa_id, what="Certificate of analysis")
        if fmt == "json":
            data = C.canonical({"record": {"number": r.number, "status": r.status,
                                           "content_sha256": r.content_sha256}, "content": r.content}).encode()
        else:
            rend = s.get(DocRenditionRow, r.rendition_id) if r.rendition_id else None
            data = rendition_bytes(rend) if rend is not None else render_coa(s, r)[0]
        audit(s, "coa", r.id, "export", {"format": fmt}, reason="export")
        return file_out(data, f"{r.number}.{fmt}", fmt)


# ---------------------------------------------------------------- CoC / sterilisation certificate (generated)

def render_coc(s: Session, dhr: DhrRecordRow) -> bytes:
    from . import esig
    from .dhr_render import render_kind
    from .qa_common import item_ref
    from ..db_models_m2 import MfgLotRow

    lot = s.get(MfgLotRow, dhr.lot_id) if dhr.lot_id else None
    hdr = (dhr.content or {}).get("header") or {}
    rec = {"item": item_ref(s, dhr.item_id), "lot_code": lot.lot_code if lot else None,
           "qty": hdr.get("qty") or hdr.get("qty_received"), "expiry": lot.expires_on.isoformat() if lot and
           lot.expires_on else None, "dhr_number": dhr.number, "dhr_version": dhr.version,
           "content_sha256": dhr.content_sha256, "signatures": esig.manifests(s, "dhr", dhr.id,
                                                                              include_superseded=False)}
    return render_kind(s, "coc", rec, number=f"{dhr.number}-COC", version=dhr.version,
                       content_sha256=dhr.content_sha256, at=dhr.released_at or dhr.assembled_at)[0]


def render_ster_cert(s: Session, dhr: DhrRecordRow) -> bytes:
    from .dhr_render import render_kind
    from .qa_common import item_ref
    from ..db_models_m2 import MfgLotRow

    lot = s.get(MfgLotRow, dhr.lot_id) if dhr.lot_id else None
    ster = (dhr.content or {}).get("sterilisation") or {}
    rec = {"item": item_ref(s, dhr.item_id), "lot_code": lot.lot_code if lot else None,
           "dhr_number": f"{dhr.number} v{dhr.version}", "loads": ster.get("loads") or []}
    return render_kind(s, "ster_cert", rec, number=f"{dhr.number}-STER", version=dhr.version,
                       content_sha256=dhr.content_sha256, at=dhr.released_at or dhr.assembled_at)[0]


# ---------------------------------------------------------------- batch packs

def pack_record(s: Session, r: QaBatchPackRow) -> dict[str, Any]:
    rend = s.get(DocRenditionRow, r.rendition_id) if r.rendition_id else None
    return {"id": r.id, "number": r.number, "agreement_id": r.agreement_id, "lot_ids": list(r.lot_ids or []),
            "customer": r.customer, "demand_line_id": r.demand_line_id, "status": r.status,
            "documents": list(r.documents or []), "rendition": rendition_ref(rend),
            "manifest_sha256": (rend.meta or {}).get("manifest_sha256") if rend is not None else None,
            "error": r.error, "row_version": r.row_version, "created_at": r.created_at, "updated_at": r.updated_at}


def list_packs(ctx: AppContext, lot_id: str | None, limit: int, offset: int) -> dict[str, Any]:
    from sqlalchemy import cast
    from sqlalchemy.dialects.postgresql import JSONB

    with read_tx(ctx) as s:
        q = select(QaBatchPackRow)
        if lot_id:
            q = q.where(cast(QaBatchPackRow.lot_ids, JSONB).contains([lot_id]))
        total = s.execute(select(func.count()).select_from(q.subquery())).scalar() or 0
        rows = s.execute(q.order_by(QaBatchPackRow.created_at.desc(), QaBatchPackRow.id).limit(limit)
                         .offset(offset)).scalars()
        return {"items": [pack_record(s, r) for r in rows], "total": total, "limit": limit, "offset": offset}


def create_pack(ctx: AppContext, a: Any, body: Any) -> dict[str, Any]:
    from ....integration.jobs import new_run
    from ..db_models_m2 import MfgLotRow

    with write_tx(ctx, lock=False) as (s, _):
        ag = repo.get_row(s, QaCustomerAgreementRow, body.agreement_id, what="Customer agreement")
        if ag.status != "approved":
            raise ApiError(409, "MFG_INVALID_STATE", "Batch packs follow an approved agreement version.",
                           {"status": ag.status})
        for lid in body.lot_ids:
            repo.get_row(s, MfgLotRow, lid, what="Lot")
        now = utcnow()
        r = QaBatchPackRow(id=new_id("bpk_"), number=number(s, "BP", QaBatchPackRow), agreement_id=ag.id,
                           lot_ids=list(dict.fromkeys(body.lot_ids)), customer=ag.customer,
                           demand_line_id=body.demand_line_id, status="building", documents=[], rendition_id=None,
                           error=None, row_version=1, created_at=now, updated_at=now)
        s.add(r)
        s.flush()
        audit(s, "batch_pack", r.id, "create", {"number": r.number, "lots": len(r.lot_ids)})
        _rid, job = new_run(s, ctx, "batch_pack", r.owner_id, {"pack_id": r.id, "actor": a.user_id})
        rec = pack_record(s, r)
    ctx.jobs.dispatch(job)
    return rec


def get_pack(ctx: AppContext, pack_id: str) -> dict[str, Any]:
    with read_tx(ctx) as s:
        return pack_record(s, repo.get_row(s, QaBatchPackRow, pack_id, what="Batch pack"))


def download_pack(ctx: AppContext, a: Any, pack_id: str) -> tuple[bytes, str, str]:
    with write_tx(ctx, lock=False) as (s, _):
        r = repo.get_row(s, QaBatchPackRow, pack_id, what="Batch pack")
        rend = s.get(DocRenditionRow, r.rendition_id) if r.rendition_id else None
        if rend is None:
            raise ApiError(409, "MFG_INVALID_STATE", "The batch pack is not ready.", {"status": r.status})
        audit(s, "batch_pack", r.id, "download", {"filename": rend.filename}, reason="download")
        return file_out(rendition_bytes(rend), rend.filename, "zip")


def _sig_summary(s: Session, record_type: str, rid: str) -> list[dict[str, Any]]:
    from . import esig

    return [{"record_type": record_type, "record_id": rid, "meaning": m["meaning"],
             "signer": f"{m['signer_legal_name']} ({m['signer_username']})", "signed_at": str(m["signed_at"]),
             "status": m["status"]} for m in esig.manifests(s, record_type, rid)]


def build_pack(s: Session, r: QaBatchPackRow) -> tuple[bytes, list[dict[str, Any]], str]:
    """(zip bytes, documents, manifest sha256). Missing documents raise `ApiError` (the pack fails)."""
    from ..db_models_m2 import MfgLotRow
    from .dhr import record as dhr_record
    from .dhr_render import render_kind

    ag = repo.get_row(s, QaCustomerAgreementRow, r.agreement_id, what="Customer agreement")
    docs_wanted = list((ag.pack or {}).get("documents") or ["coa", "coc"])
    files: dict[str, bytes] = {}
    documents: list[dict[str, Any]] = []
    records: list[dict[str, Any]] = []
    sigs: list[dict[str, Any]] = []

    def add(name: str, data: bytes, kind: str, lot_id: str | None, ref: str | None) -> None:
        files[name] = data
        documents.append({"kind": kind, "lot_id": lot_id, "ref_id": ref, "filename": name,
                          "sha256": hashlib.sha256(data).hexdigest(), "size": len(data)})

    for lid in r.lot_ids:
        lot = repo.get_row(s, MfgLotRow, lid, what="Lot")
        dhr = released_dhr(s, lid)
        base = lot.lot_code
        records.append({"type": "dhr", "id": dhr.id, "number": dhr.number, "version": dhr.version,
                        "content_sha256": dhr.content_sha256})
        sigs += _sig_summary(s, "dhr", dhr.id)
        for kind in docs_wanted:
            if kind == "coa":
                c = s.execute(select(QaCoaRow).where(QaCoaRow.lot_id == lid, QaCoaRow.agreement_id == ag.id,
                                                     QaCoaRow.status == "approved")
                              .order_by(QaCoaRow.created_at.desc())).scalars().first()
                if c is None or c.rendition_id is None:
                    raise ApiError(409, "PACK_DOCUMENT_MISSING", f"No approved CoA for lot {base}.",
                                   {"lot_id": lid, "document": "coa"})
                add(f"{base}/{c.number}.pdf", rendition_bytes(s.get(DocRenditionRow, c.rendition_id)), "coa", lid,
                    c.id)
                records.append({"type": "coa", "id": c.id, "number": c.number, "content_sha256": c.content_sha256})
                sigs += _sig_summary(s, "coa", c.id)
            elif kind == "coc":
                add(f"{base}/{dhr.number}-COC.pdf", render_coc(s, dhr), "coc", lid, dhr.id)
            elif kind == "dhr_full":
                rend = s.get(DocRenditionRow, dhr.rendition_id) if dhr.rendition_id else None
                from .dhr_render import render_pdf

                add(f"{base}/{dhr.number}-v{dhr.version}.pdf", rendition_bytes(rend) if rend else
                    render_pdf(s, dhr)[0], "dhr_full", lid, dhr.id)
            elif kind == "dhr_summary":
                rec = dhr_record(s, dhr, releasable_check=False)
                rec["content"] = {}
                add(f"{base}/{dhr.number}-v{dhr.version}-summary.pdf", render_kind(
                    s, "dhr", rec, number=dhr.number, version=dhr.version, content_sha256=dhr.content_sha256,
                    at=dhr.released_at or dhr.assembled_at)[0], "dhr_summary", lid, dhr.id)
            elif kind == "ster_cert":
                add(f"{base}/{dhr.number}-STER.pdf", render_ster_cert(s, dhr), "ster_cert", lid, dhr.id)
            elif kind == "genealogy":
                add(f"{base}/genealogy.json", C.canonical((dhr.content or {}).get("genealogy") or {}).encode(),
                    "genealogy", lid, dhr.id)
            elif kind == "label_specimen":
                from ..db_models_m10 import LblPrintJobRow, LblTemplateRow
                from ....udi import labels as UL
                from .labels import _tdict

                j = s.execute(select(LblPrintJobRow).where(LblPrintJobRow.lot_id == lid,
                                                           LblPrintJobRow.status != "void")
                              .order_by(LblPrintJobRow.created_at.desc())).scalars().first()
                if j is not None:
                    t = s.get(LblTemplateRow, j.template_id)
                    add(f"{base}/{j.number}-specimen.svg", UL.svg(_tdict(t), {**(j.data or {}), "serial":
                                                                               (j.serials or [None])[0]}).encode(),
                        "label_specimen", lid, j.id)
    manifest = {"pack": {"number": r.number, "customer": r.customer, "lot_ids": list(r.lot_ids)},
                "agreement": {"number": ag.number, "version": ag.version},
                "files": [{"name": d["filename"], "sha256": d["sha256"], "size": d["size"], "kind": d["kind"]}
                          for d in documents], "records": records, "signatures": sigs}
    mbytes = json.dumps(manifest, sort_keys=True, indent=1, default=str).encode("utf-8")
    msha = hashlib.sha256(mbytes).hexdigest()
    files["manifest.json"] = mbytes
    files["manifest.json.sha256"] = f"{msha}  manifest.json\n".encode()
    stamp = (r.created_at.year, r.created_at.month, r.created_at.day, r.created_at.hour, r.created_at.minute,
             r.created_at.second)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name in sorted(files):
            zi = zipfile.ZipInfo(name, date_time=max(stamp, (1980, 1, 1, 0, 0, 0)))
            zi.compress_type = zipfile.ZIP_DEFLATED
            zi.external_attr = 0o644 << 16
            z.writestr(zi, files[name])
    return buf.getvalue(), documents, msha


def pack_job_body(ctx: AppContext, info: dict[str, Any]) -> dict[str, Any]:
    p = info.get("params") or {}
    with write_tx(ctx, lock=False) as (s, _):
        r = repo.get_row(s, QaBatchPackRow, p["pack_id"], what="Batch pack", lock=True)
        try:
            data, documents, msha = build_pack(s, r)
        except ApiError as exc:
            r.status, r.error = "failed", f"{exc.code}: {exc.message}"[:2000]
            _bump(r)
            return {"pack_id": r.id, "error": exc.code}
        rend = store_rendition(s, ctx.settings, entity_type="batch_pack", entity_id=r.id, entity_version=1,
                               kind="zip", filename=f"{r.number}.zip", data=data, actor=p.get("actor") or "system",
                               meta={"manifest_sha256": msha})
        r.rendition_id, r.documents, r.status, r.error = rend.id, documents, "ready", None
        _bump(r)
        return {"pack_id": r.id, "files": len(documents), "bytes": len(data)}


__getattr__ = m10_examples.module_getattr(__name__)
