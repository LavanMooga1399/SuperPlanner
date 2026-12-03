"""Validation package, IQ check and evidence uploads (M10-DESIGN 8)."""

from __future__ import annotations

import hashlib
import json
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ....esig import content as C
from ...context import AppContext
from ...db.models import new_id, utcnow
from ...errors import ApiError
from .. import repo
from ..db_models_m10 import ValPackageRow
from . import m10_examples
from .common import audit, read_tx, write_tx
from .m10common import file_out, number


async def read_evidence(request: Any) -> Any:
    """Q5 body: JSON (`EvidenceInput`) or multipart (`file` = JSON document, form fields `kind`, `title`)."""
    import json

    from ....validation.model import EvidenceInput
    from ...errors import ApiError

    ctype = request.headers.get("content-type", "")
    try:
        if ctype.startswith("multipart/"):
            form = await request.form()
            f = form.get("file")
            raw = await f.read() if f is not None and hasattr(f, "read") else b"{}"
            return EvidenceInput.model_validate({"kind": form.get("kind") or "other",
                                                 "title": form.get("title") or getattr(f, "filename", "evidence"),
                                                 "provisional": str(form.get("provisional", "")).lower() == "true",
                                                 "content": json.loads(raw or b"{}")})
        return EvidenceInput.model_validate(json.loads(await request.body() or b"{}"))
    except (ValueError, TypeError) as exc:
        raise ApiError(422, "VALIDATION_ERROR", "The evidence must be a JSON document.",
                       {"errors": [{"loc": ["body"], "msg": str(exc)[:300], "type": "value_error"}]}) from None



def _plant_name(s: Session) -> str:
    from .m2util import plant

    return plant(s).name


def iq_check(ctx: AppContext) -> dict[str, Any]:
    from ....validation import iqcheck

    with read_tx(ctx) as s:
        facts = iqcheck.gather(ctx, s)
        return iqcheck.result(_plant_name(s), iqcheck.evaluate(facts))


def package_record(s: Session, r: ValPackageRow) -> dict[str, Any]:
    from . import esig

    return {"id": r.id, "number": r.number, "kind": r.kind, "params": r.params or {}, "status": r.status,
            "baseline_id": r.baseline_id, "prev_baseline_id": r.prev_baseline_id, "manifest": r.manifest,
            "sha256": r.sha256, "size": r.size, "error": r.error,
            "signatures": esig.manifests(s, "validation_package", r.id), "row_version": r.row_version,
            "created_at": r.created_at, "updated_at": r.updated_at}


def _loader(s: Session, record_id: str, lock: bool) -> C.Loaded:
    r = repo.get_row(s, ValPackageRow, record_id, what="Validation package", lock=lock)
    return C.Loaded(r, {"id": r.id, "number": r.number, "kind": r.kind, "sha256": r.sha256,
                        "manifest_sha256": (r.manifest or {}).get("manifest_sha256"), "status": r.status},
                    r.row_version, None, [("Package", r.number), ("Kind", r.kind), ("sha256", (r.sha256 or "")[:16])])


C.register("validation_package", _loader)


def _bump(r: ValPackageRow) -> None:
    r.row_version += 1
    r.updated_at = utcnow()


def list_packages(ctx: AppContext, kind: str | None, limit: int, offset: int) -> dict[str, Any]:
    with read_tx(ctx) as s:
        q = select(ValPackageRow)
        if kind:
            q = q.where(ValPackageRow.kind == kind)
        total = int(s.execute(select(func.count()).select_from(q.subquery())).scalar() or 0)
        rows = s.execute(q.order_by(ValPackageRow.created_at.desc(), ValPackageRow.id.desc()).limit(limit)
                         .offset(offset)).scalars().all()
        return {"items": [package_record(s, r) for r in rows], "total": total, "limit": limit, "offset": offset}


def create_package(ctx: AppContext, a: Any, body: Any) -> dict[str, Any]:
    from ....integration.jobs import new_run
    from ....orgs.residency import check_archive, org_region

    with write_tx(ctx, lock=False) as (s, _):
        check_archive(ctx.settings, org_region(ctx, s))
        now = utcnow()
        r = ValPackageRow(id=new_id("vpk_"), number=number(s, "VP", ValPackageRow), kind=body.kind,
                          params={"label": body.label, "junit": bool(body.junit_xml)}, status="queued",
                          baseline_id=None, prev_baseline_id=None, manifest=None, sha256=None, file_path=None,
                          data=None, size=None, error=None, row_version=1, created_at=now, updated_at=now)
        s.add(r)
        s.flush()
        audit(s, "val_package", r.id, "create", {"number": r.number, "kind": r.kind})
        _rid, job = new_run(s, ctx, "validation_package", r.owner_id,
                            {"package_id": r.id, "actor": a.user_id, "junit_xml": body.junit_xml})
        rec = package_record(s, r)
    ctx.jobs.dispatch(job)
    return rec


def get_package(ctx: AppContext, package_id: str) -> dict[str, Any]:
    with read_tx(ctx) as s:
        return package_record(s, repo.get_row(s, ValPackageRow, package_id, what="Validation package"))


def _bytes(r: ValPackageRow) -> bytes | None:
    if r.data is not None:
        return bytes(r.data)
    if r.file_path:
        from pathlib import Path

        return Path(r.file_path).read_bytes()
    return None


def download_package(ctx: AppContext, a: Any, package_id: str) -> tuple[bytes, str, str]:
    with write_tx(ctx, lock=False) as (s, _):
        r = repo.get_row(s, ValPackageRow, package_id, what="Validation package")
        data = _bytes(r)
        if data is None:
            raise ApiError(409, "MFG_INVALID_STATE", "The package is not ready.", {"status": r.status})
        audit(s, "val_package", r.id, "download", {"number": r.number}, reason="download")
        ext = "json" if r.kind == "evidence" else "zip"
        return file_out(data, f"{r.number}.{ext}", ext)


def approve_package(ctx: AppContext, a: Any, package_id: str, body: Any) -> dict[str, Any]:
    from ...audit_diff import audit_regulated
    from . import esig

    def check(r: ValPackageRow) -> None:
        if r.status != "completed":
            raise ApiError(409, "MFG_INVALID_STATE", f"A {r.status} package cannot be approved.",
                           {"status": r.status})

    with read_tx(ctx) as s:
        check(repo.get_row(s, ValPackageRow, package_id, what="Validation package"))
    auth = esig.authenticate(ctx, a, "validation_package", "approve", body.signature)
    with write_tx(ctx, lock=False) as (s, _):
        r = repo.get_row(s, ValPackageRow, package_id, what="Validation package", lock=True)
        check(r)
        out = esig.sign(s, a, auth, "validation_package", r.id, "approve", body.signature)
        if out.pending is not None:
            return out.pending
        r.status = "approved"
        _bump(r)
        audit_regulated(s, "val_package", r.id, "approve",
                        reason=body.signature.comment if body.signature else "approved", record_version=r.row_version,
                        signature_id=out.signature_ids[-1] if out.signature_ids else None)
        return package_record(s, r)


def upload_evidence(ctx: AppContext, a: Any, body: Any) -> dict[str, Any]:
    import json

    data = json.dumps(body.content, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    sha = hashlib.sha256(data).hexdigest()
    with write_tx(ctx, lock=False) as (s, _):
        now = utcnow()
        r = ValPackageRow(id=new_id("vpk_"), number=number(s, "VP", ValPackageRow), kind="evidence",
                          params={"evidence_kind": body.kind, "title": body.title, "provisional": body.provisional},
                          status="completed", baseline_id=None, prev_baseline_id=None,
                          manifest={"evidence_kind": body.kind, "title": body.title, "sha256": sha,
                                    "provisional": body.provisional},
                          sha256=sha, file_path=None, data=data, size=len(data), error=None, row_version=1,
                          created_at=now, updated_at=now)
        s.add(r)
        s.flush()
        audit(s, "val_package", r.id, "evidence", {"kind": body.kind, "title": body.title, "sha256": sha},
              reason=f"evidence: {body.title}")
        return package_record(s, r)


def _prev(s: Session, r: ValPackageRow) -> ValPackageRow | None:
    return s.execute(select(ValPackageRow).where(
        ValPackageRow.id != r.id, ValPackageRow.kind != "evidence", ValPackageRow.baseline_id.is_not(None),
        ValPackageRow.status.in_(("completed", "approved"))).order_by(
        ValPackageRow.created_at.desc(), ValPackageRow.id.desc()).limit(1)).scalars().first()


def build_in(ctx: AppContext, s: Session, r: ValPackageRow, junit_xml: str | None, actor: str) -> None:
    """Build the zip of `r` in session `s` (baseline + previous package diff, IQ, periodic review, evidence)."""
    from ....validation import iqcheck, periodic
    from ....validation import package as PKG
    from ..db_models_m8 import ValBaselineRow
    from .valid import create_in

    plant = _plant_name(s)
    base = create_in(s, f"{r.number} {r.kind}", actor)
    prev = _prev(s, r)
    prev_b = s.get(ValBaselineRow, prev.baseline_id) if prev is not None else None
    iq = None
    if r.kind in ("full", "iq"):
        iq = iqcheck.result(plant, iqcheck.evaluate(iqcheck.gather(ctx, s)))
    per = None
    if r.kind in ("full", "periodic"):
        per = periodic.gather(s, prev_baseline=prev_b.content if prev_b else None, baseline=base.content)
    ev = [{"number": e.number, "kind": (e.params or {}).get("evidence_kind"), "title": (e.params or {}).get("title"),
           "provisional": (e.params or {}).get("provisional", False), "sha256": e.sha256,
           "created_at": e.created_at.isoformat()}
          for e in s.execute(select(ValPackageRow).where(ValPackageRow.kind == "evidence")
                             .order_by(ValPackageRow.created_at, ValPackageRow.id)).scalars()]
    data, man = PKG.build(number=r.number, kind=r.kind, plant=plant, at=r.created_at, iq=iq, baseline=base.content,
                          baseline_sha=base.sha256, prev_baseline=prev_b.content if prev_b else None,
                          prev_baseline_sha=prev_b.sha256 if prev_b else None, junit_xml=junit_xml, evidence=ev,
                          periodic=per)
    r.baseline_id, r.prev_baseline_id = base.id, prev_b.id if prev_b else None
    r.manifest = json.loads(json.dumps(man, default=str))
    r.sha256, r.size, r.data, r.status, r.error = hashlib.sha256(data).hexdigest(), len(data), data, "completed", None
    _bump(r)


def package_job_body(ctx: AppContext, info: dict[str, Any]) -> dict[str, Any]:
    p = info.get("params") or {}
    with write_tx(ctx, lock=False) as (s, _):
        r = repo.get_row(s, ValPackageRow, p["package_id"], what="Validation package", lock=True)
        r.status = "running"
        try:
            with s.begin_nested():
                build_in(ctx, s, r, p.get("junit_xml"), p.get("actor") or "system")
        except Exception as exc:                          # noqa: BLE001 - recorded on the package
            r.status, r.error = "failed", f"{exc.__class__.__name__}: {exc}"[:2000]
            _bump(r)
            return {"package_id": r.id, "error": r.error}
        return {"package_id": r.id, "bytes": r.size, "sha256": r.sha256}


__getattr__ = m10_examples.module_getattr(__name__)
