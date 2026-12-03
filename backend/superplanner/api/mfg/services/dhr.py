"""eDHR service (M10-DESIGN 4): assembly, versions, review by exception, signed release lifting the `dhr` hold.

- `assemble_in(s, ...)` loads one consistent snapshot (`dhr/load.py`), assembles the content (`dhr/assemble.py`)
  and stores a new version only when the content hash moved: version 1 for a new subject, else version n+1 that
  supersedes the previous one (dispositions with an unchanged fingerprint are carried). A released version that is
  superseded is flagged `changed_after_release`, QA is notified, on-hand stock of the lot is re-held
  (`dhr_post_release_hold`) and the new version carries `DHR_POST_RELEASE`.
- WO receipt of a DHR-required item places a `dhr` hold on the lot (`on_receipt`) and enqueues `dhr_assemble`;
  late source changes (floor events, result corrections, NCRs, label events) enqueue re-assembly of subjects that
  already have a stored record (`touch`). The job is debounced per subject (`DEBOUNCE_SECONDS`).
- `release` re-assembles in its transaction (409 `DHR_STALE` when the hash moved), checks releasability (4.3,
  409 `DHR_NOT_RELEASABLE` with `details.blocking[]`), signs `dhr.release` and, on `released`, releases the `dhr`
  holds of the lot, writes the PDF + JSON renditions and emits `dhr.released`. `rejected` keeps the hold and names
  an NCR of the subject.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from typing import Any

from sqlalchemy import cast, func, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Session

from ....dhr import assemble as A
from ....dhr import load as L
from ....dhr.exceptions import ALLOWED, TIME_WINDOW_COMMENT, Rules, allowed
from ....dhr.model import SECTIONS
from ....esig import content as C
from ...context import AppContext
from ...db.models import new_id, utcnow
from ...errors import ApiError
from .. import repo
from ..db_models_m10 import DhrExceptionRow, DhrRecordRow
from . import m10_examples
from .common import check_version, read_tx, write_tx
from .m10common import aware, emit, notify, number, rendition_ref, renditions_of, start_run

DEBOUNCE_SECONDS = 120
OPEN_STATES = ("assembled", "in_review")


# ---------------------------------------------------------------- helpers

def _rules(s: Session) -> Rules:
    from .qa_common import settings_of

    st = settings_of(s)
    return Rules(late_entry_hours=st.dhr_late_entry_hours, min_yield_pct=st.dhr_min_yield_pct,
                 label_tolerance=st.label_recon_tolerance, verify_first_last=st.label_verify_first_last)


def _latest(s: Session, subj: L.Subject, lock: bool = False) -> DhrRecordRow | None:
    q = select(DhrRecordRow).where(DhrRecordRow.superseded_by_id.is_(None))
    if subj.kind == "lot":
        q = q.where(DhrRecordRow.lot_id == subj.lot.id)
    else:
        q = q.where(DhrRecordRow.subject_kind == "wo", cast(DhrRecordRow.wo_ids, JSONB).contains([subj.wos[0].id]))
    if lock:
        q = q.with_for_update()
    return s.execute(q.order_by(DhrRecordRow.version.desc())).scalars().first()


def _subject_of(s: Session, r: DhrRecordRow) -> L.Subject:
    return L.resolve(s, r.lot_id, None) if r.subject_kind == "lot" else L.resolve(s, None, r.wo_ids[0])


def _compute(s: Session, subj: L.Subject, post_release_of: dict[str, Any] | None = None
             ) -> tuple[dict[str, Any], dict[str, str], str, list[dict[str, Any]]]:
    return A.assemble(L.load(s, subj), _rules(s), post_release_of)


def _counts(rows: list[Any]) -> dict[str, int]:
    out = {"major": 0, "minor": 0, "info": 0, "open": 0}
    for x in rows:
        sev = x.severity if hasattr(x, "severity") else x["severity"]
        disp = x.disposition if hasattr(x, "disposition") else x.get("disposition")
        out[sev] = out.get(sev, 0) + 1
        if sev != "info" and not disp:
            out["open"] += 1
    return out


def _item_ref(s: Session, item_id: str) -> dict[str, Any]:
    from .qa_common import item_ref

    return item_ref(s, item_id) or {"id": item_id}


def _now() -> datetime:
    return datetime.now(UTC)


def _age(at: datetime | None) -> float:
    return round(max(0.0, (_now() - aware(at)).total_seconds() / 86400.0), 2) if at else 0.0


def _ref_number(s: Session, disposition: str | None, ref: str | None) -> str | None:
    if not ref:
        return None
    from ..db_models_m7 import QaNcrRow
    from ..db_models_m10 import QaDeviationRow

    row = s.get(QaNcrRow if disposition == "ncr" else QaDeviationRow, ref) if disposition in ("ncr", "deviation") \
        else None
    return getattr(row, "number", None)


def exception_record(s: Session, x: DhrExceptionRow) -> dict[str, Any]:
    al = allowed(x.code, x.severity)
    return {"id": x.id, "record_id": x.record_id, "code": x.code, "severity": x.severity, "section": x.section,
            "ref_type": x.ref_type, "ref_id": x.ref_id, "ref_number": x.ref_number, "message": x.message,
            "data": x.data or {}, "fingerprint": x.fingerprint, "disposition": x.disposition,
            "disposition_ref": x.disposition_ref,
            "disposition_ref_number": _ref_number(s, x.disposition, x.disposition_ref), "comment": x.comment,
            "carried": x.carried, "reviewed_by": x.reviewed_by, "reviewed_at": x.reviewed_at, "allowed": al,
            "needs_disposition": x.severity != "info" and not x.disposition, "row_version": x.row_version}


def _exceptions(s: Session, record_id: str) -> list[DhrExceptionRow]:
    return list(s.execute(select(DhrExceptionRow).where(DhrExceptionRow.record_id == record_id).order_by(
        DhrExceptionRow.section, DhrExceptionRow.code, DhrExceptionRow.fingerprint, DhrExceptionRow.id)).scalars())


def _wo_numbers(s: Session, wo_ids: list[str]) -> list[str]:
    from ..db_models_m2 import MfgWorkOrderRow

    return list(s.execute(select(MfgWorkOrderRow.number).where(MfgWorkOrderRow.id.in_(wo_ids or ["-"]))
                          .order_by(MfgWorkOrderRow.number)).scalars())


def summary(s: Session, r: DhrRecordRow) -> dict[str, Any]:
    from ..db_models_m2 import MfgLotRow

    lot = s.get(MfgLotRow, r.lot_id) if r.lot_id else None
    return {"id": r.id, "number": r.number, "version": r.version, "subject_kind": r.subject_kind,
            "lot_id": r.lot_id, "lot_code": lot.lot_code if lot else None, "wo_ids": list(r.wo_ids),
            "wo_numbers": _wo_numbers(s, r.wo_ids), "item": _item_ref(s, r.item_id), "status": r.status,
            "changed_after_release": r.changed_after_release, "superseded_by_id": r.superseded_by_id,
            "assembled_at": r.assembled_at, "age_days": _age(r.assembled_at),
            "counts": r.counts or {"major": 0, "minor": 0, "info": 0, "open": 0}, "released_at": r.released_at,
            "decision": r.decision, "row_version": r.row_version}


def _hold_open(s: Session, r: DhrRecordRow) -> tuple[str | None, bool]:
    from ..db_models_m7 import MfgLotHoldRow

    if not r.lot_id:
        return r.hold_id, False
    h = s.execute(select(MfgLotHoldRow).where(MfgLotHoldRow.lot_id == r.lot_id, MfgLotHoldRow.source == "dhr")
                  .order_by(MfgLotHoldRow.released_at.is_(None).desc(), MfgLotHoldRow.placed_at.desc())
                  ).scalars().first()
    return (h.id, h.released_at is None) if h is not None else (r.hold_id, False)


def record(s: Session, r: DhrRecordRow, releasable_check: bool = True) -> dict[str, Any]:
    from . import esig

    xs = _exceptions(s, r.id)
    versions = list(s.execute(select(DhrRecordRow).where(DhrRecordRow.number == r.number)
                              .order_by(DhrRecordRow.version)).scalars())
    hid, hopen = _hold_open(s, r)
    rel = releasable(s, r, xs) if releasable_check and r.status in OPEN_STATES else {"ok": False, "blocking": []}
    rends = [x for x in renditions_of(s, "dhr", r.id)]
    out = {**summary(s, r), "item_revision": r.item_revision, "content": r.content,
           "content_sha256": r.content_sha256, "section_hashes": r.section_hashes,
           "exceptions": [exception_record(s, x) for x in xs],
           "signatures": esig.manifests(s, "dhr", r.id),
           "versions": [{"id": v.id, "version": v.version, "status": v.status, "content_sha256": v.content_sha256,
                         "section_hashes": v.section_hashes, "assembled_at": v.assembled_at,
                         "changed_after_release": v.changed_after_release,
                         "reassemble_reason": v.reassemble_reason} for v in versions],
           "supersedes_id": r.supersedes_id, "hold_id": hid, "hold_open": hopen,
           "dhr_required": bool((r.content.get("header") or {}).get("dhr_required")),
           "releasable": rel, "renditions": [rendition_ref(x) for x in rends],
           "renderer_version": r.renderer_version, "reassemble_reason": r.reassemble_reason}
    return out


def _signed_content(s: Session, r: DhrRecordRow, xs: list[DhrExceptionRow] | None = None) -> dict[str, Any]:
    """4.1: the signature snapshot binds the record through its hashes and the dispositions."""
    xs = xs if xs is not None else _exceptions(s, r.id)
    return {"number": r.number, "version": r.version, "subject": {"kind": r.subject_kind, "lot_id": r.lot_id,
                                                                   "wo_ids": list(r.wo_ids)},
            "content_sha256": r.content_sha256, "section_hashes": r.section_hashes,
            "exceptions": sorted([{"code": x.code, "fingerprint": x.fingerprint, "disposition": x.disposition,
                                   "ref": x.disposition_ref} for x in xs],
                                 key=lambda d: (d["code"], d["fingerprint"]))}


def _loader(s: Session, record_id: str, lock: bool) -> C.Loaded:
    r = repo.get_row(s, DhrRecordRow, record_id, what="Device history record", lock=lock)
    lot = (r.content.get("header") or {}).get("lot") or {}
    return C.Loaded(r, _signed_content(s, r), r.row_version, None,
                    [("Record", f"{r.number} v{r.version}"), ("Lot", str(lot.get("lot_code") or "-")),
                     ("Content sha256", r.content_sha256[:16])])


C.register("dhr", _loader)


# ---------------------------------------------------------------- assembly and versions

def assemble_in(s: Session, actor: str, subj: L.Subject, reason: str | None = None,
                settings: Any = None) -> tuple[DhrRecordRow, bool]:
    """(the current record of the subject, created) - a new version only when the content hash moved."""
    prev = _latest(s, subj, lock=True)
    released_prev = prev is not None and prev.status == "released"
    if prev is not None:
        _c0, _h0, h0, _e0 = _compute(s, subj, _marker(s, prev))
        if h0 == prev.content_sha256:
            return prev, False
    post = {"id": prev.id, "number": prev.number, "version": prev.version, "reason": reason} if released_prev \
        else (_marker(s, prev) if prev is not None else None)
    content, hashes, h, exc = _compute(s, subj, post)
    now = utcnow()
    num = prev.number if prev is not None else number(s, "DHR", DhrRecordRow)
    wos = [w.id for w in subj.wos]
    rev = (content.get("header") or {}).get("item_revision") or {}
    r = DhrRecordRow(id=new_id("dhr_"), number=num, version=(prev.version + 1) if prev is not None else 1,
                     subject_kind=subj.kind, lot_id=subj.lot.id if subj.lot is not None else None, wo_ids=wos,
                     item_id=subj.item.id, item_revision=rev, status="assembled",
                     supersedes_id=prev.id if prev is not None else None, superseded_by_id=None,
                     changed_after_release=False, assembled_at=_db_now(s), content=content, content_sha256=h,
                     section_hashes=hashes, counts={}, hold_id=None, released_at=None, decision=None,
                     rendition_id=None, renderer_version=None,
                     reassemble_reason=(reason or None) if prev is not None else None,
                     row_version=1, created_at=now, updated_at=now)
    s.add(r)
    s.flush()
    carried = {}
    if prev is not None:
        for x in _exceptions(s, prev.id):
            if x.disposition:
                carried[x.fingerprint] = x
    rows = []
    for e in exc:
        c = carried.get(e["fingerprint"])
        x = DhrExceptionRow(id=new_id("dhx_"), record_id=r.id, code=e["code"], severity=e["severity"],
                            section=e["section"], ref_type=e["ref_type"][:24], ref_id=e["ref_id"],
                            ref_number=(e["ref_number"] or None) and str(e["ref_number"])[:32], message=e["message"],
                            data=e["data"], fingerprint=e["fingerprint"],
                            disposition=c.disposition if c else None, disposition_ref=c.disposition_ref if c else None,
                            comment=c.comment if c else None, carried=c is not None,
                            reviewed_by=c.reviewed_by if c else None, reviewed_at=c.reviewed_at if c else None,
                            row_version=1, created_at=now, updated_at=now)
        s.add(x)
        rows.append(x)
    r.counts = _counts(rows)
    if subj.lot is not None:
        from ..db_models_m7 import MfgLotHoldRow

        hid = s.execute(select(MfgLotHoldRow.id).where(MfgLotHoldRow.lot_id == subj.lot.id,
                                                       MfgLotHoldRow.source == "dhr",
                                                       MfgLotHoldRow.released_at.is_(None))).scalar()
        r.hold_id = hid
    if prev is not None:
        prev.superseded_by_id = r.id
        if released_prev:
            prev.changed_after_release = True
            _after_release_change(s, actor, prev, r, subj)
        prev.row_version += 1
        prev.updated_at = now
    s.flush()
    from .common import audit

    audit(s, "dhr", r.id, "create", {"number": r.number, "version": r.version, "content_sha256": h,
                                     "exceptions": r.counts, "supersedes": prev.id if prev else None,
                                     **({"reason": reason} if reason else {})})
    return r, True


def _marker(s: Session, r: DhrRecordRow) -> dict[str, Any] | None:
    """`DHR_POST_RELEASE` input of a version that superseded a released one (kept on later re-assemblies)."""
    cur: DhrRecordRow | None = r
    while cur is not None and cur.supersedes_id:
        older = s.get(DhrRecordRow, cur.supersedes_id)
        if older is None:
            return None
        if older.changed_after_release:
            return {"id": older.id, "number": older.number, "version": older.version,
                    "reason": r.reassemble_reason}
        cur = older
    return None


def _db_now(s: Session) -> datetime:
    from .esig import db_now

    return db_now(s)


def _after_release_change(s: Session, actor: str, old: DhrRecordRow, new: DhrRecordRow, subj: L.Subject) -> None:
    from .qa_common import settings_of
    from .qa_holds import place

    notify(s, "dhr_changed", f"{old.number}: sources changed after release",
           f"Version {old.version} of {old.number} was released; its sources changed. Version {new.version} is "
           "waiting for review.", f"/mfg/dhr/{new.id}")
    if settings_of(s).dhr_post_release_hold and subj.lot is not None:
        h = place(s, source="dhr", reason=f"Re-held: {old.number} changed after release", actor=actor,
                  lot_id=subj.lot.id, source_id=new.id)
        new.hold_id = h.id


def get_or_assemble(s: Session, actor: str, lot_id: str | None, wo_id: str | None, reason: str | None = None
                    ) -> tuple[DhrRecordRow, bool]:
    return assemble_in(s, actor, L.resolve(s, lot_id, wo_id), reason)


def assemble(ctx: AppContext, a: Any, body: Any) -> dict[str, Any]:
    with write_tx(ctx) as (s, _):
        r, _created = get_or_assemble(s, a.user_id, body.lot_id, body.wo_id, body.reason)
        return record(s, r)


def assemble_job_body(ctx: AppContext, info: dict[str, Any]) -> dict[str, Any]:
    p = info.get("params") or {}
    with write_tx(ctx) as (s, _):
        try:
            r, created = get_or_assemble(s, p.get("actor") or "system", p.get("lot_id"), p.get("wo_id"),
                                         p.get("reason"))
        except ApiError as exc:
            if exc.code in ("NOT_FOUND", "DHR_NO_SUBJECT"):
                return {"skipped": exc.code}
            raise
        return {"record_id": r.id, "number": r.number, "version": r.version, "created": created}


def live(ctx: AppContext, lot_id: str | None, wo_id: str | None) -> dict[str, Any]:
    """D3: the record as it would be assembled now (not stored)."""
    if (lot_id is None) == (wo_id is None):
        raise ApiError(422, "VALIDATION_ERROR", "Give lot_id or wo_id.", {"errors": [
            {"loc": ["query", "lot_id"], "msg": "exactly one of lot_id / wo_id", "type": "value_error"}]})
    with read_tx(ctx) as s:
        subj = L.resolve(s, lot_id, wo_id)
        content, hashes, h, exc = _compute(s, subj)
        prev = _latest(s, subj)
        carried = {x.fingerprint: x for x in _exceptions(s, prev.id)} if prev is not None else {}
        xs = []
        for k, e in enumerate(exc):
            c = carried.get(e["fingerprint"])
            xs.append({"id": f"live-{k + 1}", "record_id": "live", **{f: e[f] for f in (
                "code", "severity", "section", "ref_type", "ref_id", "ref_number", "message", "data",
                "fingerprint")}, "disposition": c.disposition if c else None,
                "disposition_ref": c.disposition_ref if c else None, "disposition_ref_number": None,
                "comment": c.comment if c else None, "carried": c is not None, "reviewed_by": None,
                "reviewed_at": None, "allowed": allowed(e["code"], e["severity"]),
                "needs_disposition": e["severity"] != "info" and not (c and c.disposition), "row_version": 0})
        lot = subj.lot
        return {"id": "live", "number": prev.number if prev else "-", "version": prev.version + 1 if prev else 1,
                "subject_kind": subj.kind, "lot_id": lot.id if lot else None, "lot_code": lot.lot_code if lot else None,
                "wo_ids": [w.id for w in subj.wos], "wo_numbers": [w.number for w in subj.wos],
                "item": _item_ref(s, subj.item.id), "status": "open", "changed_after_release": False,
                "superseded_by_id": None, "assembled_at": _now(), "age_days": 0.0, "counts": _counts(xs),
                "released_at": None, "decision": None, "row_version": 0,
                "item_revision": content["header"].get("item_revision") or {}, "content": content,
                "content_sha256": h, "section_hashes": hashes, "exceptions": xs, "signatures": [], "versions": [],
                "supersedes_id": prev.id if prev else None, "hold_id": None, "hold_open": False,
                "dhr_required": bool(content["header"].get("dhr_required")),
                "releasable": {"ok": False, "blocking": []}, "renditions": [], "renderer_version": None,
                "reassemble_reason": None}


# ---------------------------------------------------------------- reads

def list_records(ctx: AppContext, status: str | None, item_id: str | None, from_: date | None, to: date | None,
                 open_only: bool, lot_id: str | None, limit: int, offset: int, *, q: str | None = None,
                 sort: str | None = None) -> dict[str, Any]:
    """`q`: record number, lot code, WO number or item part number (contains); `sort`: number | status | age |
    assembled | released | lot | item (prefix `-` = descending; `age` ascending = newest first)."""
    from ..db_models import MfgItemRow
    from ..db_models_m2 import MfgLotRow

    conds: list[Any] = [DhrRecordRow.superseded_by_id.is_(None)]
    if status:
        conds.append(DhrRecordRow.status.in_(status.split(",")))
    if open_only:
        conds.append(DhrRecordRow.status.in_(OPEN_STATES))
    if item_id:
        conds.append(DhrRecordRow.item_id == item_id)
    if lot_id:
        conds.append(DhrRecordRow.lot_id == lot_id)
    if from_:
        conds.append(DhrRecordRow.assembled_at >= datetime.combine(from_, time.min, UTC))
    if to:
        conds.append(DhrRecordRow.assembled_at < datetime.combine(to + timedelta(days=1), time.min, UTC))
    with read_tx(ctx) as s:
        if q and q.strip():
            from ..db_models_m2 import MfgWorkOrderRow
            from sqlalchemy import or_

            like = f"%{q.strip().replace('%', '').replace('_', '')}%"
            wos = list(s.execute(select(MfgWorkOrderRow.id).where(MfgWorkOrderRow.number.ilike(like)).limit(50))
                       .scalars())
            conds.append(or_(DhrRecordRow.number.ilike(like),
                             DhrRecordRow.lot_id.in_(select(MfgLotRow.id).where(MfgLotRow.lot_code.ilike(like))),
                             DhrRecordRow.item_id.in_(select(MfgItemRow.id).where(MfgItemRow.part_number.ilike(like))),
                             *[cast(DhrRecordRow.wo_ids, JSONB).contains([w]) for w in wos]))
        total = int(s.execute(select(func.count()).select_from(DhrRecordRow).where(*conds)).scalar() or 0)
        key, desc = (sort or "-assembled").lstrip("-"), (sort or "-assembled").startswith("-")
        stmt = select(DhrRecordRow).where(*conds)
        if key == "age":
            key, desc = "assembled", not desc
        col: Any = {"number": DhrRecordRow.number, "status": DhrRecordRow.status,
                    "assembled": DhrRecordRow.assembled_at, "released": DhrRecordRow.released_at}.get(key)
        if key == "lot":
            stmt = stmt.outerjoin(MfgLotRow, MfgLotRow.id == DhrRecordRow.lot_id)
            col = MfgLotRow.lot_code
        elif key == "item":
            stmt = stmt.outerjoin(MfgItemRow, MfgItemRow.id == DhrRecordRow.item_id)
            col = MfgItemRow.part_number
        if col is None:
            col = DhrRecordRow.assembled_at
        rows = list(s.execute(stmt.order_by(col.desc().nulls_last() if desc else col.asc().nulls_last(),
                                            DhrRecordRow.id).limit(limit).offset(offset)).scalars())
        return {"items": [summary(s, r) for r in rows], "total": total, "limit": limit, "offset": offset}


def review_queue(ctx: AppContext) -> dict[str, Any]:
    with read_tx(ctx) as s:
        rows = list(s.execute(select(DhrRecordRow).where(DhrRecordRow.superseded_by_id.is_(None),
                                                         DhrRecordRow.status.in_(OPEN_STATES))
                              .order_by(DhrRecordRow.assembled_at, DhrRecordRow.id).limit(2000)).scalars())
        items = []
        for r in rows:
            xs = _exceptions(s, r.id)
            open_x = [x for x in xs if x.severity != "info" and not x.disposition]
            lines = sorted({o.get("line") for o in (r.content.get("operations") or {}).get("operations", [])
                            if o.get("line")})
            sm = summary(s, r)
            items.append({"id": r.id, "number": r.number, "version": r.version, "status": r.status,
                          "item": sm["item"], "lot_code": sm["lot_code"], "line_codes": lines,
                          "open_major": sum(1 for x in open_x if x.severity == "major"),
                          "open_minor": sum(1 for x in open_x if x.severity == "minor"),
                          "oldest_exception_age_days": _age(min((x.created_at for x in open_x), default=None)),
                          "age_days": sm["age_days"], "changed_after_release": bool(r.supersedes_id and s.get(
                              DhrRecordRow, r.supersedes_id).changed_after_release),
                          "reviewer_ids": sorted({x.reviewed_by for x in xs if x.reviewed_by})})
        return {"items": items}


def get_record(ctx: AppContext, dhr_id: str) -> dict[str, Any]:
    with read_tx(ctx) as s:
        return record(s, repo.get_row(s, DhrRecordRow, dhr_id, what="Device history record"))


def section(ctx: AppContext, dhr_id: str, name: str, page: int, limit: int) -> dict[str, Any]:
    if name not in SECTIONS:
        raise ApiError(404, "NOT_FOUND", "Unknown section.", {"section": name[:32]})
    with read_tx(ctx) as s:
        r = repo.get_row(s, DhrRecordRow, dhr_id, what="Device history record")
        data = r.content.get(name) or {}
        if name == "serials":
            items: list[Any] = L.serial_list(s, list(r.wo_ids))
        elif name == "operations":
            items = [{**e, "wo_number": o.get("wo_number"), "seq": o.get("seq")}
                     for o in data.get("operations", []) for e in o.get("events", [])]
        else:
            first = next((v for v in data.values() if isinstance(v, list)), [])
            items = list(first)
        lo = (page - 1) * limit
        return {"record_id": r.id, "section": name, "sha256": r.section_hashes.get(name, ""), "data": data,
                "items": items[lo:lo + limit], "total": len(items), "page": page, "limit": limit}


# ---------------------------------------------------------------- review

def _get_open(s: Session, dhr_id: str, lock: bool = True) -> DhrRecordRow:
    r = repo.get_row(s, DhrRecordRow, dhr_id, what="Device history record", lock=lock)
    if r.superseded_by_id is not None:
        raise ApiError(409, "DHR_SUPERSEDED", f"{r.number} v{r.version} was superseded by a newer version.",
                       {"superseded_by_id": r.superseded_by_id})
    if r.status not in OPEN_STATES:
        raise ApiError(409, "MFG_INVALID_STATE", f"A {r.status} record cannot be reviewed.", {"status": r.status})
    return r


def _check_ref(s: Session, r: DhrRecordRow, disposition: str, ref: str) -> None:
    """422 `DHR_REF_SCOPE`: an `ncr` / `deviation` disposition references a record of the same lot / WO."""
    from ..db_models_m7 import QaNcrRow
    from ..db_models_m10 import QaDeviationRow

    ok = False
    if disposition == "ncr":
        n = s.get(QaNcrRow, ref)
        ok = n is not None and n.status != "cancelled" and ((r.lot_id and n.lot_id == r.lot_id) or
                                                            (n.wo_id in r.wo_ids))
    else:
        d = s.get(QaDeviationRow, ref)
        if d is not None and d.status != "cancelled":
            sc = d.scope or {}
            ok = (r.item_id in (sc.get("item_ids") or []) or (r.lot_id in (sc.get("lot_ids") or [])) or
                  bool(set(r.wo_ids) & set(sc.get("wo_ids") or [])))
    if not ok:
        what = "NCR" if disposition == "ncr" else "deviation"
        raise ApiError(422, "DHR_REF_SCOPE", f"The referenced {what} is not one of this lot / work order.",
                       {"disposition_ref": ref})


def disposition(ctx: AppContext, a: Any, dhr_id: str, exception_id: str, body: Any, if_match: str | None
                ) -> dict[str, Any]:
    from ...audit_diff import audit_regulated

    with write_tx(ctx) as (s, _):
        r = _get_open(s, dhr_id)
        x = s.execute(select(DhrExceptionRow).where(DhrExceptionRow.id == exception_id,
                                                    DhrExceptionRow.record_id == r.id).with_for_update()
                      ).scalars().first()
        if x is None:
            raise ApiError(404, "NOT_FOUND", "Exception not found.", {"id": exception_id[:64]})
        check_version(x, if_match)
        al = allowed(x.code, x.severity)
        if body.disposition not in al:
            raise ApiError(422, "DHR_DISPOSITION", f"{x.code} cannot be dispositioned {body.disposition!r}"
                           + (f"; allowed: {', '.join(al)}." if al else " (shown only)."),
                           {"allowed": al, "code": x.code})
        if x.code == "DHR_TIME_WINDOW" and body.disposition == "accepted" and \
                len(body.comment.strip()) < TIME_WINDOW_COMMENT:
            raise ApiError(422, "DHR_DISPOSITION", f"Accepting a time window needs a comment of at least "
                           f"{TIME_WINDOW_COMMENT} characters.", {"min_comment": TIME_WINDOW_COMMENT})
        if x.code == "DHR_NCR" and body.disposition == "accepted":
            from ..db_models_m7 import QaNcrRow

            n = s.get(QaNcrRow, x.ref_id) if x.ref_id else None
            if n is None or n.status not in ("closed", "implemented"):
                raise ApiError(422, "DHR_DISPOSITION", "An NCR is accepted only once it is closed (or all its "
                               "dispositions are implemented).", {"ncr_status": getattr(n, "status", None)})
        if x.code == "DHR_LABEL_RECON" and body.disposition == "accepted":
            from ..db_models_m10 import LblPrintJobRow

            j = s.get(LblPrintJobRow, x.ref_id) if x.ref_id else None
            if j is None or j.status != "reconciled":
                raise ApiError(422, "DHR_DISPOSITION", "A label job is accepted after its signed reconciliation.",
                               {"job_status": getattr(j, "status", None)})
        if body.disposition in ("ncr", "deviation"):
            _check_ref(s, r, body.disposition, body.disposition_ref)
        before = exception_record(s, x)
        x.disposition = body.disposition
        x.disposition_ref = body.disposition_ref if body.disposition != "accepted" else None
        x.comment = body.comment or None
        x.carried = False
        x.reviewed_by, x.reviewed_at = a.user_id, utcnow()
        x.row_version += 1
        x.updated_at = x.reviewed_at
        if r.status == "assembled":
            r.status = "in_review"
        r.counts = _counts(_exceptions(s, r.id))
        r.row_version += 1
        r.updated_at = x.updated_at
        s.flush()
        from . import esig

        esig.supersede_pending(s, "dhr", r.id, r.row_version - 1)
        audit_regulated(s, "dhr_exception", x.id, "disposition", before=before, after=exception_record(s, x),
                        reason=body.comment or None, record_version=x.row_version,
                        details={"record": r.number, "code": x.code})
        if body.disposition in ("ncr", "deviation"):
            from .qa_common import add_link

            add_link(s, "dhr", r.id, body.disposition, body.disposition_ref, a.user_id)
        return exception_record(s, x)


def start_review(ctx: AppContext, a: Any, dhr_id: str, body: Any) -> dict[str, Any]:
    from .common import audit

    with write_tx(ctx) as (s, _):
        r = _get_open(s, dhr_id)
        if r.status == "assembled":
            r.status = "in_review"
            r.row_version += 1
            r.updated_at = utcnow()
            audit(s, "dhr", r.id, "start_review", {"number": r.number, "note": body.note}, reason=body.note or "start review")
        return record(s, r)


def releasable(s: Session, r: DhrRecordRow, xs: list[DhrExceptionRow] | None = None) -> dict[str, Any]:
    """4.3 (a)-(e); (f) the stale check is done by `release` (re-assembly)."""
    from ..db_models_m7 import MfgLotHoldRow, QaInspectionLotRow, QaNcrRow
    from ..db_models_m10 import LblPrintJobRow, QaDeviationRow

    xs = xs if xs is not None else _exceptions(s, r.id)
    bl: list[dict[str, Any]] = []
    ncr_open: set[str] = set()
    job_open: set[str] = set()
    ncr_ids = {n["id"] for n in (r.content.get("nonconformance") or {}).get("ncrs", [])}
    ncr_ids |= {x.disposition_ref for x in xs if x.disposition == "ncr" and x.disposition_ref}
    for n in s.execute(select(QaNcrRow).where(QaNcrRow.id.in_(ncr_ids or {"-"})).order_by(QaNcrRow.number)).scalars():
        if n.status not in ("closed", "implemented", "cancelled"):
            ncr_open.add(n.id)
            bl.append({"code": "NCR_OPEN", "message": f"{n.number} is {n.status}: close it or implement all its "
                       "dispositions.", "ref_type": "ncr", "ref_id": n.id, "ref_number": n.number})
    dev_ids = {x.disposition_ref for x in xs if x.disposition == "deviation" and x.disposition_ref}
    for d in s.execute(select(QaDeviationRow).where(QaDeviationRow.id.in_(dev_ids or {"-"}))).scalars():
        if d.status not in ("approved", "closed"):
            bl.append({"code": "DEVIATION_NOT_APPROVED", "message": f"{d.number} is {d.status}.",
                       "ref_type": "deviation", "ref_id": d.id, "ref_number": d.number})
    if r.lot_id:
        for j in s.execute(select(LblPrintJobRow).where(LblPrintJobRow.lot_id == r.lot_id,
                                                        LblPrintJobRow.status.not_in(("reconciled", "void")))
                           .order_by(LblPrintJobRow.number)).scalars():
            job_open.add(j.id)
            bl.append({"code": "LABEL_NOT_RECONCILED", "message": f"Print job {j.number} is {j.status}.",
                       "ref_type": "print_job", "ref_id": j.id, "ref_number": j.number})
    for x in xs:
        if x.severity == "info" or x.disposition:
            continue
        if (x.code == "DHR_NCR" and x.ref_id in ncr_open) or (x.code == "DHR_LABEL_RECON" and x.ref_id in job_open):
            continue                                       # reported once, by its source document
        bl.append({"code": "EXCEPTION_OPEN", "message": f"{x.code} ({x.severity}) has no disposition: {x.message}",
                   "ref_type": "dhr_exception", "ref_id": x.id, "ref_number": x.ref_number})
    if (r.content.get("inspections") or {}).get("final_plan") and r.lot_id:
        ok = s.execute(select(QaInspectionLotRow.id).where(QaInspectionLotRow.lot_id == r.lot_id,
                                                           QaInspectionLotRow.scope == "final",
                                                           QaInspectionLotRow.status == "accepted").limit(1)).first()
        if ok is None:
            bl.append({"code": "FINAL_INSPECTION", "message": "The final inspection lot is not accepted.",
                       "ref_type": "lot", "ref_id": r.lot_id, "ref_number": None})
    if r.lot_id and (r.content.get("header") or {}).get("sterile"):
        h = s.execute(select(MfgLotHoldRow).where(MfgLotHoldRow.lot_id == r.lot_id,
                                                  MfgLotHoldRow.source == "sterility",
                                                  MfgLotHoldRow.released_at.is_(None))).scalars().first()
        if h is not None:
            bl.append({"code": "STERILITY_HOLD", "message": "The sterility hold of the lot is open.",
                       "ref_type": "hold", "ref_id": h.id, "ref_number": None})
    return {"ok": not bl, "blocking": bl}


def release(ctx: AppContext, a: Any, dhr_id: str, body: Any) -> dict[str, Any]:
    from . import esig

    with read_tx(ctx) as s:
        r = repo.get_row(s, DhrRecordRow, dhr_id, what="Device history record")
        if r.status not in OPEN_STATES or r.superseded_by_id is not None:
            raise ApiError(409, "MFG_INVALID_STATE", f"A {r.status} record cannot be released.",
                           {"status": r.status})
    auth = esig.authenticate(ctx, a, "dhr", "release", body.signature)
    with write_tx(ctx) as (s, _):
        r = _get_open(s, dhr_id)
        subj = _subject_of(s, r)
        _c, _hh, h, _e = _compute(s, subj, _marker(s, r))
        if h != r.content_sha256:
            raise ApiError(409, "DHR_STALE", f"The sources of {r.number} changed since version {r.version} was "
                           "assembled; re-assemble and review the new version.",
                           {"stored": r.content_sha256, "current": h})
        xs = _exceptions(s, r.id)
        if body.decision == "released":
            rel = releasable(s, r, xs)
            if not rel["ok"]:
                raise ApiError(409, "DHR_NOT_RELEASABLE", f"{r.number} cannot be released yet "
                               f"({len(rel['blocking'])} open point(s)).", {"blocking": rel["blocking"]})
        else:
            _check_ref(s, r, "ncr", body.ncr_id)
        decision = "released" if body.decision == "released" else "rejected"
        out = esig.sign(s, a, auth, "dhr", r.id, "release", body.signature,
                        decision="rejected" if decision == "rejected" else None,
                        params={"decision": decision, "ncr_id": body.ncr_id})
        if out.pending is not None:
            return out.pending
        sig_id = out.signature_ids[-1] if out.signature_ids else None
        _finish(ctx, s, a, r, decision, sig_id, body)
        return record(s, r, releasable_check=False)


def _finish(ctx: Any, s: Session, a: Any, r: DhrRecordRow, decision: str, sig_id: str | None, body: Any) -> None:
    from ...audit_diff import audit_regulated
    from ..db_models_m7 import MfgLotHoldRow
    from .qa_holds import _release_row

    before = summary(s, r)
    r.status, r.decision = decision, decision
    r.released_at = _db_now(s)
    r.row_version += 1
    r.updated_at = utcnow()
    n = 0
    if decision == "released" and r.lot_id:
        for h in s.execute(select(MfgLotHoldRow).where(MfgLotHoldRow.lot_id == r.lot_id,
                                                       MfgLotHoldRow.source == "dhr",
                                                       MfgLotHoldRow.released_at.is_(None))
                           .order_by(MfgLotHoldRow.id).with_for_update()).scalars():
            _release_row(s, h, a.user_id, f"eDHR {r.number} v{r.version} released", sig_id,
                         reason=body.note or f"eDHR {r.number} released")
            n += 1
    if decision == "rejected" and body.ncr_id:
        from .qa_common import add_link

        add_link(s, "dhr", r.id, "ncr", body.ncr_id, a.user_id)
    s.flush()
    write_renditions(ctx, s, r, a.user_id)
    audit_regulated(s, "dhr", r.id, "release" if decision == "released" else "reject", before=before,
                    after=summary(s, r), reason=body.note or (body.signature.comment if body.signature else None)
                    or f"eDHR {decision}", record_version=r.row_version, signature_id=sig_id,
                    details={"decision": decision, "holds_released": n, "ncr_id": body.ncr_id})
    if decision == "released":
        emit(s, "dhr.released", {"record_id": r.id, "number": r.number, "version": r.version, "lot_id": r.lot_id,
                                 "item_id": r.item_id, "content_sha256": r.content_sha256}, r.number)


def write_renditions(ctx: Any, s: Session, r: DhrRecordRow, actor: str) -> None:
    """The frozen JSON (+ PDF) renditions of a decided record (4.3)."""
    from .m10common import store_rendition

    settings = getattr(ctx, "settings", None)
    data = export_json(s, r)
    store_rendition(s, settings, entity_type="dhr", entity_id=r.id, entity_version=r.version, kind="json",
                    filename=f"{r.number}-v{r.version}.json", data=data, actor=actor)
    try:
        from .dhr_render import render_pdf
    except ImportError:                                   # pragma: no cover - S2 renderer absent
        return
    pdf, warnings = render_pdf(s, r)
    rp = store_rendition(s, settings, entity_type="dhr", entity_id=r.id, entity_version=r.version, kind="pdf",
                         filename=f"{r.number}-v{r.version}.pdf", data=pdf, actor=actor,
                         meta={"warnings": warnings})
    r.rendition_id = rp.id
    from .m10common import RENDERER_VERSION

    r.renderer_version = RENDERER_VERSION


def export_json(s: Session, r: DhrRecordRow) -> bytes:
    """5: canonical JSON of the content plus the bulk lists; sha256(canonical(content)) == content_sha256."""
    from . import esig

    doc = {"record": {"number": r.number, "version": r.version, "status": r.status, "decision": r.decision,
                      "content_sha256": r.content_sha256, "section_hashes": r.section_hashes},
           "content": r.content, "bulk": {"serials": L.serial_list(s, list(r.wo_ids))},
           "exceptions": [exception_record(s, x) for x in _exceptions(s, r.id)],
           "signatures": esig.manifests(s, "dhr", r.id)}
    return C.canonical(doc).encode("utf-8")


def export(ctx: AppContext, a: Any, dhr_id: str, fmt: str) -> tuple[bytes, str, str]:
    from .common import audit
    from .m10common import file_out, rendition_bytes

    with write_tx(ctx, lock=False) as (s, _):
        r = repo.get_row(s, DhrRecordRow, dhr_id, what="Device history record")
        frozen = [x for x in renditions_of(s, "dhr", r.id) if x.kind == fmt]
        if frozen:
            data = rendition_bytes(frozen[-1])
        elif fmt == "json":
            data = export_json(s, r)
        else:
            from .dhr_render import render_pdf

            data, _w = render_pdf(s, r)
        audit(s, "dhr", r.id, "export", {"format": fmt, "frozen": bool(frozen)}, reason="export")
        return file_out(data, f"{r.number}-v{r.version}.{fmt}", fmt)


# ---------------------------------------------------------------- hooks (12.1)

def on_receipt(s: Session, posting: Any) -> int:
    """M2 `wo_receipt`: lots of DHR-required items are held (`dhr`) and their assembly is scheduled."""
    from ..db_models_m2 import MfgInvTransactionRow
    from .qa_holds import place

    rows = s.execute(select(MfgInvTransactionRow.lot_id, MfgInvTransactionRow.item_id,
                            MfgInvTransactionRow.wo_id).where(
        MfgInvTransactionRow.posting_id == posting.id, MfgInvTransactionRow.txn_type == "wo_receipt",
        MfgInvTransactionRow.qty > 0)).all()
    n = 0
    for lot, item, wo in sorted(set(rows), key=lambda t: (t[0] or "", t[2] or "")):
        if not L.dhr_required(s, item):
            continue
        if lot:
            place(s, source="dhr", reason="Awaiting eDHR review and release", actor=posting.actor_id, lot_id=lot,
                  item_id=item)
            n += 1
        schedule(s, lot_id=lot, wo_id=None if lot else wo, reason="WO receipt")
    return n


def schedule(s: Session, *, lot_id: str | None = None, wo_id: str | None = None, reason: str | None = None) -> None:
    """Enqueue `dhr_assemble` for one subject (debounced: at most one queued run per subject)."""
    from ..db_models_m5 import MaintenanceRunRow

    key = {"lot_id": lot_id, "wo_id": wo_id}
    for p in s.execute(select(MaintenanceRunRow.params).where(MaintenanceRunRow.kind == "dhr_assemble",
                                                              MaintenanceRunRow.status == "queued")).scalars():
        if (p or {}).get("lot_id") == lot_id and (p or {}).get("wo_id") == wo_id:
            return
    pending = s.info.setdefault("sp_dhr_scheduled", set())
    k = (lot_id, wo_id)
    if k in pending:
        return
    pending.add(k)
    start_run(s, "dhr_assemble", {**key, "reason": reason, "debounce_s": DEBOUNCE_SECONDS})


def touch(s: Session, *, wo_ids: list[str] | None = None, lot_ids: list[str] | None = None,
          reason: str = "source changed") -> None:
    """Late source change: re-assemble the subjects that already have a stored record."""
    conds = []
    if lot_ids:
        conds.append(DhrRecordRow.lot_id.in_(lot_ids))
    for w in wo_ids or []:
        conds.append(cast(DhrRecordRow.wo_ids, JSONB).contains([w]))
    if not conds:
        return
    from sqlalchemy import or_

    for r in s.execute(select(DhrRecordRow).where(DhrRecordRow.superseded_by_id.is_(None), or_(*conds))).scalars():
        if r.subject_kind == "lot":
            schedule(s, lot_id=r.lot_id, reason=reason)
        else:
            schedule(s, wo_id=r.wo_ids[0], reason=reason)


def held_lots(s: Session) -> dict[str, Any]:
    """MRP (12.1): lot id -> its open `dhr` hold (for lots held by `dhr` [and `sterility`] only)."""
    from ..db_models_m7 import MfgLotHoldRow

    return {h.lot_id: h for h in s.execute(select(MfgLotHoldRow).where(MfgLotHoldRow.source == "dhr",
                                                                       MfgLotHoldRow.released_at.is_(None)))
            .scalars()}


__all__ = ["ALLOWED", "assemble_in", "on_receipt", "record", "releasable", "schedule", "touch"]
__getattr__ = m10_examples.module_getattr(__name__)
